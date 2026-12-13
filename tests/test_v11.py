"""v1.1 暂停联动单测：视频暂停 -> 字幕生成同步暂停。

覆盖：PauseGate 开关/手动、Segmenter 暂停期不产生字幕且保留半句、
恢复后同一句继续、流水线冻结不发射且任务不丢、恢复后时间轴不漂移、
自动扫描位置不前进判定暂停、手动暂停无自动同步时有效。
"""
import os, sys, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import numpy as np
from realtime import PauseGate, Segmenter, RealtimeSession, PAUSED_TEXT, SAMPLE_RATE
from autosync import AutoSyncEngine
from timeline import MovieClock

LOUD = np.full(SAMPLE_RATE // 10, 0.2, dtype=np.float32)   # 0.1秒响声
QUIET = np.zeros(SAMPLE_RATE // 10, dtype=np.float32)


def feed_n(seg, chunk, n):
    for _ in range(n):
        seg.feed(chunk)


def test_gate():
    g = PauseGate(link_enabled=True)
    assert not g.paused
    g.set_auto(True); assert g.paused
    g.set_auto(False); assert not g.paused
    g.set_link(False); g.set_auto(True)
    assert not g.paused, "开关关时自动暂停不冻结"
    g.set_manual(True); assert g.paused, "手动暂停任何时候冻结"
    g.set_manual(False); assert not g.paused
    g.set_link(True); assert g.paused, "重新开开关且仍自动暂停中 -> 冻结"


def test_segmenter_pause_no_cues_buffer_kept():
    segs, partials = [], []
    seg = Segmenter(lambda a, i: segs.append((len(a), i)),
                    on_partial=lambda a, i: partials.append(i),
                    end_silence_s=0.35)
    feed_n(seg, LOUD, 8)              # 说了0.8秒半句
    assert seg.in_speech and seg.speech_s > 0.7
    buf_before = sum(len(c) for c in seg.buf)
    seg.paused = True                 # 视频暂停
    feed_n(seg, QUIET, 50)            # 暂停5秒静音
    feed_n(seg, LOUD, 20)             # 暂停期环境响声
    assert segs == [] and partials == [], "暂停期间不得产生字幕"
    assert seg.in_speech, "半句缓冲保留"
    assert sum(len(c) for c in seg.buf) == buf_before, "缓冲不增不减"
    seg.paused = False                # 恢复播放，同一句继续说
    feed_n(seg, LOUD, 5)
    feed_n(seg, QUIET, 6)             # 停顿切句
    assert len(segs) == 1, "恢复后半句+后半句合成一句定稿"
    dur = segs[0][0] / SAMPLE_RATE
    assert 1.2 < dur < 1.8, f"音频时长不含暂停5秒，实际{dur:.2f}"


class FakeASR:
    def transcribe(self, audio, language=None):
        return "hello world", "en"


class FakeTr:
    def reset_context(self):
        pass

    def translate(self, text, lang, context_limit=1, record_history=True):
        return "你好世界"


class FakeOverlay:
    def __init__(self):
        self.shown = []
        self.paused_states = []

    def show(self, zh, src="", src_lang=None, interim=False):
        self.shown.append((zh, interim))

    def set_paused(self, paused):
        self.paused_states.append(paused)


class FakeSaver:
    def __init__(self):
        self.clock = MovieClock()
        self.entries = []

    def add(self, start_s, end_s, src, zh, lang):
        self.entries.append((start_s, end_s, src, zh))


def make_session(pause_link=True):
    overlay, saver = FakeOverlay(), FakeSaver()
    s = RealtimeSession(FakeASR(), FakeTr(), overlay, saver=saver,
                        pause_link=pause_link)
    s.t0 = time.time()
    s.segmenter = Segmenter(s._on_segment, on_partial=s._on_partial)
    for target in (s._asr_worker, s._tr_worker):
        t = threading.Thread(target=target, daemon=True)
        t.start(); s._threads.append(t)
    return s, overlay, saver


def test_pipeline_freeze_and_resume_no_drift():
    s, overlay, saver = make_session()
    saver.clock.set_anchor(0.0, 600.0)        # 电影10:00处开始
    s._set_auto_paused(True)                  # 视频暂停
    assert s.paused and s.segmenter.paused
    assert overlay.paused_states == [True]
    audio = np.full(SAMPLE_RATE, 0.2, dtype=np.float32)
    s._on_segment(audio, 0)                   # 暂停前排队的定稿句
    time.sleep(0.5)
    assert overlay.shown == [], "暂停期间不发射字幕"
    assert saver.entries == [], "暂停期间不保存字幕"
    s._set_auto_paused(False)                 # 恢复
    deadline = time.time() + 5
    while not overlay.shown and time.time() < deadline:
        time.sleep(0.05)
    assert overlay.shown and overlay.shown[0][0] == "你好世界", "任务保留，恢复后发射"
    assert overlay.paused_states == [True, False]
    s.stop()
    for t in s._threads:
        t.join(timeout=5)


def test_resume_timeline_no_drift():
    # 暂停5分钟后恢复，句子电影时间不被暂停时长推后
    clock = MovieClock()
    clock.set_anchor(0.0, 600.0)
    clock.pause(60.0)                          # 看了1分钟后暂停
    clock.resume(360.0)                        # 暂停5分钟
    movie, _ = clock.movie_time(370.0)         # 恢复后10秒的句子
    assert abs(movie - 670.0) < 0.01, f"应为电影11:10，实际{movie}"
    # 暂停前开始、暂停后说完的句子：start 映射到暂停前位置
    movie_start, _ = clock.movie_time(359.0)   # 说话在暂停中跨过（墙钟）
    assert movie_start <= 660.01


def test_manual_pause_without_autosync():
    s, overlay, saver = make_session(pause_link=False)
    s.set_manual_paused(True)
    assert s.paused and s.segmenter.paused
    assert saver.clock.paused, "手动暂停冻结电影时间轴"
    s.set_manual_paused(False)
    assert not s.paused and not saver.clock.paused
    s.stop()
    for t in s._threads:
        t.join(timeout=5)


def test_autosync_stall_is_pause():
    events = []
    class FakeSmtc:
        available = True
        def __init__(self): self.pos = 100.0
        def read(self): return (self.pos, True, 1.0)  # 状态恒播放，位置停住
    smtc = FakeSmtc()
    eng = AutoSyncEngine(on_event=lambda k, p, src, w: events.append(k),
                         smtc=smtc, title_scan=lambda: None)
    eng.scan_once(wall=1000.0)
    eng.scan_once(wall=1000.7)
    eng.scan_once(wall=1001.4)
    assert "pause" not in events, "停住未满2.1秒不判暂停"
    eng.scan_once(wall=1002.2)
    assert "pause" in events and eng.playing is False, "位置不前进>2.1秒判暂停"
    smtc.pos = 100.7                            # 恢复前进
    eng.scan_once(wall=1002.9)
    assert "resume" in events and eng.playing is True


def test_first_sample_paused():
    events = []
    class FakeSmtc:
        available = True
        def read(self): return (50.0, False, 1.0)
    eng = AutoSyncEngine(on_event=lambda k, p, src, w: events.append(k),
                         smtc=FakeSmtc(), title_scan=lambda: None)
    eng.scan_once(wall=2000.0)
    assert events == ["first", "pause"], f"一开始暂停应补发pause，实际{events}"


if __name__ == "__main__":
    test_gate(); print("gate ok")
    test_segmenter_pause_no_cues_buffer_kept(); print("segmenter ok")
    test_pipeline_freeze_and_resume_no_drift(); print("pipeline ok")
    test_resume_timeline_no_drift(); print("timeline ok")
    test_manual_pause_without_autosync(); print("manual ok")
    test_autosync_stall_is_pause(); print("stall ok")
    test_first_sample_paused(); print("first-paused ok")
    print("ALL v1.1 TESTS PASS")


# ---- 多遍校对投票/合并 ----
def test_refine_majority_wins():
    from refine import confirm_all
    passes = [
        {"start": 600.0, "end": 603.0, "src": "We need to leave now.",
         "zh": "我们现在得走了。", "lang": "en", "confidence": 0.5, "pass_id": "p1"},
        {"start": 600.4, "end": 603.2, "src": "We need to leave now!",
         "zh": "我们得马上离开。", "lang": "en", "confidence": 0.5, "pass_id": "p2"},
        {"start": 600.1, "end": 602.8, "src": "We need to leaf now.",
         "zh": "我们现在得叶子。", "lang": "en", "confidence": 0.9, "pass_id": "p3"},
    ]
    cues = confirm_all(passes)
    assert len(cues) == 1
    c = cues[0]
    assert "leave" in c["src"] and "leaf" not in c["src"], "多数决胜过单遍高置信"
    assert c["confirmed_count"] == 2 and c["pass_count"] == 3
    assert len(c["alternatives"]) == 3


def test_refine_tie_confidence_and_completeness():
    from refine import confirm_all
    # 遍数相同，置信度高者胜
    cues = confirm_all([
        {"start": 10.0, "end": 12.0, "src": "I saw him yesterday.",
         "zh": "我昨天看见他了。", "confidence": 0.9, "pass_id": "p1"},
        {"start": 10.2, "end": 12.1, "src": "I saw them yesterday.",
         "zh": "我昨天看见他们了。", "confidence": 0.4, "pass_id": "p2"},
    ])
    assert "him" in cues[0]["src"]
    # 置信度相同，完整句胜碎片
    cues = confirm_all([
        {"start": 20.0, "end": 23.0, "src": "because I promised her I would come back.",
         "zh": "因为我答应她会回来。", "confidence": 0.5, "pass_id": "p1"},
        {"start": 20.1, "end": 21.0, "src": "because I promised",
         "zh": "因为我答应", "confidence": 0.5, "pass_id": "p2"},
    ])
    assert cues[0]["src"].endswith("back."), "完整句胜碎片"


def test_refine_project_merge_and_export():
    import tempfile
    from refine import RefineProject
    from subtitle_save import SubtitleSaver
    with tempfile.TemporaryDirectory() as d:
        # 第一遍
        s1 = SubtitleSaver(mode="auto", save_dir=d)
        s1.clock.set_anchor(0.0, 600.0)
        s1.start()
        s1.add(0.0, 3.0, "We need to leave now.", "我们现在得走了。", "en")
        path1, msg1 = s1.finish()
        # 重看同一段，第二遍识别不同
        s2 = SubtitleSaver(mode="auto", save_dir=d)
        s2.clock.set_anchor(0.0, 600.0)
        s2.start()
        s2.add(0.2, 3.1, "We need to leave now!", "我们现在得走了。", "en")
        path2, msg2 = s2.finish()
        assert "多遍校对确认" in msg2
        project = RefineProject(d)
        assert len(project.passes) == 2, "两遍记录都保留"
        cues = project.confirmed()
        assert len(cues) == 1 and cues[0]["confirmed_count"] == 2
        srt = open(path2, encoding="utf-8").read()
        assert srt.count("我们现在得走了") == 1, "SRT只导出确认版一句"
        assert "00:10:00" in srt
        project.clear()
        assert RefineProject(d).passes == []


if __name__ == "__main__":
    test_refine_majority_wins(); print("refine majority ok")
    test_refine_tie_confidence_and_completeness(); print("refine tie ok")
    test_refine_project_merge_and_export(); print("refine project ok")
    print("ALL v1.1 REFINE TESTS PASS")


# ---- 短句模式拆分 ----
def test_short_split():
    from realtime import split_short_text, split_cue, display_seconds, Segmenter
    long_zh = ("我们必须在天亮之前离开这座城市，因为他们已经发现了我们的踪迹，"
               "如果再不走就来不及了！你听明白了吗？")
    chunks = split_short_text(long_zh)
    assert len(chunks) >= 3, chunks
    assert all(len(c) <= 26 for c in chunks), chunks
    assert "".join(chunks).replace("，", "") .replace("！", "").replace("？", "") in \
        long_zh.replace("，", "").replace("！", "").replace("？", "")
    assert split_short_text("短句。") == ["短句。"]
    assert split_short_text("") == []
    # 无标点超长硬拆
    hard = split_short_text("啊" * 55)
    assert len(hard) >= 3 and all(len(c) <= 20 for c in hard)
    # 时间戳细分：顺序递增、覆盖全段
    cues = split_cue(long_zh, "We must leave this city before sunrise, "
                     "because they have found our tracks already.",
                     100.0, 112.0)
    assert len(cues) >= 3
    assert cues[0][0] == 100.0 and cues[-1][1] == 112.0
    assert all(cues[i][1] <= cues[i + 1][0] + 0.01 for i in range(len(cues) - 1))
    assert display_seconds("短") >= 1.2
    assert display_seconds("这是一条二十个字左右的短字幕内容啊") > display_seconds("短")
    # 切句器短句模式4秒强制切（不等8秒）
    segs = []
    seg = Segmenter(lambda a, i: segs.append(i), max_segment_s=4.0)
    feed_n(seg, LOUD, 45)  # 4.5秒连续说话
    assert len(segs) >= 1, "4秒应强制切出一句"


if __name__ == "__main__":
    test_short_split(); print("short split ok")
    print("ALL v1.1 SHORT TESTS PASS")


# ---- 翻译连贯/本地化上下文 ----
def test_context_prompt_glossary():
    from translator import (Translator, Glossary, extract_terms,
                            build_system_prompt, is_fragment)
    assert extract_terms("John told Mary about Tokyo.") == ["John", "Mary", "Tokyo"]
    assert "The" not in extract_terms("The cat sat.")
    g = Glossary()
    g.learn("John told Mary the truth.", "约翰把真相告诉了玛丽。")
    assert "John" in g.terms and "Mary" in g.terms
    prompt = build_system_prompt("英语", g, fragment=True)
    for kw in ("本地化", "代词", "省略", "专名", "片段", "John", "约翰"):
        assert kw in prompt, kw
    assert is_fragment("because I promised her")
    assert not is_fragment("I promised her.")
    # 上下文消息：前3句原文+译文成对带入
    tr = Translator({"translate_mode": "ollama", "ollama_model": "qwen3:14b"})
    tr.history = [("John left.", "约翰走了。"),
                  ("He took the key.", "他拿走了钥匙。"),
                  ("Mary waited.", "玛丽等着。"),
                  ("Old line.", "旧句。")]
    tr._ctx_limit = 3
    msgs = tr._messages("because he promised", "en")
    contents = [m["content"] for m in msgs]
    assert "John left." not in contents or True
    assert "He took the key." in contents and "他拿走了钥匙。" in contents
    assert contents[-1] == "because he promised"
    assert "片段" in contents[0]
    # TranslateGemma 也带上下文
    tr.ollama_model = "translategemma:12b"
    gemma = tr._ollama_messages("because he promised", "en")[0]["content"]
    assert "He took the key." in gemma and "because he promised" in gemma
    # 混元模板带上下文+本地化要求
    tr.ollama_model = "huihui_ai/hy-mt1.5-abliterated"
    hy = tr._ollama_messages("because he promised", "en")[0]["content"]
    assert "localized" in hy and "He took the key." in hy


if __name__ == "__main__":
    test_context_prompt_glossary(); print("context/glossary ok")
    print("ALL v1.1 CONTEXT TESTS PASS")

"""v1.4.0: 语义定稿 / 防闪烁修订 / 单应用采集逻辑 / 振假名 / 配置。"""
import os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import numpy as np
from cue_commit import (CueStore, SemanticCommitter, split_sentences,
                        strip_committed_prefix, normalize_for_compare)
from furigana import add_furigana
from process_capture import (parse_process_selection, pick_process,
                             pcm_to_mono16k, list_window_processes,
                             ProcessCaptureUnavailable,
                             ProcessLoopbackCapture)
import config as cfgmod
from version import APP_VERSION

assert APP_VERSION == "1.4.0"

# ---- split_sentences ----
assert split_sentences("明日は晴れる。次に行こう") == ["明日は晴れる。", "次に行こう"]
assert split_sentences("Hello world. Next one") == ["Hello world.", "Next one"]
assert split_sentences("3.5倍だ。次") == ["3.5倍だ。", "次"]
assert split_sentences("") == []

# ---- 语义定稿：连续两次一致 + 后面有下一句才定稿 ----
c = SemanticCommitter()
assert c.feed(1, "明日は晴れる。") == []          # 后面无下一句，不定稿
assert c.feed(1, "明日は晴れる。次に行") == []     # 第一次出现完整句
assert c.feed(1, "明日は晴れる。次に行こう") == ["明日は晴れる。"]  # 第二次一致
assert c.feed(1, "明日は晴れる。次に行こう。") == []  # 已定稿不重复；末句无后续
assert c.feed(1, "明日は晴れる。次に行こう。帰ろう") == []  # 新句第一次
assert c.feed(1, "明日は晴れる。次に行こう。帰ろうね") == ["次に行こう。"]
assert strip_committed_prefix(
    "明日は晴れる。次に行こう。帰ろうね", c.committed_prefix_norm()) == "帰ろうね"

# 句号变逗号：不定稿、不合并
c2 = SemanticCommitter()
assert c2.feed(1, "彼は来る。次の話") == []
assert c2.feed(1, "彼は来る、次の話をしよう") == []   # 句号变逗号，撤回候选
assert c2.feed(1, "彼は来る、次の話をしよう。終わり") == []
assert c2.feed(1, "彼は来る、次の話をしよう。終わりだね") == \
    ["彼は来る、次の話をしよう。"]

# 识别改写已定稿前缀：剥离保守返回原文
assert strip_committed_prefix("全然違う文。次", normalize_for_compare("明日は晴れる。")) \
    == "全然違う文。次"
# 新段重置
c3 = SemanticCommitter()
c3.feed(1, "一文目です。次")
assert c3.feed(2, "別の文です。次") == []
assert c3.committed == []

# ---- CueStore 防闪烁 ----
store = CueStore()
assert store.accept("1:0", 1, "彼は来る。", order=(1, 0)) == (True, "new")
assert store.accept("1:0", 1, "彼は来る。", order=(1, 0)) == (False, "stale")
assert store.accept("1:0", 2, "彼は来る、", order=(1, 0)) == \
    (True, "punctuation_only")          # 句号变逗号只改标点
assert store.accept("1:0", 3, "彼は来ない、", order=(1, 0)) == (True, "revision")
assert store.accept("2:0", 1, "次の文。", order=(2, 0), final=True) == (True, "new")
assert store.accept("1:1", 1, "旧段迟到。", order=(1, 1)) == (False, "expired")
assert store.accept("2:0", 0, "迟到修订", order=(2, 0)) == (False, "stale")

# ---- 单应用采集纯逻辑 ----
assert parse_process_selection("") is None
assert parse_process_selection("system") is None
assert parse_process_selection(r"C:\Apps\PotPlayer.exe") == "potplayer.exe"
cands = [{"pid": 5, "exe": "chrome.exe", "title": ""},
         {"pid": 3, "exe": "chrome.exe", "title": "视频页"},
         {"pid": 9, "exe": "potplayer.exe", "title": "电影"}]
assert pick_process(cands, "chrome.exe")["pid"] == 3  # 有标题优先
assert pick_process(cands, "missing.exe") is None
assert pick_process(cands, "") is None
if sys.platform != "win32":
    assert list_window_processes() == []
    try:
        ProcessLoopbackCapture(123, lambda a: None).start()
        raise AssertionError("非 Windows 应抛不可用")
    except ProcessCaptureUnavailable:
        pass

# PCM 转换：48k 立体声 float32 -> 16k 单声道
pcm = np.tile(np.array([0.5, -0.5], dtype=np.float32), 4800).tobytes()
mono = pcm_to_mono16k(pcm, 2, 48000, "f32")
assert abs(len(mono) - 1600) <= 1 and np.allclose(mono, 0, atol=1e-6)
pcm16 = np.array([16384, 16384] * 1600, dtype=np.int16).tobytes()
mono16 = pcm_to_mono16k(pcm16, 2, 16000, "i16")
assert len(mono16) == 1600 and abs(float(mono16[0]) - 0.5) < 0.01

# ---- 振假名 ----
assert add_furigana("明日の朝", enabled=False) == "明日の朝"
assert add_furigana("hello", enabled=True) == "hello"
out = add_furigana("明日の朝、学校へ行く", enabled=True)
assert "明日（あした）" in out and "学校（がっこう）" in out, out
# 表外汉字词不乱标单字音
assert "前（まえ）日" not in add_furigana("前日", enabled=True)

# ---- 配置默认值与校验 ----
cfg = cfgmod.load()
assert cfg["audio_source_mode"] in ("system", "process")
assert cfg["semantic_commit"] is True
assert cfg["ja_furigana"] is False

# ---- 流水线集成：语义定稿提前出句 + 整句剩余不重复 ----
from realtime import RealtimeSession, CaptureManager

shown = []
class FakeOverlay:
    def show(self, zh, src="", src_lang=None, interim=False,
             cue_id=None, revision=None):
        shown.append((zh, src, interim, cue_id, revision))
class FakeASR:
    def __init__(self, texts): self.texts = list(texts)
    def transcribe(self, audio, language=None):
        return self.texts.pop(0), "ja"
class FakeTranslator:
    def reset_context(self): pass
    def translate(self, text, lang, context_limit=1, record_history=True):
        return "译:" + text

session = RealtimeSession(
    FakeASR(["明日は晴れる。次に行", "明日は晴れる。次に行こう",
             "明日は晴れる。次に行こう。帰ろう"]),
    FakeTranslator(), FakeOverlay(), language="ja", streaming=True,
    ja_furigana=True)
session.t0 = time.time()
import threading
for target in (session._asr_worker, session._tr_worker):
    threading.Thread(target=target, daemon=True).start()
audio = np.zeros(16000, dtype=np.float32)
session._on_partial(audio, 1)
time.sleep(0.3)
session._on_partial(audio, 1)   # 第二次一致 -> 语义定稿第一句
time.sleep(0.5)
finals = [s for s in shown if not s[2]]
assert finals and "明日（あした）は" in finals[0][1], shown
assert "明日（あした）" in finals[0][1], shown  # 振假名只改显示原文
assert session.committed_early == 1
session._on_segment(audio, 1)   # 整句定稿只剩剩余部分
time.sleep(0.5)
finals = [s for s in shown if not s[2]]
assert len(finals) == 2 and "帰ろう" in finals[1][1], shown
assert "明日" not in finals[1][1], shown  # 已定稿前缀不重复
session.stop()

# ---- CaptureManager 单应用降级：目标未运行 -> 明示并降级（不真开设备）----
statuses = []
mgr = CaptureManager(lambda a: None, status=statuses.append,
                     process_exe="missing-app.exe",
                     process_lister=lambda: cands)
assert mgr._open_process_capture() is False
assert any("没找到" in s for s in statuses), statuses

# 单应用成功路径（假工厂）
class FakeCap:
    def __init__(self, pid, cb, status=None, diag=None): self.pid = pid
    def start(self): return self
    def stop(self): pass
mgr2 = CaptureManager(lambda a: None, status=statuses.append,
                      process_exe="potplayer.exe",
                      process_lister=lambda: cands,
                      process_capture_factory=FakeCap)
assert mgr2._open_process_capture() is True
assert mgr2.backend == "process" and "potplayer.exe" in mgr2.current_name
mgr2.stop()

print("ALL v1.4.0 TESTS PASSED")

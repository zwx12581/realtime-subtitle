"""v0.8 单测：流式临时字幕/切句提速/流水线/延迟统计/字幕保存三档。"""
import os, sys, tempfile, time, unittest
from datetime import datetime

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import realtime as rt
from subtitle_save import SubtitleSaver, srt_time

SR = rt.SAMPLE_RATE
LOUD = np.ones(SR // 10, dtype=np.float32) * 0.1    # 0.1秒语音块
QUIET = np.zeros(SR // 10, dtype=np.float32)        # 0.1秒静音块


class TestSegmenterStreaming(unittest.TestCase):
    def test_partial_then_final_same_seg(self):
        partials, finals = [], []
        seg = rt.Segmenter(on_segment=lambda a, i: finals.append(i),
                           on_partial=lambda a, i: partials.append(i),
                           end_silence_s=0.35)
        for _ in range(30):          # 3秒语音
            seg.feed(LOUD)
        self.assertTrue(partials, "说话中应发临时快照")
        self.assertTrue(all(i == 0 for i in partials))
        for _ in range(4):           # 0.4秒静音 > 0.35 切句
            seg.feed(QUIET)
        self.assertEqual(finals, [0])

    def test_shorter_silence_cuts_earlier(self):
        finals = []
        seg = rt.Segmenter(on_segment=lambda a, i: finals.append(i),
                           end_silence_s=0.35)
        for _ in range(10):
            seg.feed(LOUD)
        for _ in range(3):           # 0.3秒静音还不够
            seg.feed(QUIET)
        self.assertEqual(finals, [])
        seg.feed(QUIET)              # 0.4秒 > 0.35
        self.assertEqual(finals, [0])


class FakeASR:
    def transcribe(self, audio, language=None):
        time.sleep(0.05)
        return "hello world", "en"


class FakeTranslator:
    def __init__(self):
        self.calls = []

    def reset_context(self):
        pass

    def translate(self, text, lang, context_limit=None, record_history=True):
        self.calls.append((text, context_limit, record_history))
        time.sleep(0.05)
        return "你好世界"


class FakeOverlay:
    def __init__(self):
        self.shows = []

    def show(self, zh, src="", src_lang=None, interim=False):
        self.shows.append((zh, interim))


class TestPipeline(unittest.TestCase):
    def _session(self, saver=None):
        overlay, tr = FakeOverlay(), FakeTranslator()
        statuses = []
        sess = rt.RealtimeSession(FakeASR(), tr, overlay,
                                  status=statuses.append, saver=saver)
        sess.t0 = time.time()
        import threading
        for target in (sess._asr_worker, sess._tr_worker):
            t = threading.Thread(target=target, daemon=True)
            t.start(); sess._threads.append(t)
        return sess, overlay, tr, statuses

    def test_partial_interim_final_replaces_and_saves_final_only(self):
        with tempfile.TemporaryDirectory() as d:
            saver = SubtitleSaver(mode="auto", save_dir=d)
            sess, overlay, tr, statuses = self._session(saver)
            saver.start()
            audio = np.ones(SR, dtype=np.float32) * 0.1
            sess._on_partial(audio, 0)
            time.sleep(0.3)
            self.assertIn(("你好世界", True), overlay.shows)
            sess._on_segment(audio, 0)
            time.sleep(0.4)  # v1.3.4 停止作废在途任务，等定稿显示后再停
            sess.stop()
            path, msg = sess.finish_save()
            self.assertEqual(overlay.shows[-1], ("你好世界", False))
            self.assertEqual(saver.count, 1)          # 临时字幕不入档
            self.assertTrue(os.path.exists(path))
            self.assertTrue(any("识别" in s and "ms" in s for s in statuses))
            self.assertEqual(len(sess.latencies), 1)
            # 临时翻译不记上下文，定稿记；v1.1短句模式定稿带前3句、
            # 临时带前2句上下文，保证短句前后逻辑连贯
            self.assertIn(("hello world", 1, False), tr.calls)  # v1.3.2 上下文瘦身
            self.assertIn(("hello world", 1, True), tr.calls)

    def test_stale_partial_dropped_after_final(self):
        sess, overlay, tr, _ = self._session()
        audio = np.ones(SR, dtype=np.float32) * 0.1
        sess._on_segment(audio, 0)
        sess._on_partial(audio, 0)     # 定稿后同句临时应丢弃
        time.sleep(0.4)
        sess.stop()
        sess.finish_save()
        self.assertEqual(overlay.shows, [("你好世界", False)])


class TestSaver(unittest.TestCase):
    def _saver(self, mode, d):
        return SubtitleSaver(mode=mode, save_dir=d,
                             now=lambda: datetime(2026, 12, 13, 0, 45, 0))

    def test_auto_incremental_bilingual(self):
        with tempfile.TemporaryDirectory() as d:
            sv = self._saver("auto", d)
            path = sv.start()
            self.assertTrue(path.endswith("实时字幕-20261213-004500.srt"))
            sv.add(1.0, 3.5, "hello", "你好", "en")
            # 增量写：没 finish 文件里已有内容（崩溃不丢）
            with open(path, encoding="utf-8") as f:
                content = f.read()
            self.assertIn("00:00:01,000 --> 00:00:03,500", content)
            self.assertIn("你好\nhello", content)
            sv.add(4.0, 6.0, "中文原文", "中文原文", "zh")
            out, msg = sv.finish()
            self.assertEqual(out, path)
            with open(sv.txt_path, encoding="utf-8") as f:
                txt = f.read()
            self.assertIn("[00:00:01] hello", txt)
            self.assertIn("2 句", msg)

    def test_ask_save_and_discard(self):
        with tempfile.TemporaryDirectory() as d:
            sv = self._saver("ask", d)
            sv.start()
            sv.add(0, 2, "hi", "嗨", "en")
            self.assertEqual(os.listdir(d), [])       # 询问前不写文件
            path, _ = sv.finish(ask_callback=lambda n: True)
            self.assertTrue(os.path.exists(path))
            sv2 = self._saver("ask", d)
            sv2.add(0, 2, "hi", "嗨", "en")
            path2, msg2 = sv2.finish(ask_callback=lambda n: False)
            self.assertIsNone(path2)
            self.assertIn("放弃", msg2)

    def test_off_and_empty(self):
        with tempfile.TemporaryDirectory() as d:
            sv = self._saver("off", d)
            sv.start(); sv.add(0, 2, "hi", "嗨", "en")
            path, _ = sv.finish()
            self.assertIsNone(path)
            self.assertEqual(os.listdir(d), [])
            sv2 = self._saver("auto", d)
            sv2.start()
            path2, msg2 = sv2.finish()                # 空会话不留空文件
            self.assertIsNone(path2)
            self.assertEqual(os.listdir(d), [])

    def test_srt_time(self):
        self.assertEqual(srt_time(3661.5), "01:01:01,500")
        self.assertEqual(srt_time(-1), "00:00:00,000")


if __name__ == "__main__":
    unittest.main(verbosity=2)

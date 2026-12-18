"""v1.2.3 热修单测：重复句抑制 + 任务栏图标强修复。"""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import numpy as np
from realtime import (Segmenter, is_duplicate_cue, normalize_text,
                      split_cue, text_similarity)
from translator import strip_echo
from version import APP_VERSION

ROOT = os.path.join(os.path.dirname(__file__), "..")


class TestDedupe(unittest.TestCase):
    def test_similarity(self):
        self.assertEqual(text_similarity("你好，世界！", "你好世界"), 1.0)
        self.assertLess(text_similarity("我们走吧", "他来了吗"), 0.85)

    def test_duplicate_within_window_suppressed(self):
        recent = [(10.0, "We need to leave now.", "我们现在得走了。")]
        self.assertTrue(is_duplicate_cue(
            "We need to leave now", "我们现在得走了", recent, 14.0))
        # v1.3.6: 原文是新句即使译文相同也放行（防误杀）
        self.assertFalse(is_duplicate_cue(
            "Something else entirely here", "我们现在得走了！", recent, 20.0))

    def test_genuine_repeat_after_window_allowed(self):
        recent = [(10.0, "We need to leave now.", "我们现在得走了。")]
        self.assertFalse(is_duplicate_cue(
            "We need to leave now.", "我们现在得走了。", recent, 75.0))  # v1.3.6 窗口60秒

    def test_short_cue_not_suppressed(self):
        recent = [(10.0, "Okay.", "好的。")]
        self.assertFalse(is_duplicate_cue("Okay.", "好的。", recent, 12.0))

    def test_new_sentence_allowed(self):
        recent = [(10.0, "We need to leave now.", "我们现在得走了。")]
        self.assertFalse(is_duplicate_cue(
            "The train is coming.", "火车来了。", recent, 14.0))

    def test_strip_echo_prefix(self):
        hist = [("We need to leave now.", "我们现在得走了。")]
        self.assertEqual(strip_echo("我们现在得走了。火车来了。", hist),
                         "火车来了。")
        self.assertEqual(strip_echo("我们现在得走了。\n火车来了。", hist),
                         "火车来了。")

    def test_strip_echo_keeps_new_and_exact(self):
        hist = [("a", "我们现在得走了。")]
        self.assertEqual(strip_echo("火车来了。", hist), "火车来了。")
        # 与上文完全相同不剥（真重复交给下游时间窗判断）
        self.assertEqual(strip_echo("我们现在得走了。", hist), "我们现在得走了。")

    def test_strip_self_repeat(self):
        self.assertEqual(strip_echo("火车来了。火车来了。", []), "火车来了。")

    def test_split_cue_no_consecutive_dup_chunks(self):
        cues = split_cue("我们现在得走了。我们现在得走了。火车已经进站了，"
                         "大家赶紧上车吧，不要错过这一班。",
                         "src", 0.0, 8.0)
        zhs = [c[3] for c in cues]
        for a, b in zip(zhs, zhs[1:]):
            self.assertNotEqual(normalize_text(a), normalize_text(b))

    def test_segmenter_flush_clears_preroll(self):
        got = []
        seg = Segmenter(on_segment=lambda a, i: got.append(i),
                        end_silence_s=0.2)
        loud = np.ones(1600, dtype=np.float32) * 0.2
        quiet = np.zeros(1600, dtype=np.float32)
        for _ in range(10):
            seg.feed(loud)
        for _ in range(2):
            seg.feed(quiet)
        self.assertEqual(got, [0])
        self.assertEqual(seg.preroll, [])
        self.assertEqual(seg.preroll_s, 0.0)


class TestTaskbarIcon(unittest.TestCase):
    def test_version(self):
        self.assertTrue(APP_VERSION)
        with open(os.path.join(ROOT, "app", "VERSION.txt")) as f:
            self.assertEqual(f.read().strip(), APP_VERSION)

    def test_icon_png_sizes_exist(self):
        for size in (16, 24, 32, 48, 64, 128, 256):
            p = os.path.join(ROOT, "app", "icons", f"app-{size}.png")
            self.assertTrue(os.path.exists(p), p)
            with open(p, "rb") as f:
                self.assertEqual(f.read(8), b"\x89PNG\r\n\x1a\n")

    def test_main_iconphoto_and_aumid(self):
        src = open(os.path.join(ROOT, "app", "main.py")).read()
        self.assertIn("iconphoto(True", src)
        self.assertIn("Vencent.RealtimeSubtitle.App.1", src)

    def test_installer_shortcut_aumid(self):
        src = open(os.path.join(
            ROOT, "installer-src", "installer", "main.go")).read()
        self.assertIn('const appVersion = "', src)  # 版本随发布更新
        self.assertIn("System.AppUserModel.ID", src)
        self.assertIn("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3", src)
        self.assertIn("SHGetPropertyStoreFromParsingName", src)
        self.assertIn("setShortcutAppUserModelID(link)", src)
        self.assertIn("Vencent.RealtimeSubtitle.App.1", src)

    def test_launcher_aumid(self):
        src = open(os.path.join(
            ROOT, "installer-src", "launcher", "main.go")).read()
        self.assertIn("SetCurrentProcessExplicitAppUserModelID", src)
        self.assertIn("Vencent.RealtimeSubtitle.App.1", src)

    def test_overlay_generation_guard(self):
        src = open(os.path.join(ROOT, "app", "overlay.py")).read()
        self.assertIn("_show_gen", src)


if __name__ == "__main__":
    unittest.main()

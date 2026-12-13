"""v1.2.2 热修单测：抓取回退链/无声试抓/soundcard兜底/根因回归。"""
import os, sys, time, unittest
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import realtime as rt
from test_device_follow import FakePA, FakeStream, state, dev


class FailPA(FakePA):
    """指定 loopback index 打开必失败。"""
    def __init__(self, st, fail_idx=()):
        super().__init__(st); self.fail_idx = set(fail_idx)
    def open(self, **kw):
        if kw["input_device_index"] in self.fail_idx:
            raise OSError(f"mock open fail idx={kw['input_device_index']}")
        return super().open(**kw)


class VariantPA(FakePA):
    """原生参数失败，48000/2/f32 才成功。"""
    def open(self, **kw):
        if not (kw["rate"] == 48000 and kw["channels"] == 2
                and kw["format"] == 0x00000001):
            raise OSError("mock variant fail")
        return super().open(**kw)


def mgr(st, pa_cls=FakePA, clock=None, **kw):
    pa_kw = kw.pop("pa_kw", {})
    status = kw.pop("status", lambda s: None)
    return rt.CaptureManager(lambda a: None, status=status,
                             pa_factory=lambda: pa_cls(st, **pa_kw)
                             if pa_cls is FailPA else pa_cls(st),
                             clock=clock or time.time, **kw)


class TestRootCause(unittest.TestCase):
    def test_session_stores_audio_device(self):
        # v1.2.1 根因：RealtimeSession 漏存 audio_device，start 必抛
        # AttributeError 且被 Tk 回调吞掉 -> 电平0/设备未知/等待语音
        s = rt.RealtimeSession(None, None, None, audio_device="耳机 (EQ-G2)")
        self.assertEqual(s.audio_device, "耳机 (EQ-G2)")
        s2 = rt.RealtimeSession(None, None, None)
        self.assertEqual(s2.audio_device, rt.FOLLOW_DEFAULT)

    def test_diag_log_key_fixed(self):
        src = open(os.path.join(os.path.dirname(__file__), "..", "app",
                                "main.py"), encoding="utf-8").read()
        self.assertNotIn("asr_model_realtime", src)
        self.assertIn("cfg.get('asr_model')", src)

    def test_version_consistent(self):
        from version import APP_VERSION
        self.assertEqual(APP_VERSION, "1.2.3")
        vtxt = open(os.path.join(os.path.dirname(__file__), "..", "app",
                                 "VERSION.txt")).read().strip()
        self.assertEqual(vtxt, "1.2.3")


class TestFallbackChain(unittest.TestCase):
    def test_selected_device_fails_falls_to_next(self):
        st = state(default=2)  # 默认耳机 loopback idx=3 打开失败
        statuses, diags = [], []
        m = mgr(st, FailPA, status=statuses.append, diag=diags.append,
                pa_kw={"fail_idx": {3}})
        name = m.start()
        self.assertEqual(name, "Speakers (Realtek)")  # 回退到下一设备
        self.assertTrue(any("打开回环失败" in d for d in diags))
        self.assertTrue(any("自动改抓" in s for s in statuses))
        m.stop()

    def test_param_variant_fallback(self):
        st = state(default=4)  # 蓝牙 8000Hz/1ch 原生失败 -> 48000/2 成功
        st["devices"][5] = dev("AirPods Hands-Free [Loopback]", 5,
                               loop=True, rate=8000, ch=1)
        m = mgr(st, VariantPA)
        self.assertEqual(m.start(), "AirPods Hands-Free")
        self.assertTrue(any("rate=48000" in a and "成功" in a
                            for a in m.attempts))
        m.stop()

    def test_all_fail_error_summary(self):
        st = state(default=0)
        m = mgr(st, FailPA, pa_kw={"fail_idx": {1, 3, 5}},
                soundcard_factory=lambda: (_ for _ in ()).throw(
                    RuntimeError("no soundcard")))
        with self.assertRaises(RuntimeError) as cm:
            m.start()
        self.assertIn("全部设备都打不开", str(cm.exception))

    def test_soundcard_fallback(self):
        class FakeMic:
            def recorder(self, samplerate, channels):
                class Rec:
                    def __enter__(s): return s
                    def __exit__(s, *a): pass
                    def record(s, numframes):
                        time.sleep(0.01)
                        return np.ones((numframes, 2), dtype=np.float32) * 0.1
                return Rec()
        class FakeSpeaker:
            name = "耳机 (EQ-G2)"
        class FakeSC:
            @staticmethod
            def all_speakers(): return [FakeSpeaker()]
            @staticmethod
            def default_speaker(): return FakeSpeaker()
            @staticmethod
            def get_microphone(id, include_loopback):
                assert include_loopback
                return FakeMic()
        got = []
        st = state(default=0)
        m = rt.CaptureManager(got.append, status=lambda s: None,
                              pa_factory=lambda: FailPA(st, {1, 3, 5}),
                              soundcard_factory=lambda: FakeSC)
        self.assertEqual(m.start(), "耳机 (EQ-G2)")
        self.assertEqual(m.backend, "soundcard")
        time.sleep(0.1)
        self.assertGreater(m.level, 0)
        self.assertTrue(got)
        m.stop()


class TestProbeWatchdog(unittest.TestCase):
    def test_silent_device_probes_and_locks_signal(self):
        now = [1000.0]
        st = state(default=2)  # 耳机默认但无声
        statuses = []
        m = mgr(st, status=statuses.append, clock=lambda: now[0],
                probe_after_s=8, probe_each_s=4)
        m.start()
        self.assertEqual(m.current_name, "Headphones (USB)")
        now[0] += 9
        self.assertTrue(m.poll_once())  # 无声 -> 试抓音箱
        self.assertEqual(m.current_name, "Speakers (Realtek)")
        # 音箱有信号：模拟回调
        m.max_level = 0.05
        m.device_levels["Speakers (Realtek)"] = 0.05
        now[0] += 5
        self.assertFalse(m.poll_once())  # 锁定，不再切
        self.assertTrue(m._signal_found)
        self.assertTrue(any("锁定该设备" in s for s in statuses))
        m.stop()

    def test_all_silent_returns_first_and_summarizes(self):
        now = [1000.0]
        st = state(default=2)
        statuses = []
        m = mgr(st, status=statuses.append, clock=lambda: now[0],
                probe_after_s=8, probe_each_s=4)
        m.start()
        for _ in range(6):
            now[0] += 9
            m.poll_once()
            if m._probe_done:
                break
        self.assertTrue(m._probe_done)
        self.assertEqual(m.current_name, "Headphones (USB)")  # 回首选
        self.assertTrue(any("全部输出设备都无声" in s for s in statuses))
        m.stop()

    def test_level_not_frozen_by_pause(self):
        # 暂停冻结切句器，但抓取回调电平照常更新
        seg = rt.Segmenter(on_segment=lambda a: None)
        seg.paused = True
        st = state(default=0)
        m = rt.CaptureManager(seg.feed, pa_factory=lambda: FakePA(st))
        m.start()
        cb = m.stream.cb
        data = (np.ones(1024 * 2, dtype=np.float32) * 0.2).tobytes()
        cb(data, 1024, None, None)
        self.assertGreater(m.level, 0)
        self.assertGreater(m.frames, 0)
        m.stop()


class TestTaskbarIcon(unittest.TestCase):
    def test_app_user_model_id_before_window(self):
        src = open(os.path.join(os.path.dirname(__file__), "..", "app",
                                "main.py"), encoding="utf-8").read()
        self.assertIn("SetCurrentProcessExplicitAppUserModelID", src)
        self.assertLess(src.index("set_app_user_model_id()  # 必须在建窗口前"),
                        src.index("root = tk.Tk()"))
        self.assertIn("iconbitmap(default=", src)


if __name__ == "__main__":
    unittest.main(verbosity=2)

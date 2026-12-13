"""v0.3 设备热切换单测：mock PyAudio，模拟插耳机默认设备变化。"""
import os, sys, unittest
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import realtime as rt

def dev(name, idx, loop=False, rate=48000, ch=2, out=2):
    return {"name": name, "index": idx, "hostApi": 0, "isLoopbackDevice": loop,
            "defaultSampleRate": rate, "maxInputChannels": ch if loop else 0,
            "maxOutputChannels": 0 if loop else out}

class FakeStream:
    def __init__(self, cb): self.cb, self.closed = cb, False
    def start_stream(self): pass
    def stop_stream(self): pass
    def close(self): self.closed = True

class FakePA:
    """devices/default 由外部 state 控制，模拟插拔。"""
    def __init__(self, state): self.state, self.terminated, self.opened = state, False, []
    def get_host_api_info_by_type(self, t): return {"index": 0, "defaultOutputDevice": self.state["default"]}
    def get_device_count(self): return len(self.state["devices"])
    def get_device_info_by_index(self, i): return self.state["devices"][i]
    def open(self, **kw):
        self.opened.append(kw["input_device_index"])
        return FakeStream(kw["stream_callback"])
    def terminate(self): self.terminated = True

def state(default=0):
    return {"default": default, "devices": [
        dev("Speakers (Realtek)", 0), dev("Speakers (Realtek) [Loopback]", 1, loop=True),
        dev("Headphones (USB)", 2), dev("Headphones (USB) [Loopback]", 3, loop=True),
        dev("AirPods Hands-Free", 4), dev("AirPods Hands-Free [Loopback]", 5, loop=True, rate=8000, ch=1),
    ]}

class TestDeviceFollow(unittest.TestCase):
    def test_list_and_resolve(self):
        ds = rt.list_render_devices(FakePA(state()))
        self.assertEqual([d["name"] for d in ds],
                         ["Speakers (Realtek)", "Headphones (USB)", "AirPods Hands-Free"])
        self.assertTrue(ds[0]["is_default"]); self.assertTrue(ds[2]["bluetooth"])
        self.assertEqual(rt.resolve_device("", ds)[0]["name"], "Speakers (Realtek)")
        self.assertEqual(rt.resolve_device("Headphones (USB)", ds)[0]["name"], "Headphones (USB)")
        d, warn = rt.resolve_device("不存在的设备", ds)
        self.assertEqual(d["name"], "Speakers (Realtek)"); self.assertIn("不可用", warn)

    def test_follow_default_switch_on_headphone_plug(self):
        st = state(default=0); statuses, switches = [], []
        mgr = rt.CaptureManager(lambda a: None, selection="",
                                status=statuses.append, on_switch=switches.append,
                                pa_factory=lambda: FakePA(st))
        self.assertEqual(mgr.start(), "Speakers (Realtek)")
        self.assertFalse(mgr.poll_once())          # 默认没变，不切
        st["default"] = 2                           # 插耳机，Windows 切默认
        self.assertTrue(mgr.poll_once())
        self.assertEqual(mgr.current_name, "Headphones (USB)")
        self.assertEqual(switches, ["Headphones (USB)"])
        self.assertTrue(any("自动跟随" in s for s in statuses))
        st["default"] = 0                           # 拔耳机，切回音箱
        self.assertTrue(mgr.poll_once())
        self.assertEqual(mgr.current_name, "Speakers (Realtek)")
        mgr.stop()

    def test_manual_selection_ignores_default_change(self):
        st = state(default=0)
        mgr = rt.CaptureManager(lambda a: None, selection="Headphones (USB)",
                                pa_factory=lambda: FakePA(st))
        mgr.start(); st["default"] = 4
        self.assertFalse(mgr.poll_once())
        self.assertEqual(mgr.current_name, "Headphones (USB)")
        mgr.stop()

    def test_manual_device_removed_falls_back(self):
        st = state(default=0); statuses = []
        mgr = rt.CaptureManager(lambda a: None, selection="Headphones (USB)",
                                status=statuses.append, pa_factory=lambda: FakePA(st))
        mgr.start()
        st["devices"] = st["devices"][:2]           # 耳机被拔
        self.assertTrue(mgr.poll_once())
        self.assertEqual(mgr.current_name, "Speakers (Realtek)")
        mgr.stop()

    def test_bluetooth_low_rate_resample(self):
        mono = rt.resample_mono(np.ones(8000, dtype=np.float32), 1, 8000)
        self.assertEqual(len(mono), 16000)
        stereo = rt.resample_mono(np.ones(48000 * 2, dtype=np.float32), 2, 48000)
        self.assertEqual(len(stereo), 16000)

    def test_segmenter_reset_discards_partial(self):
        got = []
        seg = rt.Segmenter(on_segment=got.append)
        seg.feed(np.ones(16000, dtype=np.float32) * 0.1)  # 1 秒语音
        seg.reset()
        seg.feed(np.zeros(16000, dtype=np.float32))       # 静音不应触发整句
        self.assertEqual(got, [])

if __name__ == "__main__":
    unittest.main(verbosity=2)

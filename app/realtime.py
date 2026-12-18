"""实时模式：WASAPI 回环抓系统声音 -> 自适应 VAD 整句切分 -> 识别 -> 上下文翻译 -> 悬浮窗。

v0.2 切句改进（修 v0.1 碎片翻译）：自适应噪声底、整句才送翻译、
短于 0.5 秒的碎片丢弃、最长 12 秒强制切分。
v0.3 修戴耳机没字幕：默认跟随系统默认输出设备，插拔耳机自动重开回环抓取；
设置里也可手动指定音箱/耳机。蓝牙耳机低采样率（8/16kHz 通话模式）自动重采样。
"""
import difflib, queue, re, threading, time

import numpy as np

SAMPLE_RATE = 16000
MIN_SPEECH_S = 0.5
MAX_SEGMENT_S = 8.0   # v0.8 长句8秒强制切（旧12），少等
END_SILENCE_S = 0.35  # v0.8 缩短：停顿0.35秒即切句（旧0.65）


FOLLOW_DEFAULT = ""   # config audio_device 为空 = 跟随系统默认
POLL_INTERVAL_S = 1.0
_BLUETOOTH_HINTS = ("bluetooth", "hands-free", "hands free", "headset",
                    "airpods", "蓝牙", "耳机")


def is_bluetooth_device(name):
    n = (name or "").lower()
    return any(h in n for h in _BLUETOOTH_HINTS)


def resample_mono(audio, channels, rate):
    """多声道 float32 -> 16kHz 单声道。蓝牙通话模式 8kHz 也能正确升采样。"""
    audio = np.asarray(audio, dtype=np.float32).reshape(-1, max(1, channels))
    mono = audio.mean(axis=1)
    if rate and rate != SAMPLE_RATE and len(mono):
        n_out = max(1, int(len(mono) * SAMPLE_RATE / rate))
        idx = np.linspace(0, len(mono) - 1, n_out)
        mono = np.interp(idx, np.arange(len(mono)), mono).astype(np.float32)
    return mono


def _loopback_for(pa, render_name):
    """按输出设备名找对应的 WASAPI 回环设备（名字互为子串即匹配）。"""
    fallback = None
    for i in range(pa.get_device_count()):
        dev = pa.get_device_info_by_index(i)
        if not dev.get("isLoopbackDevice"):
            continue
        if render_name and (render_name in dev["name"] or
                            dev["name"].replace(" [Loopback]", "") in render_name):
            return dev
        if fallback is None:
            fallback = dev
    return fallback


def list_render_devices(pa=None):
    """列出可用输出设备：[{name, loopback_index, rate, channels, is_default, bluetooth}]。

    pa 为空时临时建一个 PyAudio 枚举后释放（PortAudio 设备表在初始化时缓存，
    每次枚举/轮询都必须新建实例才能看到插拔后的新设备）。
    """
    own = pa is None
    if own:
        import pyaudiowpatch as pyaudio
        pa = pyaudio.PyAudio()
    try:
        try:
            import pyaudiowpatch as pyaudio
            wasapi_type = pyaudio.paWASAPI
        except ImportError:
            wasapi_type = 13  # paWASAPI 常量值（单测 mock 时无 pyaudiowpatch）
        wasapi = pa.get_host_api_info_by_type(wasapi_type)
        default_idx = wasapi["defaultOutputDevice"]
        devices, seen = [], set()
        for i in range(pa.get_device_count()):
            dev = pa.get_device_info_by_index(i)
            if dev.get("hostApi") != wasapi["index"]:
                continue
            if dev.get("isLoopbackDevice") or dev.get("maxOutputChannels", 0) <= 0:
                continue
            if dev["name"] in seen:
                continue
            loop = _loopback_for(pa, dev["name"])
            if loop is None:
                continue
            seen.add(dev["name"])
            devices.append({
                "name": dev["name"],
                "index": i,
                "loopback_index": loop["index"],
                "rate": int(loop["defaultSampleRate"]),
                "channels": int(loop["maxInputChannels"]) or 2,
                "is_default": i == default_idx,
                "bluetooth": is_bluetooth_device(dev["name"]),
            })
        return devices
    finally:
        if own:
            pa.terminate()


def default_device_name(pa=None):
    for d in list_render_devices(pa):
        if d["is_default"]:
            return d["name"]
    return None


def resolve_device(selection, devices):
    """按设置选设备：空/跟随默认 -> 系统默认；手动名匹配不到 -> 回退默认。
    返回 (device或None, 警告或None)。"""
    if not devices:
        return None, "未找到可用的声音输出设备"
    default = next((d for d in devices if d["is_default"]), devices[0])
    sel = (selection or "").strip()
    if not sel:
        return default, None
    for d in devices:
        if d["name"] == sel:
            return d, None
    for d in devices:
        if sel in d["name"] or d["name"] in sel:
            return d, None
    return default, f"设置的输出设备「{sel}」当前不可用，已改用系统默认「{default['name']}」"


def decide_switch(selection, current_name, devices):
    """纯逻辑（可单测）：当前应抓的设备名与正在抓的不同则需切换。
    返回 (target_device, warning)；target 为 None 表示不用切。"""
    target, warn = resolve_device(selection, devices)
    if target is None or target["name"] == current_name:
        return None, warn
    return target, warn


class CaptureManager:
    """WASAPI 回环抓取 + 设备热切换 + 无声自动试抓（v1.2.2 深修）。

    v1.2.1 用户实测：电平0.000、设备未知、永远等待语音。根因链：
    启动异常被 Tk 回调吞掉（pythonw 无控制台）+ 抓取失败无回退无报错。
    本版：①每种打开方式（设备×采样率×声道×格式）失败都记录并显示；
    ②选中设备打不开自动试默认/其他全部回环设备；③打开了但一直无声
    （抓错设备）自动逐个试抓其他设备，有信号的锁定，全无声回原设备
    并汇总各设备电平；④pyaudiowpatch 全失败时 soundcard COM 回环兜底。
    电平在抓取回调里计算，暂停联动冻结的是切句器，电平表不受影响。
    """

    def __init__(self, callback, selection=FOLLOW_DEFAULT, status=None,
                 pa_factory=None, poll_interval=POLL_INTERVAL_S, on_switch=None,
                 diag=None, probe_after_s=8.0, probe_each_s=4.0,
                 signal_threshold=0.001, probe_enabled=None,
                 soundcard_factory=None, clock=None, process_exe="",
                 process_capture_factory=None, process_lister=None):
        self.callback = callback
        self.selection = selection or FOLLOW_DEFAULT
        # v1.4.0 单应用采集：process_exe 非空时只抓该应用声音，
        # 失败自动降级全系统回环并明示（不静默抓错）
        self.process_exe = process_exe or ""
        self.process_capture_factory = process_capture_factory
        self.process_lister = process_lister
        self._process_capture = None
        self.status = status or (lambda s: None)
        self.on_switch = on_switch or (lambda name: None)
        self.diag = diag or (lambda s: None)
        self.poll_interval = poll_interval
        self.probe_after_s = probe_after_s
        self.probe_each_s = probe_each_s
        self.signal_threshold = signal_threshold
        self.probe_enabled = probe_enabled or (lambda: True)
        self.soundcard_factory = soundcard_factory
        self.clock = clock or time.time
        if pa_factory is None:
            def pa_factory():
                import pyaudiowpatch as pyaudio
                return pyaudio.PyAudio()
        self.pa_factory = pa_factory
        self.pa = None
        self.stream = None
        self.current_name = None
        self.backend = None          # pyaudiowpatch / soundcard
        self.level = 0.0             # 最近音频 RMS 电平
        self.max_level = 0.0         # 当前设备打开以来的最大电平
        self.frames = 0              # 回调帧计数（0=回调从未触发）
        self.last_audio_at = 0.0
        self.opened_at = 0.0
        self.attempts = []           # 每次打开尝试记录（诊断）
        self.device_levels = {}      # 设备名 -> 测到的最大电平
        self._candidates = []        # 本轮候选设备（选中/默认优先）
        self._probe_tried = []       # 无声试抓已试设备名
        self._probe_done = False
        self._signal_found = False
        self._sc_thread = None
        self._sc_stop = threading.Event()
        self._stop = threading.Event()
        self._watcher = None
        self._lock = threading.Lock()

    # ---- 诊断 ----
    def _log(self, msg):
        self.attempts.append(msg)
        try:
            self.diag(msg)
        except Exception:
            pass

    def diagnostics_text(self):
        lv = "、".join(f"{n}={v:.3f}" for n, v in self.device_levels.items())
        return (f"后端={self.backend} 设备={self.current_name} "
                f"电平={self.level:.3f} 最大={self.max_level:.3f} "
                f"帧={self.frames} 各设备最大电平[{lv}]")

    def start(self):
        if self.process_exe and self._open_process_capture():
            self._watcher = threading.Thread(target=self._watch, daemon=True)
            self._watcher.start()
            return self.current_name
        self._open_initial()
        self._watcher = threading.Thread(target=self._watch, daemon=True)
        self._watcher.start()
        return self.current_name

    def _open_process_capture(self):
        """尝试单应用进程回环；成功 True，失败明示并返回 False 降级。"""
        try:
            from process_capture import (ProcessLoopbackCapture,
                                         list_window_processes,
                                         pick_process)
            lister = self.process_lister or list_window_processes
            target = pick_process(lister(), self.process_exe)
            if target is None:
                self.status(f"⚠ 没找到正在运行的应用「{self.process_exe}」，"
                            "已改抓全系统声音；打开该应用后重启字幕即可只抓它")
                self._log(f"单应用采集目标未运行 exe={self.process_exe}")
                return False

            def _cb(mono):
                self.frames += 1
                if len(mono):
                    rms = float(np.sqrt(np.mean(mono ** 2)))
                    self.level = max(rms, self.level * 0.7)
                    self.max_level = max(self.max_level, rms)
                    self.last_audio_at = self.clock()
                self.callback(mono)

            factory = self.process_capture_factory or ProcessLoopbackCapture
            cap = factory(target["pid"], _cb, status=self.status,
                          diag=self.diag)
            cap.start()
            self._process_capture = cap
            self.backend = "process"
            self.current_name = (f"{target['exe']}"
                                 + (f"（{target['title']}）"
                                    if target.get("title") else ""))
            self.opened_at = self.clock()
            self._log(f"单应用采集启动 exe={target['exe']} "
                      f"pid={target['pid']}")
            self.status(f"只抓应用「{self.current_name}」的声音，"
                        "其他应用和系统提示音不进字幕")
            return True
        except Exception as e:
            self.status(f"⚠ 单应用采集不可用（{e}），已改抓全系统声音")
            self._log(f"单应用采集失败降级 exe={self.process_exe}：{e!r}")
            self._process_capture = None
            return False

    def _ordered_candidates(self, devices):
        target, warn = resolve_device(self.selection, devices)
        if target is None:
            return [], warn
        rest = [d for d in devices if d["name"] != target["name"]]
        # 默认设备排第二优先，其余按枚举顺序
        rest.sort(key=lambda d: 0 if d["is_default"] else 1)
        return [target] + rest, warn

    def _open_initial(self):
        pa = self.pa_factory()
        try:
            devices = list_render_devices(pa)
        except Exception as e:
            self._log(f"枚举声音设备失败：{e!r}")
            devices = []
        candidates, warn = self._ordered_candidates(devices)
        self._candidates = candidates
        errors = []
        for device in candidates:
            try:
                self._open_stream(pa, device)
                self.pa = pa
                self.backend = "pyaudiowpatch"
                if warn:
                    self.status("⚠ " + warn)
                if device is not candidates[0]:
                    self.status(f"⚠ 「{candidates[0]['name']}」抓取失败，"
                                f"已自动改抓「{device['name']}」")
                return
            except Exception as e:
                errors.append(f"{device['name']}: {e}")
        try:
            pa.terminate()
        except Exception:
            pass
        # pyaudiowpatch 全失败 -> soundcard COM 回环兜底
        try:
            self._open_soundcard(candidates)
            self.backend = "soundcard"
            self.status("⚠ WASAPI 回环打开失败，已用备用方式抓声音"
                        f"（{self.current_name}）")
            return
        except Exception as e:
            errors.append(f"soundcard备用: {e}")
            self._log(f"soundcard 备用抓取失败：{e!r}")
        raise RuntimeError("声音抓取失败，全部设备都打不开："
                           + "；".join(errors or ["未找到输出设备"]))

    def _stream_variants(self, device):
        """打开参数变体：设备原生 -> 双声道 -> 48k/44.1k -> int16。"""
        rate, ch = device["rate"], device["channels"]
        raw = [(rate, ch, "f32"), (rate, 2, "f32"), (48000, 2, "f32"),
               (44100, 2, "f32"), (rate, ch, "i16"), (48000, 2, "i16")]
        out = []
        for v in raw:
            if v not in out and v[0] > 0 and v[1] > 0:
                out.append(v)
        return out

    def _make_callback(self, channels, rate, fmt):
        def _cb(in_data, frame_count, time_info, status):
            if fmt == "i16":
                audio = (np.frombuffer(in_data, dtype=np.int16)
                         .astype(np.float32) / 32768.0)
            else:
                audio = np.frombuffer(in_data, dtype=np.float32)
            mono = resample_mono(audio, channels, rate)
            self.frames += 1
            if len(mono):
                rms = float(np.sqrt(np.mean(mono ** 2)))
                self.level = max(rms, self.level * 0.7)
                self.max_level = max(self.max_level, rms)
                if self.current_name:
                    prev = self.device_levels.get(self.current_name, 0.0)
                    self.device_levels[self.current_name] = max(prev, rms)
                self.last_audio_at = self.clock()
            self.callback(mono)
            return (None, 0)  # paContinue
        return _cb

    def _open_stream(self, pa, device):
        try:
            import pyaudiowpatch as pyaudio
            fmt_const = {"f32": pyaudio.paFloat32, "i16": pyaudio.paInt16}
        except ImportError:
            fmt_const = {"f32": 0x00000001, "i16": 0x00000008}
        last_err = None
        for rate, channels, fmt in self._stream_variants(device):
            try:
                stream = pa.open(
                    format=fmt_const[fmt], channels=channels, rate=rate,
                    frames_per_buffer=1024, input=True,
                    input_device_index=device["loopback_index"],
                    stream_callback=self._make_callback(channels, rate, fmt))
                stream.start_stream()
            except Exception as e:
                last_err = e
                self._log(f"打开回环失败 设备={device['name']} "
                          f"index={device['loopback_index']} rate={rate} "
                          f"channels={channels} format={fmt} 错误={e!r}")
                continue
            self.stream = stream
            self.current_name = device["name"]
            self.opened_at = self.clock()
            self.max_level = 0.0
            self.frames = 0
            self._log(f"打开回环成功 设备={device['name']} "
                      f"index={device['loopback_index']} rate={rate} "
                      f"channels={channels} format={fmt}")
            if device["bluetooth"] and rate < 44100:
                self.status(f"正在抓蓝牙耳机声音（{rate}Hz 通话模式，已自动重采样；"
                            "音质会差一些，属蓝牙限制）")
            return
        raise RuntimeError(f"打开「{device['name']}」回环失败：{last_err}")

    def _open_soundcard(self, candidates):
        """备用后端：soundcard 库 WASAPI loopback（COM）。阻塞读线程。"""
        if self.soundcard_factory is not None:
            sc = self.soundcard_factory()
        else:
            import soundcard as sc
        speakers = list(sc.all_speakers())
        if not speakers:
            raise RuntimeError("soundcard 未找到扬声器")
        want = [c["name"] for c in candidates]
        speaker = None
        for name in want:
            speaker = next((s for s in speakers if str(s.name) == name), None)
            if speaker:
                break
        if speaker is None:
            speaker = sc.default_speaker()
        mic = sc.get_microphone(id=str(speaker.name), include_loopback=True)
        self.current_name = str(speaker.name)
        self.opened_at = self.clock()
        self.max_level = 0.0
        self.frames = 0
        self._sc_stop.clear()
        started = threading.Event()
        error = {}

        def run():
            try:
                with mic.recorder(samplerate=48000, channels=2) as rec:
                    started.set()
                    while not self._sc_stop.is_set() and not self._stop.is_set():
                        data = rec.record(numframes=1024)
                        mono = resample_mono(
                            np.asarray(data, dtype=np.float32).reshape(-1),
                            2, 48000)
                        self.frames += 1
                        if len(mono):
                            rms = float(np.sqrt(np.mean(mono ** 2)))
                            self.level = max(rms, self.level * 0.7)
                            self.max_level = max(self.max_level, rms)
                            prev = self.device_levels.get(self.current_name, 0.0)
                            self.device_levels[self.current_name] = max(prev, rms)
                            self.last_audio_at = self.clock()
                        self.callback(mono)
            except Exception as e:
                error["e"] = e
                started.set()
                self._log(f"soundcard 抓取线程出错：{e!r}")
                self.status(f"⚠ 备用声音抓取出错：{e}")

        self._sc_thread = threading.Thread(target=run, daemon=True)
        self._sc_thread.start()
        if not started.wait(timeout=5) or "e" in error:
            self._sc_stop.set()
            raise RuntimeError(f"soundcard 打开失败：{error.get('e', '超时')}")
        self._log(f"soundcard 回环打开成功 设备={self.current_name}")

    def _close_stream(self):
        self._sc_stop.set()
        if self._process_capture is not None:
            try:
                self._process_capture.stop()
            except Exception:
                pass
            self._process_capture = None
        if self.stream:
            try:
                self.stream.stop_stream(); self.stream.close()
            except Exception:
                pass
            self.stream = None
        if self.pa:
            try:
                self.pa.terminate()
            except Exception:
                pass
            self.pa = None

    def _watch(self):
        while not self._stop.wait(self.poll_interval):
            try:
                self.poll_once()
            except Exception as e:
                self._log(f"设备轮询出错（下一秒重试）：{e!r}")

    def _switch_to(self, pa, target):
        """关旧流在 target 上重开。成功 True。"""
        with self._lock:
            if self._stop.is_set():
                pa.terminate()
                return False
            old = self.current_name
            self._close_stream()
            try:
                self._open_stream(pa, target)
                self.pa = pa
                self.backend = "pyaudiowpatch"
            except Exception as e:
                pa.terminate()
                self.status(f"⚠ 切换到「{target['name']}」失败：{e}")
                self._log(f"切换设备失败 {old} -> {target['name']}：{e!r}")
                # 切换失败不留无抓取状态：下一轮轮询会因 current_name
                # 与目标不同而重试；先标记无设备让界面明示
                self.current_name = None
                return False
        self.on_switch(target["name"])
        return True

    def poll_once(self):
        """检查一次：设备跟随切换 + 无声自动试抓。返回是否切换。"""
        if self.backend in ("soundcard", "process"):
            return False  # 备用/单应用后端不做热切换（重启会话重新选）
        pa = self.pa_factory()
        try:
            devices = list_render_devices(pa)
        except Exception as e:
            pa.terminate()
            self._log(f"轮询枚举设备失败：{e!r}")
            return False
        candidates, warn = self._ordered_candidates(devices)
        if candidates:
            self._candidates = candidates
        # 1) 跟随默认/手动设备被拔：目标与当前不同则切换
        target, _ = resolve_device(self.selection, devices)
        probing = bool(self._probe_tried) and not self._probe_done \
            and not self._signal_found
        if target is not None and target["name"] != self.current_name \
                and not probing:
            old = self.current_name
            if self._switch_to(pa, target):
                self._probe_tried, self._probe_done = [], False
                self._signal_found = False
                self.status(f"声音输出已切换到「{target['name']}」，字幕自动跟随"
                            + (f"（原：{old}）" if old else ""))
                if warn:
                    self.status("⚠ " + warn)
                return True
            return False
        pa.terminate()
        # 2) 无声看门狗：打开后一直没信号 -> 逐个试抓其他设备
        return self._probe_watchdog()

    def _probe_watchdog(self):
        if self._signal_found or self._probe_done:
            return False
        if self.max_level >= self.signal_threshold:
            self._signal_found = True
            if self._probe_tried:
                self.status(f"已在「{self.current_name}」抓到声音"
                            f"（电平 {self.max_level:.3f}），锁定该设备")
                self._log(f"无声试抓锁定 {self.current_name} "
                          f"max_level={self.max_level:.3f}")
            return False
        if not self.probe_enabled():
            return False
        wait = self.probe_each_s if self._probe_tried else self.probe_after_s
        if self.clock() - self.opened_at < wait:
            return False
        if self.current_name and self.current_name not in self._probe_tried:
            self._probe_tried.append(self.current_name)
        untried = [d for d in self._candidates
                   if d["name"] not in self._probe_tried]
        if not untried:
            # 全部试过都无声：回首选设备，汇总各设备电平明示
            self._probe_done = True
            summary = "、".join(
                f"{n}={self.device_levels.get(n, 0.0):.3f}"
                for n in self._probe_tried)
            self.status("⚠ 全部输出设备都无声（" + summary + "）。"
                        "确认视频正在播放、音量打开、声音从所选设备出；"
                        "诊断已写 diagnostics.log")
            self._log("无声试抓全部完成：" + summary)
            first = self._candidates[0] if self._candidates else None
            if first and first["name"] != self.current_name:
                pa = self.pa_factory()
                devices = list_render_devices(pa)
                fresh = next((d for d in devices
                              if d["name"] == first["name"]), first)
                return self._switch_to(pa, fresh)
            return False
        nxt = untried[0]
        self.status(f"「{self.current_name}」一直无声（电平 "
                    f"{self.max_level:.3f}），自动试抓「{nxt['name']}」…")
        self._log(f"无声试抓 {self.current_name} -> {nxt['name']}")
        pa = self.pa_factory()
        devices = list_render_devices(pa)
        fresh = next((d for d in devices if d["name"] == nxt["name"]), nxt)
        return self._switch_to(pa, fresh)

    def stop(self):
        self._stop.set()
        with self._lock:
            self._close_stream()
        self.current_name = None


def open_loopback_stream(callback, selection=FOLLOW_DEFAULT, status=None):
    """兼容旧接口：返回已启动的 CaptureManager（有 stop()）。"""
    mgr = CaptureManager(callback, selection=selection, status=status)
    mgr.start()
    return mgr


PAUSED_TEXT = "⏸ 已暂停，字幕同步暂停"


def normalize_text(text):
    """去重比较用：去空白/标点/大小写差异。"""
    return re.sub(r"[\s，。！？.!?；;：:、…·\"\'“”‘’()（）\[\]]", "",
                  (text or "").lower())


def text_similarity(a, b):
    na, nb = normalize_text(a), normalize_text(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return difflib.SequenceMatcher(None, na, nb).ratio()


def is_duplicate_cue(src, zh, recent, start_s, window_s=60.0,
                     threshold=0.82):
    """新定稿句是否与近期已显示句重复（v1.3.6 改为只按原文判重）。

    recent=[(start_s, src, zh)]。实测教训：译文带上下文回声时，
    新句译文含旧句 -> 按译文判重会把新句误杀（SenseVoice 14 句
    deduped 未显示），旧句反而反复出现。故只看原文：原文相同/
    包含/高度相似才判重；原文是新句就必须显示，译文再像也不杀。
    超过时间窗的相同台词视为真重复说话，放行。短句（归一化后
    <=4字）不判重，避免误杀"好""走吧"。zh 参数保留兼容调用方。
    """
    nsrc = normalize_text(src)
    if len(nsrc) <= 4:
        return False
    for r_start, r_src, r_zh in reversed(recent or []):
        if start_s - r_start > window_s:
            continue
        nr_src = normalize_text(r_src)
        if len(nr_src) <= 4:
            continue
        if nsrc in nr_src or nr_src in nsrc:
            return True
        if text_similarity(src, r_src) >= threshold:
            return True
    return False


class PauseGate:
    """暂停联动门（v1.1）：视频暂停 -> 字幕生成同步暂停。

    auto_paused：自动扫描检测到的暂停（SMTC paused / 位置不前进），
    仅当 link_enabled（设置开关，默认开）时冻结生成；
    manual_paused：软件内手动暂停按钮，任何时候都冻结生成+时间轴。
    有效暂停 = manual_paused or (link_enabled and auto_paused)。
    """

    def __init__(self, link_enabled=True):
        self.link_enabled = bool(link_enabled)
        self.auto_paused = False
        self.manual_paused = False

    @property
    def paused(self):
        return self.manual_paused or (self.link_enabled and self.auto_paused)

    def set_auto(self, paused):
        self.auto_paused = bool(paused)
        return self.paused

    def set_manual(self, paused):
        self.manual_paused = bool(paused)
        return self.paused

    def set_link(self, enabled):
        self.link_enabled = bool(enabled)
        return self.paused


# ---- 短句模式（v1.1）：短句频繁出，不憋长句一大段 ----
SHORT_MAX_CHARS = 20      # 每条字幕中文约15-20字
_CLAUSE_MID = "，、：,:"
import re as _re


def split_short_text(text, max_chars=SHORT_MAX_CHARS):
    """把长文本按分句标点拆成短句列表，每条不超过约 max_chars 字。"""
    t = (text or "").strip()
    if not t:
        return []
    if len(t) <= max_chars:
        return [t]
    parts = [p for p in _re.split(r"(?<=[。！？!?；;…])", t) if p.strip()]
    chunks = []
    for part in parts:
        part = part.strip()
        while len(part) > max_chars:
            window = part[:max_chars + 6]
            cut = -1
            for i, ch in enumerate(window):
                if ch in _CLAUSE_MID and i >= max_chars // 2:
                    cut = i + 1
            if cut <= 0:
                cut = max_chars
            chunks.append(part[:cut].strip())
            part = part[cut:].strip()
        if part:
            if chunks and len(part) <= 4 and len(chunks[-1]) + len(part) <= max_chars + 4:
                chunks[-1] += part
            else:
                chunks.append(part)
    return [c for c in chunks if c]


def split_cue(zh, src, start_s, end_s, max_chars=SHORT_MAX_CHARS):
    """一条长字幕拆成多条短字幕，时间戳按中文长度比例细分。
    返回 [(start, end, src_chunk, zh_chunk)]。"""
    zh_chunks = split_short_text(zh, max_chars)
    zh_chunks = [c for i, c in enumerate(zh_chunks)
                 if i == 0 or normalize_text(c) != normalize_text(zh_chunks[i - 1])]
    if len(zh_chunks) <= 1:
        return [(start_s, end_s, src or "", zh or "")]
    src_chunks = split_short_text(src, max_chars * 2) if src else []
    total = sum(len(c) for c in zh_chunks) or 1
    dur = max(0.5, end_s - start_s)
    out, cursor = [], start_s
    for i, zc in enumerate(zh_chunks):
        share = len(zc) / total
        c_end = end_s if i == len(zh_chunks) - 1 else cursor + dur * share
        sc = src_chunks[i] if i < len(src_chunks) else ""
        if i == len(zh_chunks) - 1 and len(src_chunks) > len(zh_chunks):
            sc = " ".join(src_chunks[i:])
        out.append((cursor, max(c_end, cursor + 0.3), sc, zc))
        cursor = c_end
    return out


def display_seconds(zh_chunk):
    """每条短字幕最少停留秒数：字越多停越久，保证读得完。"""
    return max(1.2, min(4.0, len(zh_chunk or "") * 0.22))



class Segmenter:
    """自适应能量 VAD + 流式临时片段（v0.8 降延迟）。

    - end_silence_s：停顿多久判定说完（默认0.35秒，旧版0.65）。
    - on_partial(audio, seg_id)：说话中每 partial_interval_s 秒发一份
      当前整句快照，先出临时字幕；on_segment(audio, seg_id) 定稿替换。
    seg_id 同一句相同，定稿后递增，下游据此丢弃过期临时结果。
    """

    def __init__(self, on_segment, on_partial=None,
                 end_silence_s=END_SILENCE_S, partial_interval_s=1.2,
                 min_partial_s=1.0, max_segment_s=MAX_SEGMENT_S):
        self.on_segment = on_segment
        self.on_partial = on_partial
        self.end_silence_s = end_silence_s
        self.partial_interval_s = partial_interval_s
        self.min_partial_s = min_partial_s
        self.max_segment_s = max_segment_s  # v1.1 短句模式约4秒强制切
        self.seg_id = 0
        self.buf = []
        self.speech_s = 0.0
        self.silence_s = 0.0
        self.in_speech = False
        self.noise_floor = 0.002
        self.preroll = []          # 句首前 0.3 秒，避免切掉第一个字
        self.preroll_s = 0.0
        self._since_partial = 0.0
        self.paused = False  # v1.1 暂停联动：冻结切句，保留半句缓冲

    def feed(self, chunk):
        if self.paused:
            # 视频暂停期间：丢弃音频（静音/环境声不产生字幕），
            # 但保留已说一半的句子缓冲，恢复后接着同一句切分
            return
        if not len(chunk):
            return
        rms = float(np.sqrt(np.mean(chunk ** 2)))
        dur = len(chunk) / SAMPLE_RATE
        threshold = max(0.006, self.noise_floor * 3)
        if rms > threshold:
            if not self.in_speech:
                self.buf = list(self.preroll)
                self.in_speech = True
                self._since_partial = 0.0
            self.silence_s = 0.0
            self.speech_s += dur
            self._since_partial += dur
            self.buf.append(chunk)
            if (self.on_partial and self.speech_s >= self.min_partial_s
                    and self._since_partial >= self.partial_interval_s):
                self._since_partial = 0.0
                self._emit(self.on_partial, np.concatenate(self.buf))
        elif self.in_speech:
            self.silence_s += dur
            self.buf.append(chunk)
            if self.silence_s >= self.end_silence_s:
                self._flush()
                return
        else:
            # 静音期更新噪声底（慢升快降）
            self.noise_floor = min(0.02, self.noise_floor * 0.98 + rms * 0.02)
            self.preroll.append(chunk)
            self.preroll_s += dur
            while self.preroll_s > 0.3 and len(self.preroll) > 1:
                self.preroll_s -= len(self.preroll.pop(0)) / SAMPLE_RATE
        if self.speech_s >= self.max_segment_s:
            self._flush()

    def _emit(self, cb, audio):
        try:
            cb(audio, self.seg_id)
        except TypeError:
            cb(audio)  # 兼容旧版单参数回调

    def reset(self):
        """设备切换时丢弃半句，避免新旧设备音频拼在一起。"""
        self.buf, self.speech_s, self.silence_s, self.in_speech = [], 0.0, 0.0, False
        self.preroll, self.preroll_s = [], 0.0
        self.seg_id += 1

    def _flush(self):
        if self.speech_s >= MIN_SPEECH_S and self.buf:
            self._emit(self.on_segment, np.concatenate(self.buf))
        self.seg_id += 1
        self.buf, self.speech_s, self.silence_s, self.in_speech = [], 0.0, 0.0, False
        # v1.2.3：清句首预滚，否则下一句拼上旧音频识别出旧句片段
        self.preroll, self.preroll_s = [], 0.0


class RealtimeSession:
    """流水线（v0.8）：识别线程与翻译线程并行，下一句识别时上一句在翻译。

    临时字幕（partial）优先级最低：队列里有定稿句或更新的临时快照时，
    过期临时结果直接丢弃，不抢正式字幕的算力。状态栏显示每句
    识别/翻译毫秒耗时，方便对比模型速度。
    """

    def __init__(self, asr, translator, overlay, language=None, status=None,
                 audio_device=FOLLOW_DEFAULT, streaming=True,
                 end_silence_s=END_SILENCE_S, fast_context=True,
                 saver=None, pause_link=True, short_mode=True,
                 chunk_max_s=4.0, diag=None, latency_recorder=None,
                 asr_model_label="?", translation_cfg=None,
                 audio_process="", semantic_commit=True,
                 ja_furigana=False):
        self.asr = asr
        self.translator = translator
        self.overlay = overlay
        self.language = None if language in (None, "auto") else language
        self.status = status or (lambda s: None)
        self.audio_device = audio_device or FOLLOW_DEFAULT  # v1.2.2 修复：此前漏存，start 必抛 AttributeError 被 Tk 吞掉
        self.streaming = streaming
        self.end_silence_s = end_silence_s
        self.fast_context = fast_context
        self.saver = saver
        self.asr_jobs = queue.PriorityQueue()   # (优先级, 序号, job)
        self.tr_jobs = queue.Queue()
        self._seq = 0
        self._seq_lock = threading.Lock()
        self._latest_seg = -1        # 已定稿的最大 seg_id，旧临时结果丢弃
        self.stream = None
        self.capture = None
        self.segmenter = None
        self.latencies = []          # [(asr_ms, tr_ms)]
        self.t0 = None               # 会话开始时刻（保存时间轴零点）
        self._threads = []
        self.autosync = None         # v1.0 自动扫描播放进度
        self.gate = PauseGate(link_enabled=pause_link)  # v1.1 暂停联动
        self.short_mode = short_mode      # v1.1 短句模式（默认开）
        self.chunk_max_s = chunk_max_s    # 每句最长语音秒数
        self._stopping = False
        self._gen = 0  # v1.3.4 会话代次：停止即作废在途任务
        self.sync_log = []           # [(事件, 位置, 来源)] 界面显示
        self.pause_reason = ""       # v1.2.1 暂停原因明示，不再静默等待语音
        self._recent_finals = []     # v1.2.3 [(start_s, 原文, 译文)] 去重
        self._shown_final_segs = set()
        self._last_interim = None
        self.diag = diag
        # v1.3.3 延迟记录：每句定稿记录状态栏同款分解，按配置分组导出
        self.latency_recorder = latency_recorder
        self.asr_model_label = asr_model_label
        self.translation_cfg = translation_cfg or {}
        # v1.3.2 防积压：队列深度/丢弃计数/自适应临时间隔/已显示最大seg
        self.dropped_interim = 0
        self.dropped_stale_final = 0
        self._max_shown_seg = -1
        self._last_interim_tr_at = 0.0
        self._asr_ms_ema = 0.0
        self.max_final_lag_s = 8.0   # 定稿排队超8秒视为过期，不再显示
        self._displayed_keys = []    # v1.3.5 已显示译文归一化键（重复检测）
        self.last_display_at = None  # v1.3.5 悬浮窗心跳：最后显示时刻
        self.max_asr_queue = 3       # 识别队列上限（定稿），超限丢最旧临时
        self.max_tr_queue = 2        # 翻译队列上限，临时绝不堵定稿
        # v1.4.0 语义定稿 + 防闪烁修订 + 单应用采集 + 振假名
        self.audio_process = audio_process or ""
        self.semantic_commit = bool(semantic_commit)
        self.ja_furigana = bool(ja_furigana)
        from cue_commit import CueStore, SemanticCommitter
        self._committer = SemanticCommitter()
        self._cue_store = CueStore()
        self._cue_revisions = {}     # cue_id -> 下一修订号
        self._max_shown_order = (-1, -1)  # 已显示最大段序 (seg, sub)
        self._commit_sub = {}        # seg_id -> 已语义定稿句数
        self.committed_early = 0     # 语义提前定稿计数（诊断）

    # ---- 入队 ----
    def _next_seq(self):
        with self._seq_lock:
            self._seq += 1
            return self._seq

    def _queue_depths(self):
        return self.asr_jobs.qsize(), self.tr_jobs.qsize()

    def _enqueue(self, audio, seg_id, partial):
        if self._stopping:
            return False  # v1.3.4 停止后不再入队
        # v1.3.2 临时任务准入：识别或翻译队列忙时直接丢临时，
        # 绝不让临时快照排队堵住定稿（旧版无界队列是10-15秒延迟主因）
        if partial:
            a_depth, t_depth = self._queue_depths()
            if a_depth > 0 or t_depth > 0:
                self.dropped_interim += 1
                return False
        dur = len(audio) / SAMPLE_RATE
        end = time.time()
        job = {"audio": audio, "seg_id": seg_id, "partial": partial,
               "dur": dur, "end_wall": end, "enqueue_wall": end,
               "gen": self._gen,
               "start_s": max(0.0, end - dur - (self.t0 or end)),
               "end_s": max(0.0, end - (self.t0 or end))}
        # 定稿优先(0)，临时靠后(1)
        self.asr_jobs.put((1 if partial else 0, self._next_seq(), job))
        return True

    def _on_segment(self, audio, seg_id):
        self._latest_seg = max(self._latest_seg, seg_id)
        self._enqueue(audio, seg_id, partial=False)

    def _on_partial(self, audio, seg_id):
        if seg_id <= self._latest_seg:
            return
        self._enqueue(audio, seg_id, partial=True)

    def start(self):
        self.translator.reset_context()
        self.t0 = time.time()
        if self.saver:
            path = self.saver.start()
            if path:
                self.status(f"字幕自动保存中：{path}")
        for target in (self._asr_worker, self._tr_worker):
            t = threading.Thread(target=target, daemon=True)
            t.start()
            self._threads.append(t)
        self.segmenter = Segmenter(
            on_segment=self._on_segment,
            on_partial=self._on_partial if self.streaming else None,
            end_silence_s=self.end_silence_s,
            partial_interval_s=1.2,  # v1.3.2 临时快照降频，忙时自适应拉长
            max_segment_s=self.chunk_max_s if self.short_mode else MAX_SEGMENT_S)
        self.capture = CaptureManager(
            self.segmenter.feed, selection=self.audio_device,
            status=self.status, diag=self.diag,
            probe_enabled=lambda: not self.gate.paused,
            on_switch=lambda name: self.segmenter.reset(),
            process_exe=self.audio_process)
        name = self.capture.start()
        self.stream = self.capture
        try:
            from autosync import AutoSyncEngine
            self.autosync = AutoSyncEngine(on_event=self._on_sync_event)
            self.autosync.start()
        except Exception:
            self.autosync = None
        follow = "（跟随系统默认，插拔耳机自动切换）" if not self.audio_device else ""
        stream_note = "边说边出临时字幕，" if self.streaming else ""
        self.status(f"实时字幕运行中，正在抓「{name}」的声音{follow}，"
                    f"{stream_note}播放视频即可")

    def stop(self):
        # v1.3.4 停止立即清队列：代次+1作废在途任务（识别/翻译中途
        # 完成的旧句也不显示/记录/保存），队列里排队的全部丢弃，
        # 不再污染下一配置测试（此前 qwen3 积压延续到下一组）。
        self._stopping = True
        self._gen += 1
        if self.autosync:
            self.autosync.stop()
        if self.capture:
            self.capture.stop()
            self.capture = None
            self.stream = None
        dropped = 0
        for q in (self.asr_jobs, self.tr_jobs):
            while True:
                try:
                    q.get_nowait()
                    dropped += 1
                except queue.Empty:
                    break
        if dropped:
            self.status(f"已停止，丢弃队列中未处理字幕 {dropped} 句")
        self.asr_jobs.put((0, self._next_seq(), None))

    def audio_level(self):
        """(RMS电平, 抓取设备名, 暂停原因, 诊断文本) 供主界面电平表。
        电平在抓取回调计算，暂停联动冻结切句器不冻结电平表。"""
        if self.capture:
            return (getattr(self.capture, "level", 0.0),
                    getattr(self.capture, "current_name", None),
                    self.pause_reason if self.paused else "",
                    self.capture.diagnostics_text())
        return (0.0, None, self.pause_reason if self.paused else "", "")

    # ---- 电影时间校准（v0.9）----
    def elapsed(self):
        return max(0.0, time.time() - self.t0) if self.t0 else 0.0

    @property
    def clock(self):
        return self.saver.clock if self.saver else None

    def _on_sync_event(self, kind, position, source, wall):
        # 自动扫描到播放位置：首次/seek/漂移修正都重新锚定分段，
        # 锚点时刻用扫描墙钟换算的会话流逝时间，句子按说话时刻映射
        self.sync_log.append((kind, position, source))
        elapsed = max(0.0, wall - (self.t0 or wall))
        if kind == "pause":
            self._clear_overlay_queue()
            if self.clock:
                self.clock.pause(elapsed)
            self._set_auto_paused(True)  # v1.1 视频暂停->生成同步暂停
            return
        if kind == "resume":
            if self.clock:
                self.clock.resume(elapsed)
            self._set_auto_paused(False)
            return
        if kind == "seek":
            self._clear_overlay_queue()
            self._last_interim = None
        if not self.clock:
            return
        if kind in ("first", "seek", "correct"):
            self.clock.set_anchor(elapsed, position)
            if kind == "seek":
                from timeline import format_clock
                self.status(f"检测到快进/倒退，已自动对齐到电影 "
                            f"{format_clock(position)}（{source}）")

    def _clear_overlay_queue(self):
        """seek/暂停时清悬浮窗短句队列，旧句不再在后面重现。"""
        fn = getattr(self.overlay, "clear_queue", None)
        if fn:
            try:
                fn()
            except Exception:
                pass

    def sync_info(self):
        if self.autosync:
            return (self.autosync.last_source,
                    self.autosync.last_position,
                    self.autosync.manual_override,
                    getattr(self.autosync, "detected_player", None),
                    getattr(self.autosync, "player_hint", ""))
        return ("未同步", None, False, None, "")

    def set_anchor(self, movie_s):
        # 手动校准覆盖自动同步，直到用户重新开启自动
        if self.autosync:
            self.autosync.manual_override = True
        if self.clock:
            return self.clock.set_anchor(self.elapsed(), movie_s)
        return 0

    def set_auto_sync(self, on):
        if self.autosync:
            self.autosync.manual_override = not on
            self.autosync.enabled = True

    # ---- 暂停联动（v1.1）：视频暂停 -> 字幕生成同步暂停 ----
    @property
    def paused(self):
        return self.gate.paused

    def _apply_gate(self, was_paused):
        """门状态变化时同步切句器/悬浮窗/状态栏。"""
        now = self.gate.paused
        if self.segmenter is not None:
            self.segmenter.paused = now
        if now != was_paused:
            if now:
                self.pause_reason = (PAUSED_TEXT + "（手动暂停，点恢复继续）"
                    if self.gate.manual_paused else
                    PAUSED_TEXT + "（检测到视频暂停，恢复播放后自动继续；误判可在主界面关「暂停时同步暂停」）")
            else:
                self.pause_reason = ""
            setter = getattr(self.overlay, "set_paused", None)
            if setter:
                try: setter(now, self.pause_reason)
                except TypeError: setter(now)
            self.status(self.pause_reason if now else "已恢复播放，字幕生成继续")

    def _set_auto_paused(self, paused):
        was = self.gate.paused
        self.gate.set_auto(paused)
        self._apply_gate(was)

    def set_manual_paused(self, paused):
        """手动暂停按钮：冻结生成+电影时间轴（无自动同步时同样有效）。"""
        was = self.gate.paused
        if paused:
            self._clear_overlay_queue()
        self.gate.set_manual(paused)
        if self.clock:
            if paused:
                self.clock.pause(self.elapsed())
            elif not self.gate.auto_paused:
                self.clock.resume(self.elapsed())
        self._apply_gate(was)
        return self.gate.paused

    def set_pause_link(self, enabled):
        was = self.gate.paused
        self.gate.set_link(enabled)
        self._apply_gate(was)
        return self.gate.paused

    def pause_clock(self):
        self.set_manual_paused(True)

    def resume_clock(self):
        self.set_manual_paused(False)

    def _wait_if_paused(self):
        """流水线冻结：暂停期间不识别/翻译/出字幕，任务保留不丢弃；
        停止会话时放行，定稿句仍结算保存。"""
        while self.gate.paused and not self._stopping:
            time.sleep(0.05)

    def current_movie_time(self):
        return self.clock.current_movie_time(self.elapsed()) if self.clock else self.elapsed()

    def finish_save(self, ask_callback=None):
        """停止后处理字幕保存（ask 模式由界面询问）。返回 (路径, 提示)。"""
        # 等流水线把定稿句处理完再结算（最多等10秒）
        for t in self._threads:
            t.join(timeout=10)
        if not self.saver:
            return None, ""
        return self.saver.finish(ask_callback=ask_callback)

    def _log_cue(self, job, tr_ms=None, note=""):
        if not self.diag:
            return
        try:
            lag_ms = int((time.time() - job.get("end_wall", time.time())) * 1000)
            a_depth, t_depth = self._queue_depths()
            self.diag(
                f"cue seg={job.get('seg_id')} partial={job.get('partial')} "
                f"chunk={job.get('dur', 0):.1f}s "
                f"asr_wait={job.get('asr_queue_wait_ms', 0)}ms "
                f"asr={job.get('asr_ms', 0)}ms "
                f"tr_wait={job.get('tr_queue_wait_ms', 0)}ms "
                f"tr={tr_ms if tr_ms is not None else '-'}ms "
                f"lag={lag_ms}ms queue=asr{a_depth}/tr{t_depth} "
                f"dropped_interim={self.dropped_interim} "
                f"dropped_stale={self.dropped_stale_final} {note}")
        except Exception:
            pass

    def _record_cue(self, job, zh="", tr_ms=0, displayed=False,
                    reason="", translation_empty=None):
        """v1.3.5 显示验证记录：每句定稿都记结果（显示/未显示+原因/
        重复次数/空翻译），不再只记显示成功的句。记录失败不影响字幕。"""
        if self.latency_recorder is None or job.get("partial"):
            return
        try:
            from latency_report import translation_label
            lag_ms = int((time.time() - job.get("end_wall",
                                                 time.time())) * 1000)
            a_depth, t_depth = self._queue_depths()
            repeat = 0
            if displayed:
                key = normalize_text(job.get("text", "")) or \
                    normalize_text(zh)
                repeat = self._displayed_keys.count(key) if key else 0
                if key:
                    self._displayed_keys.append(key)
                    self._displayed_keys = self._displayed_keys[-200:]
                self.last_display_at = time.time()
            self.latency_recorder.record(
                asr_model=self.asr_model_label,
                translation=translation_label(self.translation_cfg,
                                              self.translator),
                language=job.get("lang") or self.language,
                chunk_s=job.get("dur", 0),
                queue_ms=(job.get("asr_queue_wait_ms", 0)
                          + job.get("tr_queue_wait_ms", 0)),
                asr_queue_wait_ms=job.get("asr_queue_wait_ms", 0),
                tr_queue_wait_ms=job.get("tr_queue_wait_ms", 0),
                asr_ms=job.get("asr_ms", 0),
                translation_ms=tr_ms,
                total_lag_s=lag_ms / 1000.0,
                queue_asr=a_depth, queue_tr=t_depth,
                dropped_interim=self.dropped_interim,
                dropped_stale_final=self.dropped_stale_final,
                original_text=job.get("text", ""),
                translated_text=zh,
                displayed=displayed,
                not_displayed_reason=reason,
                repeat_count=repeat,
                translation_empty=translation_empty)
        except Exception:
            pass

    # ---- v1.4.0 防闪烁原位修订 ----
    def _next_revision(self, cue_id):
        rev = self._cue_revisions.get(cue_id, 0) + 1
        self._cue_revisions[cue_id] = rev
        return rev

    def _display_src(self, src, lang):
        """原文显示文本：日语+振假名开关时加读音标注（只改显示）。"""
        if self.ja_furigana and (lang == "ja" or
                                 (not lang and self.language == "ja")):
            try:
                from furigana import add_furigana
                return add_furigana(src, enabled=True)
            except Exception:
                return src
        return src

    def _show_overlay(self, zh, src, lang, interim, cue_id, revision):
        try:
            self.overlay.show(zh, self._display_src(src, lang),
                              src_lang=lang, interim=interim,
                              cue_id=cue_id, revision=revision)
        except TypeError:
            self.overlay.show(zh, self._display_src(src, lang),
                              src_lang=lang, interim=interim)

    # ---- 工作线程 ----
    def _asr_worker(self):
        while True:
            _, _, job = self.asr_jobs.get()
            if job is None:
                self.tr_jobs.put(None)
                return
            if job.get("gen", 0) != self._gen:
                continue  # v1.3.4 停止前旧任务作废
            if job["partial"] and job["seg_id"] <= self._latest_seg:
                self.dropped_interim += 1
                continue  # 已有定稿，临时结果过期丢弃
            job["asr_queue_wait_ms"] = int(
                (time.time() - job.get("enqueue_wall", time.time())) * 1000)
            if not job["partial"] and \
                    time.time() - job["end_wall"] > self.max_final_lag_s \
                    and self.asr_jobs.qsize() > 0:
                # 已落后实时8秒且后面还有更新的句：跳过过期定稿追赶实时，
                # 不让旧字幕在十几秒后才冒出来（保存也跳过，日志明示）
                self.dropped_stale_final += 1
                self._log_cue(job, note="过期定稿跳过(追赶实时)")
                self._record_cue(job, displayed=False,
                                 reason="stale-skipped",
                                 translation_empty=False)
                continue
            self._wait_if_paused()  # v1.1 暂停冻结识别（任务保留）
            t0 = time.time()
            try:
                text, lang = self.asr.transcribe(job["audio"],
                                                 language=self.language)
            except Exception as e:
                self.status(f"识别出错：{e}")
                self._record_cue(job, displayed=False,
                                 reason="asr-error",
                                 translation_empty=False)
                continue
            job["asr_ms"] = int((time.time() - t0) * 1000)
            self._asr_ms_ema = job["asr_ms"] if not self._asr_ms_ema else \
                0.6 * self._asr_ms_ema + 0.4 * job["asr_ms"]
            if self.segmenter is not None:
                # 自适应：识别慢则临时快照间隔拉长，识别快则恢复1.2秒
                self.segmenter.partial_interval_s = (
                    2.5 if self._asr_ms_ema > 1500 else
                    1.8 if self._asr_ms_ema > 800 else 1.2)
            from asr_engine import clean_asr_text
            cleaned = clean_asr_text(text)
            if not cleaned:
                # v1.3.6 静音/噪声标记（/sil、纯标点等）：不显示/
                # 不翻译/不当字幕句，只在报告记 filtered-silence
                if not job["partial"]:
                    job["text"] = text
                    self._record_cue(
                        job, displayed=False,
                        reason="filtered-silence" if text.strip()
                        else "empty-recognition",
                        translation_empty=False)
                continue
            text = cleaned
            if job.get("gen", 0) != self._gen:
                continue  # 识别途中已停止，结果作废
            job["lang"] = lang
            # v1.4.0 语义定稿：临时快照里句末连续两次一致且后面已有
            # 下一句的句子，立即作为定稿句送翻译，不等静音切句；
            # 已定稿前缀从后续临时/整句定稿文本里剥掉防重复。
            if self.semantic_commit and job["partial"]:
                for sentence in self._committer.feed(job["seg_id"], text):
                    sub = self._commit_sub.get(job["seg_id"], 0)
                    self._commit_sub[job["seg_id"]] = sub + 1
                    self.committed_early += 1
                    cjob = dict(job)
                    cjob.update(partial=False, committed=True, sub=sub,
                                text=sentence,
                                tr_enqueue_wall=time.time())
                    self.tr_jobs.put(cjob)
                    self._log_cue(cjob, note="语义定稿(不等静音)")
                from cue_commit import strip_committed_prefix
                text = strip_committed_prefix(
                    text, self._committer.committed_prefix_norm())
                if not normalize_text(text):
                    continue  # 整段都已定稿，无剩余临时内容
            elif self.semantic_commit and not job["partial"]:
                # 整句定稿：剥掉已语义定稿前缀，只译剩余部分
                if self._committer.seg_id == job["seg_id"]:
                    from cue_commit import strip_committed_prefix
                    text = strip_committed_prefix(
                        text, self._committer.committed_prefix_norm())
                job["sub"] = self._commit_sub.get(job["seg_id"], 0)
                if not normalize_text(text):
                    continue  # 全部句子已提前定稿
            job.setdefault("sub", 0)
            job["text"] = text
            if job["partial"] and job["seg_id"] <= self._latest_seg:
                self.dropped_interim += 1
                continue
            if job["partial"] and self.tr_jobs.qsize() > 0:
                self.dropped_interim += 1
                continue  # 翻译忙：临时不入队堵定稿
            job["tr_enqueue_wall"] = time.time()
            self.tr_jobs.put(job)

    def _tr_worker(self):
        while True:
            job = self.tr_jobs.get()
            if job is None:
                return
            if job.get("gen", 0) != self._gen:
                continue  # v1.3.4 停止前旧任务作废
            if job["partial"] and job["seg_id"] <= self._latest_seg:
                self.dropped_interim += 1
                continue
            job["tr_queue_wait_ms"] = int(
                (time.time() - job.get("tr_enqueue_wall", time.time())) * 1000)
            # v1.3.2 临时翻译节流：距上次临时翻译<2秒或队列有定稿待译时，
            # 只显示原文临时字幕，不调用翻译模型
            if job["partial"] and (
                    time.time() - self._last_interim_tr_at < 2.0
                    or self.tr_jobs.qsize() > 0):
                if job["seg_id"] >= self._max_shown_seg:
                    cue_id = f"{job['seg_id']}:interim"
                    self._show_overlay(
                        job["text"][-40:], "", job["lang"], True,
                        cue_id, self._next_revision(cue_id))
                self.dropped_interim += 1
                continue
            self._wait_if_paused()  # v1.1 暂停冻结翻译/出字幕（任务保留）
            if job["partial"] and job["seg_id"] <= self._latest_seg:
                self.dropped_interim += 1
                continue
            t0 = time.time()
            try:
                # v1.3.2 上下文最小化：快速模式1句，非快速2句，临时1句；
                # 旧版短句模式强制3句+术语表是翻译慢的来源之一
                ctx = 1 if self.fast_context else 2
                if job["partial"]:
                    ctx = 1
                zh = self.translator.translate(
                    job["text"], job["lang"], context_limit=ctx,
                    record_history=not job["partial"])
            except Exception as e:
                self.status(f"翻译出错：{e}")
                self._record_cue(job, displayed=False,
                                 reason="translation-error",
                                 translation_empty=True)
                continue
            if job.get("gen", 0) != self._gen:
                continue  # 翻译途中已停止，结果不显示/记录/保存
            tr_ms = int((time.time() - t0) * 1000)
            if job["partial"]:
                self._last_interim_tr_at = time.time()
            self._log_cue(job, tr_ms=tr_ms)
            if job["partial"]:
                if job["seg_id"] <= self._latest_seg:
                    continue  # 整段定稿已出，不再用临时字幕覆盖
                interim_zh = zh[-40:] if self.short_mode and len(zh) > 40 else zh
                if self._last_interim and \
                        text_similarity(interim_zh, self._last_interim[1]) >= 0.92:
                    continue
                if is_duplicate_cue(job["text"], interim_zh,
                                    self._recent_finals, job["start_s"]):
                    continue
                self._last_interim = (job["seg_id"], interim_zh)
                cue_id = f"{job['seg_id']}:interim"
                rev = self._next_revision(cue_id)
                accepted, _kind = self._cue_store.accept(
                    cue_id, rev, interim_zh,
                    order=(job["seg_id"], 10 ** 6))
                if accepted:  # 迟到/过期修订拒绝，防闪烁回跳
                    self._show_overlay(interim_zh, job["text"][-80:],
                                       job["lang"], True, cue_id, rev)
            else:
                # v1.4.0 段序 (seg_id, sub)：语义定稿句 sub 递增，
                # 同段后续句不被误判过期；更旧段序晚到一律拒绝
                order = (job["seg_id"], job.get("sub", 0))
                if order in self._shown_final_segs or \
                        job["seg_id"] < self._max_shown_seg or \
                        order < self._max_shown_order:
                    self._record_cue(job, zh=zh, tr_ms=tr_ms,
                                     displayed=False,
                                     reason="stale-skipped")
                    continue  # 旧段定稿晚到：绝不覆盖更新的字幕
                self._max_shown_order = max(self._max_shown_order, order)
                self._max_shown_seg = max(self._max_shown_seg, job["seg_id"])
                if is_duplicate_cue(job["text"], zh, self._recent_finals,
                                    job["start_s"]):
                    self._shown_final_segs.add(order)
                    self._record_cue(job, zh=zh, tr_ms=tr_ms,
                                     displayed=False, reason="deduped")
                    continue
                if not (zh or "").strip():
                    # 空翻译不刷空白字幕（闪断来源之一），记录原因
                    self._shown_final_segs.add(order)
                    self._record_cue(job, zh=zh, tr_ms=tr_ms,
                                     displayed=False,
                                     reason="empty-translation",
                                     translation_empty=True)
                    continue
                self._shown_final_segs.add(order)
                self._recent_finals.append((job["start_s"], job["text"], zh))
                self._recent_finals = self._recent_finals[-30:]
                self._last_interim = None
                # 短句模式：长句按分句拆成15-20字短条逐条显示（翻译仍带
                # 上下文，短句不失连贯）；保存也按短条细分时间戳。
                if self.short_mode:
                    cues = split_cue(zh, job["text"],
                                     job["start_s"], job["end_s"])
                else:
                    cues = [(job["start_s"], job["end_s"], job["text"], zh)]
                cue_id = f"{job['seg_id']}:{job.get('sub', 0)}"
                rev = self._next_revision(cue_id)
                accepted, _kind = self._cue_store.accept(
                    cue_id, rev, zh, order=order, final=True)
                if not accepted:
                    self._record_cue(job, zh=zh, tr_ms=tr_ms,
                                     displayed=False,
                                     reason="stale-skipped")
                    continue
                self._cue_store.prune_before(order)
                show_chunks = getattr(self.overlay, "show_chunks", None)
                if show_chunks and len(cues) > 1:
                    try:
                        show_chunks(
                            [(c[3], self._display_src(c[2], job["lang"]))
                             for c in cues],
                            src_lang=job["lang"], cue_id=cue_id,
                            revision=rev)
                    except TypeError:
                        show_chunks([(c[3], c[2]) for c in cues],
                                    src_lang=job["lang"])
                else:
                    self._show_overlay(cues[0][3], cues[0][2], job["lang"],
                                       False, cue_id, rev)
                self.latencies.append((job.get("asr_ms", 0), tr_ms))
                lag_ms = int((time.time() - job["end_wall"]) * 1000)
                a_depth, t_depth = self._queue_depths()
                self._record_cue(job, zh=zh, tr_ms=tr_ms,
                                 displayed=True)
                self.status(
                    f"[{job['lang']}] 切句{job.get('dur', 0):.1f}秒 "
                    f"排队{job.get('asr_queue_wait_ms', 0) + job.get('tr_queue_wait_ms', 0)}ms "
                    f"识别{job.get('asr_ms', 0)}ms 翻译{tr_ms}ms "
                    f"总延迟约{lag_ms / 1000:.1f}秒 "
                    f"队列{a_depth}/{t_depth} 丢弃临时{self.dropped_interim}")
                if self.saver:
                    for c_start, c_end, c_src, c_zh in cues:
                        self.saver.add(c_start, c_end, c_src, c_zh,
                                       job["lang"])

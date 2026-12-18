"""单应用音频采集（Windows 进程回环，v1.4.0，自研实现）。

只抓某个应用（进程树）的声音，其他应用/系统提示音不进字幕；
全系统回环仍是默认选项（见 realtime.CaptureManager）。
原理：Windows 10 2004+ 的 WASAPI 进程回环——
ActivateAudioInterfaceAsync 以 VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK
虚拟设备 + AUDIOCLIENT_ACTIVATION_PARAMS（目标 PID）激活 IAudioClient，
再以 LOOPBACK 标志初始化 IAudioCaptureClient 拉取 PCM。
纯 ctypes 实现，无新增依赖；非 Windows / 系统太旧 / 目标进程不存在时
抛 ProcessCaptureUnavailable，调用方降级回全系统回环并明示用户。

注意：本模块的 COM 路径只能在 Windows 实测；Linux 上仅纯逻辑
（进程选择解析、PCM 转换）有单元测试覆盖。
"""
import os
import struct
import sys
import threading
import time

import numpy as np

SAMPLE_RATE = 16000


class ProcessCaptureUnavailable(RuntimeError):
    pass


def is_supported_platform():
    return sys.platform == "win32"


def parse_process_selection(selection):
    """解析配置里的应用选择：返回 exe 名（小写）或 None（全系统）。

    存 exe 名而非 PID：PID 每次启动都变，exe 名稳定，启动时再解析
    当前 PID。空/None/"system" 表示全系统回环。
    """
    s = (selection or "").strip()
    if not s or s.lower() in ("system", "all", "全系统"):
        return None
    return s.replace("\\", "/").rstrip("/").split("/")[-1].lower()


def pick_process(candidates, exe_name):
    """从候选进程 [{pid, exe, title}] 里挑目标：exe 名精确匹配优先，
    有窗口标题的优先（主窗口进程通常是出声的那个）。无匹配返回 None。"""
    want = parse_process_selection(exe_name)
    if not want:
        return None
    matches = [c for c in candidates or []
               if (c.get("exe") or "").lower() == want]
    if not matches:
        return None
    matches.sort(key=lambda c: (0 if c.get("title") else 1, c.get("pid", 0)))
    return matches[0]


def pcm_to_mono16k(data, channels, rate, fmt="f32"):
    """交错 PCM bytes -> 16kHz 单声道 float32（与 realtime.resample_mono
    同语义，独立实现避免循环导入）。"""
    if fmt == "i16":
        audio = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
    elif fmt == "i32":
        audio = np.frombuffer(data, dtype=np.int32).astype(np.float32) / 2147483648.0
    else:
        audio = np.frombuffer(data, dtype=np.float32)
    channels = max(1, int(channels or 1))
    usable = (len(audio) // channels) * channels
    if usable == 0:
        return np.zeros(0, dtype=np.float32)
    mono = audio[:usable].reshape(-1, channels).mean(axis=1)
    if rate and rate != SAMPLE_RATE and len(mono):
        n_out = max(1, int(len(mono) * SAMPLE_RATE / rate))
        idx = np.linspace(0, len(mono) - 1, n_out)
        mono = np.interp(idx, np.arange(len(mono)), mono).astype(np.float32)
    return mono


def list_window_processes():
    """列出有可见窗口的进程 [{pid, exe, title}]，供设置界面选应用。
    非 Windows 返回 []。同一 pid 只保留第一个窗口标题。"""
    if not is_supported_platform():
        return []
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    found = {}

    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND,
                                   wintypes.LPARAM)

    def _cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            return True
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value and pid.value not in found and \
                pid.value != os.getpid():
            found[pid.value] = title
        return True

    user32.EnumWindows(enum_proc(_cb), 0)
    out = []
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    for pid, title in found.items():
        exe = ""
        handle = kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if handle:
            try:
                buf = ctypes.create_unicode_buffer(1024)
                size = wintypes.DWORD(len(buf))
                if kernel32.QueryFullProcessImageNameW(
                        handle, 0, buf, ctypes.byref(size)):
                    exe = os.path.basename(buf.value)
            finally:
                kernel32.CloseHandle(handle)
        if exe:
            out.append({"pid": pid, "exe": exe, "title": title})
    out.sort(key=lambda c: (c["exe"].lower(), c["pid"]))
    return out


# ---------------- Windows WASAPI 进程回环（ctypes COM） ----------------

def _guid_bytes(text):
    """'{xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx}' -> 16 字节小端 GUID。"""
    parts = text.strip("{}").split("-")
    return (struct.pack("<IHH", int(parts[0], 16), int(parts[1], 16),
                        int(parts[2], 16))
            + bytes.fromhex(parts[3]) + bytes.fromhex(parts[4]))


_IID_IAUDIO_CLIENT = "{1CB9AD4C-DBFA-4c32-B178-C2F568A703B2}"
_IID_IAUDIO_CAPTURE_CLIENT = "{C8ADBD64-E71E-48a0-A4DE-185C395CD317}"
_IID_COMPLETION_HANDLER = "{41D949AB-9862-444A-80F6-C261334DA5EB}"
_IID_IUNKNOWN = "{00000000-0000-0000-C000-000000000046}"
_VIRTUAL_DEVICE = "VAD\\Process_Loopback"


class ProcessLoopbackCapture:
    """抓单个进程树声音。callback(mono16k_float32) 在拉取线程调用。
    start() 失败抛 ProcessCaptureUnavailable（调用方降级全系统回环）。"""

    def __init__(self, pid, callback, status=None, diag=None):
        self.pid = int(pid)
        self.callback = callback
        self.status = status or (lambda s: None)
        self.diag = diag or (lambda s: None)
        self.level = 0.0
        self.max_level = 0.0
        self.frames = 0
        self._stop = threading.Event()
        self._thread = None
        self._refs = []  # 防 ctypes 回调被 GC

    def start(self):
        if not is_supported_platform():
            raise ProcessCaptureUnavailable(
                "单应用采集仅支持 Windows 10 2004 及以上")
        started = threading.Event()
        error = {}

        def run():
            try:
                self._run(started)
            except Exception as e:
                error["e"] = e
                started.set()
                if not self._stop.is_set():
                    self.status(f"⚠ 单应用采集出错：{e}")
                    self.diag(f"进程回环出错 pid={self.pid}：{e!r}")

        self._thread = threading.Thread(target=run, daemon=True)
        self._thread.start()
        if not started.wait(timeout=8) or "e" in error:
            self._stop.set()
            raise ProcessCaptureUnavailable(
                f"单应用采集启动失败：{error.get('e', '超时')}"
                "（需 Windows 10 2004+，且目标应用正在运行）")
        return self

    def stop(self):
        self._stop.set()

    # -- COM 细节（仅 Windows 执行） --
    def _run(self, started):
        import ctypes
        from ctypes import wintypes

        ole32 = ctypes.windll.ole32
        mmdevapi = ctypes.windll.mmdevapi
        # COM 初始化（多线程套间）；已初始化返回 S_FALSE 也可继续
        ole32.CoInitializeEx(None, 0x0)  # COINIT_MULTITHREADED
        try:
            client = self._activate(ctypes, wintypes, mmdevapi)
            fmt = self._mix_format(ctypes, client)
            self._initialize(ctypes, client, fmt)
            capture = self._get_capture_client(ctypes, client)
            self._call(client, 10)  # IAudioClient::Start
            started.set()
            self.diag(f"进程回环启动 pid={self.pid} rate={fmt['rate']} "
                      f"channels={fmt['channels']} fmt={fmt['fmt']}")
            try:
                self._pump(ctypes, capture, fmt)
            finally:
                try:
                    self._call(client, 11)  # Stop
                except Exception:
                    pass
                self._release(capture)
                self._release(client)
        finally:
            ole32.CoUninitialize()

    @staticmethod
    def _vtable(obj):
        import ctypes
        return ctypes.cast(obj, ctypes.POINTER(ctypes.c_void_p))[0]

    def _call(self, obj, index, *args, restype=None, argtypes=None):
        """调用 COM 接口第 index 个虚函数（0=QueryInterface）。"""
        import ctypes
        vtbl = ctypes.cast(self._vtable(obj),
                           ctypes.POINTER(ctypes.c_void_p))
        proto = ctypes.WINFUNCTYPE(restype or ctypes.c_long,
                                   ctypes.c_void_p, *(argtypes or []))
        fn = proto(vtbl[index])
        return fn(obj, *args)

    def _release(self, obj):
        try:
            self._call(obj, 2, restype=__import__("ctypes").c_ulong)
        except Exception:
            pass

    def _activate(self, ctypes, wintypes, mmdevapi):
        """ActivateAudioInterfaceAsync + 完成回调 -> IAudioClient 指针。"""
        done = threading.Event()
        result = {}

        # AUDIOCLIENT_ACTIVATION_PARAMS:
        #   ActivationType(4) + ProcessLoopbackParams{TargetProcessId(4),
        #   ProcessLoopbackMode(4)}，共 12 字节
        params = struct.pack("<III", 1, self.pid, 0)
        params_buf = ctypes.create_string_buffer(params, len(params))

        class Blob(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.ULONG),
                        ("pBlobData", ctypes.c_void_p)]

        class PropVariant(ctypes.Structure):
            _fields_ = [("vt", wintypes.USHORT),
                        ("wReserved1", wintypes.USHORT),
                        ("wReserved2", wintypes.USHORT),
                        ("wReserved3", wintypes.USHORT),
                        ("blob", Blob)]

        prop = PropVariant()
        prop.vt = 65  # VT_BLOB
        prop.blob.cbSize = len(params)
        prop.blob.pBlobData = ctypes.cast(params_buf, ctypes.c_void_p).value

        # IActivateAudioInterfaceCompletionHandler COM 对象（手写虚表）
        handler_iid = _guid_bytes(_IID_COMPLETION_HANDLER)
        unknown_iid = _guid_bytes(_IID_IUNKNOWN)
        refcount = [1]

        def query_interface(this, riid, ppv):
            guid = ctypes.string_at(riid, 16)
            if guid in (handler_iid, unknown_iid):
                ctypes.cast(ppv, ctypes.POINTER(ctypes.c_void_p))[0] = this
                refcount[0] += 1
                return 0
            ctypes.cast(ppv, ctypes.POINTER(ctypes.c_void_p))[0] = None
            return -2147467262  # E_NOINTERFACE

        def add_ref(this):
            refcount[0] += 1
            return refcount[0]

        def release(this):
            refcount[0] -= 1
            return max(0, refcount[0])

        def activate_completed(this, async_op):
            # IActivateAudioInterfaceAsyncOperation::GetActivateResult
            hr = ctypes.c_long(0)
            unk = ctypes.c_void_p()
            try:
                self._call(async_op, 3, ctypes.byref(hr),
                           ctypes.byref(unk),
                           argtypes=[ctypes.POINTER(ctypes.c_long),
                                     ctypes.POINTER(ctypes.c_void_p)])
                result["hr"] = hr.value
                result["unk"] = unk.value
            except Exception as e:
                result["hr"] = -1
                result["error"] = e
            done.set()
            return 0

        qi_t = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p,
                                  ctypes.c_void_p, ctypes.c_void_p)
        ref_t = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
        done_t = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p,
                                    ctypes.c_void_p)
        callbacks = [qi_t(query_interface), ref_t(add_ref),
                     ref_t(release), done_t(activate_completed)]
        vtbl = (ctypes.c_void_p * 4)(
            *[ctypes.cast(c, ctypes.c_void_p).value for c in callbacks])
        handler = (ctypes.c_void_p * 1)(
            ctypes.cast(vtbl, ctypes.c_void_p).value)
        self._refs.extend(callbacks + [vtbl, handler, params_buf])

        async_op = ctypes.c_void_p()
        iid = ctypes.create_string_buffer(
            _guid_bytes(_IID_IAUDIO_CLIENT), 16)
        activate = mmdevapi.ActivateAudioInterfaceAsync
        activate.restype = ctypes.c_long
        activate.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p,
                             ctypes.POINTER(PropVariant), ctypes.c_void_p,
                             ctypes.POINTER(ctypes.c_void_p)]
        hr = activate(_VIRTUAL_DEVICE, iid, ctypes.byref(prop),
                      ctypes.cast(handler, ctypes.c_void_p),
                      ctypes.byref(async_op))
        if hr < 0:
            raise ProcessCaptureUnavailable(
                f"ActivateAudioInterfaceAsync 失败 HRESULT=0x{hr & 0xFFFFFFFF:08X}")
        if not done.wait(timeout=8):
            raise ProcessCaptureUnavailable("进程回环激活超时")
        if result.get("hr", -1) < 0 or not result.get("unk"):
            hr = result.get("hr", -1)
            raise ProcessCaptureUnavailable(
                f"进程回环激活失败 HRESULT=0x{hr & 0xFFFFFFFF:08X}"
                "（系统版本或目标进程不支持）")
        if async_op.value:
            self._release(async_op.value)
        return result["unk"]

    def _mix_format(self, ctypes, client):
        fmt_ptr = ctypes.c_void_p()
        hr = self._call(client, 8, ctypes.byref(fmt_ptr),  # GetMixFormat
                        argtypes=[ctypes.POINTER(ctypes.c_void_p)])
        if hr < 0 or not fmt_ptr.value:
            raise ProcessCaptureUnavailable("读取进程回环音频格式失败")
        try:
            raw = ctypes.string_at(fmt_ptr.value, 18)
            tag, channels, rate, _avg, _align, bits = struct.unpack(
                "<HHIIHH", raw)
            fmt = "f32"
            if tag == 1:  # WAVE_FORMAT_PCM
                fmt = "i16" if bits <= 16 else "i32"
            elif tag == 0xFFFE:  # EXTENSIBLE：子格式在偏移 24
                sub = ctypes.string_at(fmt_ptr.value + 24, 2)
                sub_tag = struct.unpack("<H", sub)[0]
                fmt = "f32" if sub_tag == 3 else ("i16" if bits <= 16
                                                  else "i32")
            return {"ptr": fmt_ptr.value, "channels": channels or 2,
                    "rate": rate or 48000, "fmt": fmt, "bits": bits}
        except Exception:
            ctypes.windll.ole32.CoTaskMemFree(fmt_ptr)
            raise

    def _initialize(self, ctypes, client, fmt):
        AUDCLNT_SHAREMODE_SHARED = 0
        AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
        hr = self._call(
            client, 3,  # Initialize
            AUDCLNT_SHAREMODE_SHARED, AUDCLNT_STREAMFLAGS_LOOPBACK,
            10_000_000, 0, fmt["ptr"], None,  # 1 秒缓冲（100ns 单位）
            argtypes=[ctypes.c_int, ctypes.c_uint32, ctypes.c_int64,
                      ctypes.c_int64, ctypes.c_void_p, ctypes.c_void_p])
        ctypes.windll.ole32.CoTaskMemFree(ctypes.c_void_p(fmt["ptr"]))
        if hr < 0:
            raise ProcessCaptureUnavailable(
                f"IAudioClient::Initialize 失败 HRESULT=0x{hr & 0xFFFFFFFF:08X}")

    def _get_capture_client(self, ctypes, client):
        iid = ctypes.create_string_buffer(
            _guid_bytes(_IID_IAUDIO_CAPTURE_CLIENT), 16)
        capture = ctypes.c_void_p()
        hr = self._call(client, 14, iid, ctypes.byref(capture),  # GetService
                        argtypes=[ctypes.c_void_p,
                                  ctypes.POINTER(ctypes.c_void_p)])
        if hr < 0 or not capture.value:
            raise ProcessCaptureUnavailable("获取 IAudioCaptureClient 失败")
        return capture.value

    def _pump(self, ctypes, capture, fmt):
        bytes_per_frame = fmt["channels"] * (2 if fmt["fmt"] == "i16" else 4)
        while not self._stop.is_set():
            packet = ctypes.c_uint32(0)
            hr = self._call(capture, 5, ctypes.byref(packet),  # GetNextPacketSize
                            argtypes=[ctypes.POINTER(ctypes.c_uint32)])
            if hr < 0:
                raise ProcessCaptureUnavailable(
                    f"GetNextPacketSize 失败 HRESULT=0x{hr & 0xFFFFFFFF:08X}")
            if packet.value == 0:
                time.sleep(0.01)
                continue
            while packet.value > 0 and not self._stop.is_set():
                data_ptr = ctypes.c_void_p()
                frames = ctypes.c_uint32(0)
                flags = ctypes.c_uint32(0)
                hr = self._call(
                    capture, 3,  # GetBuffer
                    ctypes.byref(data_ptr), ctypes.byref(frames),
                    ctypes.byref(flags), None, None,
                    argtypes=[ctypes.POINTER(ctypes.c_void_p),
                              ctypes.POINTER(ctypes.c_uint32),
                              ctypes.POINTER(ctypes.c_uint32),
                              ctypes.c_void_p, ctypes.c_void_p])
                if hr < 0:
                    raise ProcessCaptureUnavailable(
                        f"GetBuffer 失败 HRESULT=0x{hr & 0xFFFFFFFF:08X}")
                try:
                    if frames.value:
                        AUDCLNT_BUFFERFLAGS_SILENT = 0x2
                        if flags.value & AUDCLNT_BUFFERFLAGS_SILENT or \
                                not data_ptr.value:
                            mono = np.zeros(
                                max(1, int(frames.value * SAMPLE_RATE
                                           / fmt["rate"])),
                                dtype=np.float32)
                        else:
                            raw = ctypes.string_at(
                                data_ptr.value,
                                frames.value * bytes_per_frame)
                            mono = pcm_to_mono16k(
                                raw, fmt["channels"], fmt["rate"],
                                fmt["fmt"])
                        self.frames += 1
                        if len(mono):
                            rms = float(np.sqrt(np.mean(mono ** 2)))
                            self.level = max(rms, self.level * 0.7)
                            self.max_level = max(self.max_level, rms)
                        self.callback(mono)
                finally:
                    self._call(capture, 4, frames.value,  # ReleaseBuffer
                               argtypes=[ctypes.c_uint32])
                packet = ctypes.c_uint32(0)
                self._call(capture, 5, ctypes.byref(packet),
                           argtypes=[ctypes.POINTER(ctypes.c_uint32)])

"""ASR：whisper.cpp（large-v3-turbo，英/日/韩/俄）。

实时模式走 whisper-server 常驻进程（模型只加载一次，POST /inference），
避免每句重新加载 1.5GB 模型。文件模式走 whisper-cli 整文件出 SRT 时间轴。
官方 whisper.cpp 发布包没有 Windows Vulkan 版（只有 CPU/BLAS/CUDA），
v0.2 打包官方 BLAS x64 版；若同目录存在自编译 Vulkan 版 whisper-cli，
把二进制放进 whisper/ 文件夹即可替换，接口不变。
"""
import io, json, os, re, subprocess, time, urllib.request, uuid, wave

import numpy as np

from config import APP_DIR, bundled_path

# v1.3.6 静音/噪声标记过滤：Fun-ASR 静音段输出 /sil，SenseVoice 静音段
# 可能只输出句号「。」并被翻译模型幻觉成整句。标记与纯标点一律清掉，
# 清完为空 = 无语音，不显示/不翻译/不当字幕句。
_MARKER_RE = re.compile(
    r"(?i)(?:/\s*sil\b|<\s*/?\s*sil(?:ence)?\s*>|\[\s*silence\s*\]"
    r"|\(\s*silence\s*\)|<\s*/?\s*noise\s*>|\[\s*noise\s*\]"
    r"|\(\s*noise\s*\)|/\s*noise\b|\[\s*(?:music|applause|laughter|"
    r"laughs?|coughs?|sighs?|breathing|inaudible|blank[_ ]?audio|"
    r"no[_ ]?speech|unk|unknown)\s*\]|\(\s*(?:music|applause|laughter|"
    r"inaudible)\s*\)|<\s*unk\s*>|<\|[^|]*\|>|♪+|♫+)")
_PUNCT_ONLY_RE = re.compile(
    r"^[\s，。！？.!?；;：:、…·\-—~～\"'“”‘’()（）\[\]【】<>《》/\\|]+$")


def clean_asr_text(text, language=None):
    """清掉识别结果里的静音/噪声/事件标记；纯标记或纯标点返回空串。

    v1.3.7：SenseVoice 日/中文输出词间带空格（实测「明日 の 朝」），
    影响原文对照与去重；日/中/粤去掉 CJK 字符间空格，韩/英保留。"""
    t = _MARKER_RE.sub(" ", text or "")
    t = re.sub(r"\s+", " ", t).strip(" ，、")
    if language in ("ja", "zh", "yue") or (
            language in (None, "auto") and re.search(r"[\u3040-\u30ff]", t)):
        t = re.sub(r"(?<=[\u3040-\u30ff\u4e00-\u9fff])\s+(?=[\u3040-\u30ff\u4e00-\u9fff])", "", t)
        t = re.sub(r"\s+([，。！？、])", r"\1", t)
    if not t or _PUNCT_ONLY_RE.match(t):
        return ""
    return t


def is_silence_marker(text):
    """原文是否为静音/噪声标记或纯标点（无实际语音内容）。"""
    return bool((text or "").strip()) and not clean_asr_text(text)

WHISPER_DIR = bundled_path("whisper")  # exe 旁优先，可替换自编译版


def _exe(name):
    p = os.path.join(WHISPER_DIR, name + ".exe")
    return p if os.path.exists(p) else os.path.join(WHISPER_DIR, name)


def wav_bytes(audio_f32_16k):
    pcm = np.clip(audio_f32_16k * 32767, -32768, 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


class WhisperServer:
    PORT = 18080

    engine = "whisper"
    label = "Whisper"

    def __init__(self, model_path, status=None):
        self.model_path = model_path
        self.engine_key = f"whisper:{model_path}"
        self.status = status or (lambda s: None)
        self.proc = None

    def ensure(self):
        if self.proc and self.proc.poll() is None:
            return
        cmd = [_exe("whisper-server"), "-m", self.model_path,
               "--host", "127.0.0.1", "--port", str(self.PORT),
               "-t", str(max(4, (os.cpu_count() or 8) - 2)),
               "--no-timestamps"]
        kw = {}
        if os.name == "nt":
            kw["creationflags"] = subprocess.CREATE_NO_WINDOW
        self.status(f"识别模型加载中（{self.label}，首次约几十秒）…")
        self.proc = subprocess.Popen(
            cmd, cwd=WHISPER_DIR,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
        deadline = time.time() + 300
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError("whisper-server 启动失败（模型文件可能损坏）")
            try:
                req = urllib.request.Request(f"http://127.0.0.1:{self.PORT}/")
                urllib.request.urlopen(req, timeout=2)
                self.status("识别模型已就绪")
                return
            except urllib.error.HTTPError:
                self.status("识别模型已就绪")
                return
            except Exception:
                time.sleep(1)
        raise RuntimeError("whisper-server 启动超时")

    def transcribe(self, audio_f32_16k, language=None):
        """返回 (文本, 语言代码)。language=None 自动判断。"""
        self.ensure()
        boundary = uuid.uuid4().hex
        parts = []
        def field(name, value):
            parts.append(
                f"--{boundary}\r\nContent-Disposition: form-data; "
                f"name=\"{name}\"\r\n\r\n{value}\r\n".encode())
        field("language", language or "auto")
        field("response_format", "json")
        field("temperature", "0.0")
        # 短句缩小 encoder 上下文，CPU 上显著提速（默认 1500 对应 30 秒）
        dur = len(audio_f32_16k) / 16000
        field("audio_ctx", str(max(256, min(1500, int(dur * 50) + 128))))
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
            f"filename=\"seg.wav\"\r\nContent-Type: audio/wav\r\n\r\n".encode()
            + wav_bytes(audio_f32_16k) + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.PORT}/inference",
            data=b"".join(parts),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        with urllib.request.urlopen(req, timeout=300) as r:
            d = json.load(r)
        text = (d.get("text") or "").strip()
        lang = language or d.get("language") or "auto"
        return clean_asr_text(text, lang), lang

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
        self.proc = None


def transcribe_file_srt(model_path, wav_path, language=None):
    """文件模式：whisper-cli 整文件识别，返回 [(start, end, text)] 与语言。"""
    out_base = wav_path + ".out"
    cmd = [_exe("whisper-cli"), "-m", model_path, "-f", wav_path,
           "-osrt", "-of", out_base, "-l", language or "auto",
           "-t", str(max(4, (os.cpu_count() or 8) - 2)), "-bs", "5"]
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = subprocess.CREATE_NO_WINDOW
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=7200, **kw)
    if r.returncode != 0:
        raise RuntimeError(f"whisper-cli 失败：{r.stderr[-500:]}")
    segs = parse_srt(out_base + ".srt")
    lang = language
    if not lang:  # whisper-cli stderr 含 auto-detected language
        for line in (r.stderr or "").splitlines():
            if "auto-detected language:" in line:
                lang = line.split("auto-detected language:")[1].strip().split()[0]
                break
    return segs, lang or "auto"


def parse_srt(path):
    segs, block = [], []
    def flush(b):
        if len(b) >= 3 and "-->" in b[1]:
            a, _, c = b[1].partition("-->")
            txt = clean_asr_text(" ".join(b[2:]))
            if txt:
                segs.append((_srt_time(a), _srt_time(c), txt))
    with open(path, encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.strip()
            if line:
                block.append(line)
            else:
                flush(block); block = []
    flush(block)
    return segs


def _srt_time(s):
    s = s.strip().replace(",", ".")
    h, m, sec = s.split(":")
    return int(h) * 3600 + int(m) * 60 + float(sec)


# ---------------- SenseVoice（sherpa-onnx，v0.5） ----------------
# 中/英/日/韩/粤，int8 约229MB，CPU 上很快（低延迟实时）；不支持俄语。
# sherpa-onnx Windows 版只有 cpu/cuda/coreml provider，AMD 显卡用不上，
# 但 SenseVoice 本身小，CPU 实时足够。DLL 在 site-packages/sherpa_onnx/lib，
# 导入前用 add_dll_directory 指过去（打包内置，用户不用装）。

def _import_sherpa():
    import sys
    for base in sys.path:
        lib = os.path.join(base, "sherpa_onnx", "lib")
        if os.path.isdir(lib) and hasattr(os, "add_dll_directory"):
            try:
                os.add_dll_directory(lib)
            except Exception:
                pass
    import sherpa_onnx
    return sherpa_onnx


class SenseVoiceEngine:
    engine = "sensevoice"

    def __init__(self, model_dir, status=None, label="SenseVoice-Small"):
        self.model_dir = model_dir
        self.model_path = os.path.join(model_dir, "model.int8.onnx")
        self.label = label
        self.status = status or (lambda s: None)
        self._rec = None
        self._rec_lang = None

    @property
    def engine_key(self):
        return f"sensevoice:{self.model_dir}"

    def ensure(self, language=None):
        lang = language if language in ("zh", "en", "ja", "ko", "yue") else "auto"
        if self._rec is not None and self._rec_lang == lang:
            return
        sherpa_onnx = _import_sherpa()
        self.status(f"识别模型加载中（{self.label}）…")
        self._rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=self.model_path,
            tokens=os.path.join(self.model_dir, "tokens.txt"),
            num_threads=max(2, min(8, (os.cpu_count() or 8) - 2)),
            language=lang, use_itn=True, provider="cpu")
        self._rec_lang = lang
        self.status("识别模型已就绪")

    def transcribe(self, audio_f32_16k, language=None):
        """返回 (文本, 语言代码)。language=None 自动判断；俄语不支持。"""
        if language == "ru":
            raise RuntimeError("SenseVoice 不支持俄语，请在设置里换 Whisper 模型")
        self.ensure(language)
        stream = self._rec.create_stream()
        stream.accept_waveform(16000, np.asarray(audio_f32_16k, dtype=np.float32))
        self._rec.decode_stream(stream)
        text = (stream.result.text or "").strip()
        lang = language
        if not lang:
            raw = getattr(stream.result, "lang", "") or ""
            lang = raw.strip("<|>") or "auto"
        # 个别版本 text 里带 <|ja|> 等标签，清掉
        for tag in ("<|zh|>", "<|en|>", "<|ja|>", "<|ko|>", "<|yue|>",
                    "<|nospeech|>", "<|withitn|>", "<|woitn|>"):
            text = text.replace(tag, "")
        return clean_asr_text(text, lang), lang

    def stop(self):
        self._rec = None
        self._rec_lang = None


def make_asr_engine(spec, status=None):
    """按 resolve_asr 的 spec 建识别引擎（统一 transcribe/ensure/stop 接口）。"""
    if spec["engine"] == "sensevoice":
        return SenseVoiceEngine(spec["path"], status=status, label=spec["label"])
    if spec["engine"] in ("funasr_nano", "parakeet"):
        return make_sherpa_engine(spec, status=status)
    eng = WhisperServer(spec["path"], status=status)
    eng.label = spec["label"]
    eng.engine = "whisper"
    eng.engine_key = f"whisper:{spec['path']}"
    return eng


def transcribe_file_sensevoice(model_dir, wav_path, language=None,
                               progress=None):
    """文件模式 SenseVoice：能量 VAD 切句后逐句识别，返回 ([(s,e,text)], 语言)。"""
    with wave.open(wav_path, "rb") as w:
        sr, ch = w.getframerate(), w.getnchannels()
        audio = np.frombuffer(w.readframes(w.getnframes()),
                              dtype=np.int16).astype(np.float32) / 32768
    if ch > 1:
        audio = audio.reshape(-1, ch).mean(axis=1)
    if sr != 16000:
        n_out = int(len(audio) * 16000 / sr)
        audio = np.interp(np.linspace(0, len(audio) - 1, n_out),
                          np.arange(len(audio)), audio).astype(np.float32)
    eng = SenseVoiceEngine(model_dir)
    eng.ensure(language)
    segs, langs = [], []
    spans = _vad_spans(audio)
    for i, (a, b) in enumerate(spans):
        text, lang = eng.transcribe(audio[a:b], language=language)
        if text:
            segs.append((a / 16000, b / 16000, text))
            langs.append(lang)
        if progress and i % 20 == 0:
            progress(f"识别中 {i}/{len(spans)} 句…")
    lang = language or (max(set(langs), key=langs.count) if langs else "auto")
    return segs, lang


def _vad_spans(audio, sr=16000):
    """简单能量 VAD：0.65 秒静音断句，最短0.5秒，最长12秒。返回采样点区间。"""
    frame = sr // 50  # 20ms
    spans, start, silence, speech = [], None, 0.0, 0.0
    noise = 0.002
    n = len(audio) // frame
    for i in range(n):
        chunk = audio[i * frame:(i + 1) * frame]
        rms = float(np.sqrt(np.mean(chunk ** 2))) if len(chunk) else 0.0
        loud = rms > max(0.006, noise * 3)
        if loud:
            if start is None:
                start = max(0, i * frame - sr * 3 // 10)
                speech = 0.0
            silence = 0.0
            speech += frame / sr
        elif start is not None:
            silence += frame / sr
            if silence >= 0.65:
                if speech >= 0.5:
                    spans.append((start, i * frame))
                start, speech, silence = None, 0.0, 0.0
        else:
            noise = min(0.02, noise * 0.98 + rms * 0.02)
        if start is not None and speech >= 12.0:
            spans.append((start, (i + 1) * frame))
            start, speech, silence = None, 0.0, 0.0
    if start is not None and speech >= 0.5:
        spans.append((start, n * frame))
    return spans


# ---------------- Fun-ASR-Nano / Parakeet（sherpa-onnx，v1.3） ----------------
# Fun-ASR-Nano-2512 int8（官方 sherpa-onnx 包）：中/英/日，SenseVoice 编码器
# + Qwen3-0.6B 解码，CPU 可跑（AMD 显卡无 provider，用 CPU）。
# Parakeet TDT 0.6B v3 int8：25 种欧洲语言含俄语，不含日/韩/中，CPU 极快。

class _SherpaEngine:
    engine = "sherpa"
    languages = ()
    lang_names = {}

    def __init__(self, model_dir, status=None, label=""):
        self.model_dir = model_dir
        self.label = label or self.engine
        self.status = status or (lambda s: None)
        self._rec = None

    @property
    def engine_key(self):
        return f"{self.engine}:{self.model_dir}"

    def _threads(self):
        return max(2, min(8, (os.cpu_count() or 8) - 2))

    def _build(self, sherpa_onnx):
        raise NotImplementedError

    def ensure(self, language=None):
        if self._rec is not None:
            return
        sherpa_onnx = _import_sherpa()
        self.status(f"识别模型加载中（{self.label}）…")
        self._rec = self._build(sherpa_onnx)
        self.status("识别模型已就绪")

    def transcribe(self, audio_f32_16k, language=None):
        if language and language not in self.languages:
            raise RuntimeError(
                f"{self.label.split('—')[0]} 不支持该语言，请在设置里换模型")
        self.ensure(language)
        stream = self._rec.create_stream()
        name = self.lang_names.get(language or "")
        if name:
            try:
                stream.set_option("language", name)
            except Exception:
                pass
        stream.accept_waveform(16000, np.asarray(audio_f32_16k, dtype=np.float32))
        self._rec.decode_stream(stream)
        text = (stream.result.text or "").strip()
        return clean_asr_text(text, language), language or "auto"

    def stop(self):
        self._rec = None


class FunASRNanoEngine(_SherpaEngine):
    engine = "funasr_nano"
    languages = ("zh", "en", "ja")
    lang_names = {"zh": "中文", "en": "英文", "ja": "日文"}

    def _build(self, sherpa_onnx):
        d = self.model_dir
        return sherpa_onnx.OfflineRecognizer.from_funasr_nano(
            encoder_adaptor=os.path.join(d, "encoder_adaptor.int8.onnx"),
            llm=os.path.join(d, "llm.int8.onnx"),
            embedding=os.path.join(d, "embedding.int8.onnx"),
            tokenizer=os.path.join(d, "Qwen3-0.6B"),
            num_threads=self._threads(), provider="cpu")


class ParakeetEngine(_SherpaEngine):
    engine = "parakeet"
    languages = ("en", "ru")

    def _build(self, sherpa_onnx):
        d = self.model_dir
        return sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=os.path.join(d, "encoder.int8.onnx"),
            decoder=os.path.join(d, "decoder.int8.onnx"),
            joiner=os.path.join(d, "joiner.int8.onnx"),
            tokens=os.path.join(d, "tokens.txt"),
            num_threads=self._threads(), provider="cpu",
            model_type="nemo_transducer")


def make_sherpa_engine(spec, status=None):
    cls = {"funasr_nano": FunASRNanoEngine,
           "parakeet": ParakeetEngine}[spec["engine"]]
    return cls(spec["path"], status=status, label=spec["label"])


def transcribe_file_sherpa(spec, wav_path, language=None, progress=None):
    """文件模式 sherpa 系（SenseVoice/Fun-ASR-Nano/Parakeet）：VAD 切句逐句识别。"""
    with wave.open(wav_path, "rb") as w:
        sr, ch = w.getframerate(), w.getnchannels()
        audio = np.frombuffer(w.readframes(w.getnframes()),
                              dtype=np.int16).astype(np.float32) / 32768
    if ch > 1:
        audio = audio.reshape(-1, ch).mean(axis=1)
    if sr != 16000:
        n_out = int(len(audio) * 16000 / sr)
        audio = np.interp(np.linspace(0, len(audio) - 1, n_out),
                          np.arange(len(audio)), audio).astype(np.float32)
    if spec["engine"] == "sensevoice":
        eng = SenseVoiceEngine(spec["path"], label=spec["label"])
    else:
        eng = make_sherpa_engine(spec)
    eng.ensure(language)
    segs, langs = [], []
    spans = _vad_spans(audio)
    for i, (a, b) in enumerate(spans):
        text, lang = eng.transcribe(audio[a:b], language=language)
        if text:
            segs.append((a / 16000, b / 16000, text))
            langs.append(lang)
        if progress and i % 20 == 0:
            progress(f"识别中 {i}/{len(spans)} 句…")
    lang = language or (max(set(langs), key=langs.count) if langs else "auto")
    return segs, lang

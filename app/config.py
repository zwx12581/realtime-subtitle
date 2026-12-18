"""配置管理：config.json 放在软件目录下，设置重启后保留。

识别模型选择（v0.5）：设置里下拉选，首次使用自动下载（断点续传+镜像），
可删除已下载模型腾空间。实时与电影文件模式可分别选模型。
- sensevoice：日韩英实时低延迟（约163MB），不支持俄语
- funasr-nano：中英日快速实时、准确率高（约842MB），不支持韩语/俄语
- parakeet：英文及欧洲语言（含俄语）最快最准（约487MB），不支持日韩中
- large-v3-turbo：多语言均衡，英日韩俄全支持（约1.5GB）
- large-v3：拖入电影生成最高质量（约2.9GB）
- custom：自己下载的 ggml .bin 文件
翻译：ollama（优先）/ bundled / custom_gguf / local_api / online。
自定义路径失效时自动回退默认并在界面提示，不崩溃。
"""
import json, os, sys


def _app_dir():
    """数据目录（config/models/外部程序）：单文件 exe（PyInstaller
    frozen）时为 exe 所在目录，源码运行时为 app/ 目录。绝不能用
    frozen 时的临时解压目录，否则配置和模型每次启动都丢。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def _resource_dir():
    """只读资源目录（fonts/icons）：frozen 时在解压目录 _MEIPASS。"""
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", _app_dir())
    return os.path.dirname(os.path.abspath(__file__))


APP_DIR = _app_dir()
RESOURCE_DIR = _resource_dir()


def bundled_path(*parts):
    """外部程序/资源路径：优先 exe 旁（用户可替换 whisper/llama/ffmpeg），
    其次单文件解压目录（打包内置资源）。返回第一个存在的路径，
    都不存在时返回 exe 旁路径（报错信息指向用户该放的位置）。"""
    beside = os.path.join(APP_DIR, *parts)
    if os.path.exists(beside):
        return beside
    inside = os.path.join(RESOURCE_DIR, *parts)
    return inside if os.path.exists(inside) else beside
CONFIG_PATH = os.path.join(APP_DIR, "config.json")
MODELS_DIR = os.path.join(APP_DIR, "models")

DEFAULT_ASR_MODEL = os.path.join(MODELS_DIR, "ggml-large-v3-turbo.bin")
DEFAULT_LLM_MODEL = os.path.join(MODELS_DIR, "Qwen3-4B-Instruct-2507-Q4_K_M.gguf")

_HF = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/"
_HFM = "https://hf-mirror.com/ggerganov/whisper.cpp/resolve/main/"
_SV_TAR = ("sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17.tar.bz2")
_SV_GH = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/"
          "asr-models/" + _SV_TAR)
_GH_ASR = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
_FUN_TAR = "sherpa-onnx-funasr-nano-int8-2025-12-30.tar.bz2"
_PARA_TAR = "sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8.tar.bz2"

# 识别模型注册表：label/note 直接显示在设置界面每个选项旁
ASR_MODELS = [
    {
        "id": "large-v3-turbo",
        "label": "Whisper large-v3-turbo（约1.5GB）— 适用：多语言均衡实时",
        "note": "多语言均衡实时：速度与准确平衡，英/日/韩/俄全支持，拿不准选它",
        "engine": "whisper",
        "languages": ["en", "ja", "ko", "ru", "zh"],
        "size": 1624555275,
        "files": [os.path.join(MODELS_DIR, "ggml-large-v3-turbo.bin")],
        "urls": [_HF + "ggml-large-v3-turbo.bin",
                 _HFM + "ggml-large-v3-turbo.bin"],
    },
    {
        "id": "large-v3",
        "label": "Whisper large-v3 完整版（约2.9GB）— 适用：拖电影生成最高质量",
        "note": "拖入电影预生成字幕：准确率最高但慢，实时看延迟大；英/日/韩/俄全支持",
        "engine": "whisper",
        "languages": ["en", "ja", "ko", "ru", "zh"],
        "size": 3095033483,
        "files": [os.path.join(MODELS_DIR, "ggml-large-v3.bin")],
        "urls": [_HF + "ggml-large-v3.bin", _HFM + "ggml-large-v3.bin"],
    },
    {
        "id": "sensevoice",
        "label": "SenseVoice-Small（约163MB）— 适用：日韩英实时低延迟",
        "note": "日韩英实时低延迟首选（比 Whisper 快很多，延迟大就换它）、模型小，中/英/日/韩/粤；⚠ 不支持俄语",
        "engine": "sensevoice",
        "languages": ["zh", "en", "ja", "ko", "yue"],
        "size": 163002883,  # 下载包大小；解压后模型约229MB
        "files": [os.path.join(MODELS_DIR, "sensevoice", "model.int8.onnx"),
                  os.path.join(MODELS_DIR, "sensevoice", "tokens.txt")],
        "archive_urls": [_SV_GH, "https://gh-proxy.com/" + _SV_GH],
        "archive_members": {
            "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17/model.int8.onnx":
                os.path.join(MODELS_DIR, "sensevoice", "model.int8.onnx"),
            "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17/tokens.txt":
                os.path.join(MODELS_DIR, "sensevoice", "tokens.txt"),
        },
    },
    {
        "id": "funasr-nano",
        "label": "Fun-ASR-Nano（约842MB，CPU较重可能延迟大）— 适用：中英日高准确，实时优先选SenseVoice",
        "note": "中/英/日快速实时：阿里新模型，准确率高于 SenseVoice、速度快；"
                "⚠ 不支持韩语/俄语（韩语用 SenseVoice，俄语用 Parakeet/Whisper）",
        "engine": "funasr_nano",
        "languages": ["zh", "en", "ja"],
        "size": 841730611,
        "files": [os.path.join(MODELS_DIR, "funasr-nano", "encoder_adaptor.int8.onnx"),
                  os.path.join(MODELS_DIR, "funasr-nano", "llm.int8.onnx"),
                  os.path.join(MODELS_DIR, "funasr-nano", "embedding.int8.onnx"),
                  os.path.join(MODELS_DIR, "funasr-nano", "Qwen3-0.6B", "tokenizer.json")],
        "archive_urls": [_GH_ASR + _FUN_TAR, "https://gh-proxy.com/" + _GH_ASR + _FUN_TAR],
        "archive_prefix": "sherpa-onnx-funasr-nano-int8-2025-12-30/",
        "archive_dest_dir": os.path.join(MODELS_DIR, "funasr-nano"),
        "archive_skip": ["test_wavs/"],
    },
    {
        "id": "parakeet",
        "label": "Parakeet TDT 0.6B v3（约487MB）— 适用：英文/欧洲语言最快最准",
        "note": "英文视频最快最准：25 种欧洲语言含俄语，CPU 上极快；"
                "⚠ 不支持日语/韩语/中文（日韩用 SenseVoice/Fun-ASR-Nano）",
        "engine": "parakeet",
        "languages": ["en", "ru"],
        "size": 487211443,
        "files": [os.path.join(MODELS_DIR, "parakeet", "encoder.int8.onnx"),
                  os.path.join(MODELS_DIR, "parakeet", "decoder.int8.onnx"),
                  os.path.join(MODELS_DIR, "parakeet", "joiner.int8.onnx"),
                  os.path.join(MODELS_DIR, "parakeet", "tokens.txt")],
        "archive_urls": [_GH_ASR + _PARA_TAR, "https://gh-proxy.com/" + _GH_ASR + _PARA_TAR],
        "archive_prefix": "sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8/",
        "archive_dest_dir": os.path.join(MODELS_DIR, "parakeet"),
        "archive_skip": ["test_wavs/"],
    },
    {
        "id": "custom",
        "label": "自定义模型文件 — 适用：自己下载的模型",
        "note": "自己下载的 ggml 模型（.bin），在下方选择文件路径",
        "engine": "whisper",
        "languages": ["en", "ja", "ko", "ru", "zh"],
        "size": 0,
        "files": [],
        "urls": [],
    },
]
ASR_MODEL_BY_ID = {m["id"]: m for m in ASR_MODELS}
FILE_MODEL_FOLLOW = "follow"  # 电影模式跟随实时模型

ASR_MODEL_URLS = ASR_MODEL_BY_ID["large-v3-turbo"]["urls"]
ASR_MODEL_SIZE = ASR_MODEL_BY_ID["large-v3-turbo"]["size"]
LLM_MODEL_URLS = [
    "https://huggingface.co/unsloth/Qwen3-4B-Instruct-2507-GGUF/resolve/main/Qwen3-4B-Instruct-2507-Q4_K_M.gguf",
    "https://hf-mirror.com/unsloth/Qwen3-4B-Instruct-2507-GGUF/resolve/main/Qwen3-4B-Instruct-2507-Q4_K_M.gguf",
]
LLM_MODEL_SIZE = 2497280256  # 约 2.33 GiB（以服务器 Content-Length 为准）

DEFAULTS = {
    "language": "auto",               # auto/en/ja/ko/ru 手动锁定
    "asr_model": "large-v3-turbo",    # 实时识别模型 id
    "file_asr_model": FILE_MODEL_FOLLOW,  # 电影文件识别模型 id / follow
    "asr_model_path": "",             # 自定义 ggml .bin 路径
    "translate_mode": "ollama",       # ollama/bundled/custom_gguf/local_api/online
    "ollama_url": "http://localhost:11434",
    "ollama_model": "",               # 空 = 自动选第一个检测到的
    "custom_gguf_path": "",
    "local_api_url": "http://localhost:1234/v1",
    "local_api_model": "",
    "audio_device": "",               # 空=跟随系统默认输出（插耳机自动切换）；否则为设备名
    # 字幕外观（v0.4）：字体/字号/粗体/文字色/描边色/描边粗细/背景色/背景不透明度
    "font_family": "Microsoft YaHei",
    "font_size": 32,
    "font_bold": True,
    "text_color": "#ffffff",
    "outline_color": "#000000",
    "outline_width": 3,
    "bg_color": "#000000",
    "bg_opacity": 0.55,
    "frame_color": "#444444",    # 字幕框边框颜色（v0.7）
    "show_original": True,       # 旧版开关兼容保留
    "original_mode": "auto",     # 原文对照：auto自动/always始终/never不显示
    "swap_line_sizes": False,    # 原文大字/中文小字
    "auto_scale_font": True,     # 字体随字幕框大小自动缩放
    # 字幕框位置/大小（v0.7 拖边缩放后保存，0=用默认位置大小）
    "overlay_x": 0, "overlay_y": 0, "overlay_w": 0, "overlay_h": 0,
    "overlay_base_w": 0, "overlay_base_h": 0,  # 自动缩放的基准框大小
    # 延迟优化（v0.8）
    "streaming_subtitles": True,  # 边说边出临时字幕，整句定稿后替换
    "vad_silence_s": 0.35,        # 停顿多久判定一句话说完（秒，越小越快切句）
    "fast_context": True,         # 快速翻译：只带前1句上下文（关=前3句，质量略好但慢）
    # 字幕保存（v0.8）：auto自动保存/ask每次询问/off不保存
    "save_mode": "ask",
    "save_dir": "",               # 空=文档/实时字幕
    "pause_link_subtitles": True,  # v1.1 暂停时同步暂停字幕生成（默认开）
    "short_sentence_mode": True,   # v1.1 短句模式：短句频繁出（默认开）
    "chunk_max_s": 4.0,            # 短句模式每句最长语音秒数（2-8）
    # v1.4.0 单应用采集：system=全系统回环（默认）/ process=只抓某应用
    "audio_source_mode": "system",
    "audio_process": "",           # 目标应用 exe 名（如 potplayer.exe）
    "semantic_commit": True,       # v1.4.0 语义定稿：句末稳定即定稿不等静音
    "ja_furigana": False,          # v1.4.0 日语原文振假名标注（默认关）
}


def load():
    cfg = dict(DEFAULTS)
    raw = {}
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            raw = json.load(f)
        cfg.update(raw)
    except Exception:
        pass
    # 旧版迁移：以前只填了自定义路径的，自动切到「自定义模型文件」
    if "asr_model" not in raw and (cfg.get("asr_model_path") or "").strip():
        cfg["asr_model"] = "custom"
    if cfg.get("asr_model") not in ASR_MODEL_BY_ID:
        cfg["asr_model"] = "large-v3-turbo"
    if cfg.get("file_asr_model") not in ASR_MODEL_BY_ID and \
            cfg.get("file_asr_model") != FILE_MODEL_FOLLOW:
        cfg["file_asr_model"] = FILE_MODEL_FOLLOW
    if cfg.get("save_mode") not in ("auto", "ask", "off"):
        cfg["save_mode"] = "ask"
    try:
        cfg["vad_silence_s"] = min(0.8, max(0.2, float(cfg["vad_silence_s"])))
    except Exception:
        cfg["vad_silence_s"] = 0.35
    try:
        cfg["chunk_max_s"] = min(8.0, max(2.0, float(cfg["chunk_max_s"])))
    except Exception:
        cfg["chunk_max_s"] = 4.0
    if cfg.get("audio_source_mode") not in ("system", "process"):
        cfg["audio_source_mode"] = "system"
    cfg["semantic_commit"] = bool(cfg.get("semantic_commit", True))
    cfg["ja_furigana"] = bool(cfg.get("ja_furigana", False))
    return cfg


def save(cfg):
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_PATH)


def file_ok(path, min_bytes=10 * 1024 * 1024):
    try:
        return os.path.isfile(path) and os.path.getsize(path) >= min_bytes
    except Exception:
        return False


def model_downloaded(spec, cfg=None):
    """模型文件是否齐全。custom 看用户路径。"""
    if spec["id"] == "custom":
        p = ((cfg or {}).get("asr_model_path") or "").strip()
        return file_ok(p)
    # tokens.txt 很小，不能用 10MB 门槛
    return all(os.path.isfile(f) and os.path.getsize(f) > 1024
               for f in spec["files"]) and file_ok(spec["files"][0])


def model_disk_size(spec):
    total = 0
    for f in spec["files"]:
        for p in (f, f + ".part"):
            try:
                total += os.path.getsize(p)
            except Exception:
                pass
    return total


def delete_model(spec):
    """删除已下载模型文件（含未下完的 .part），返回释放字节数。"""
    if spec["id"] == "custom":
        raise ValueError("自定义模型文件不在软件目录内，不代删")
    freed = 0
    for f in spec["files"]:
        for p in (f, f + ".part"):
            try:
                freed += os.path.getsize(p)
                os.remove(p)
            except Exception:
                pass
    return freed


def resolve_asr(cfg, mode="realtime"):
    """返回 (spec副本含path, 警告或None)。mode=realtime/file。

    spec["path"] = whisper .bin 路径或 SenseVoice 模型目录。
    自定义路径失效回退 large-v3-turbo 并警告，不崩溃。
    """
    model_id = cfg.get("asr_model", "large-v3-turbo")
    if mode == "file" and cfg.get("file_asr_model") != FILE_MODEL_FOLLOW:
        model_id = cfg.get("file_asr_model")
    spec = dict(ASR_MODEL_BY_ID.get(model_id) or ASR_MODEL_BY_ID["large-v3-turbo"])
    warn = None
    if spec["id"] == "custom":
        custom = (cfg.get("asr_model_path") or "").strip()
        if file_ok(custom):
            spec["path"] = custom
            return spec, None
        warn = f"自定义识别模型不存在或太小：{custom}，已回退 large-v3-turbo"
        spec = dict(ASR_MODEL_BY_ID["large-v3-turbo"])
    spec["path"] = (os.path.dirname(spec["files"][0])
                    if spec["engine"] in ("sensevoice", "funasr_nano", "parakeet")
                    else spec["files"][0])
    return spec, warn


def resolve_asr_model(cfg):
    """兼容旧接口：返回 (实时模型路径, 警告)。"""
    spec, warn = resolve_asr(cfg, "realtime")
    return spec["path"], warn


def language_warning(model_id, language):
    """所选模型不支持所选语言时返回警告文本，否则 None。"""
    spec = ASR_MODEL_BY_ID.get(model_id)
    if not spec or not language or language == "auto":
        return None
    if language not in spec["languages"]:
        names = {"ru": "俄语", "en": "英语", "ja": "日语", "ko": "韩语"}
        hint = {"ru": "请换 Parakeet 或 Whisper（large-v3-turbo）",
                "ko": "请换 SenseVoice-Small 或 Whisper",
                "ja": "请换 SenseVoice-Small / Fun-ASR-Nano 或 Whisper",
                "en": "请换 SenseVoice-Small / Parakeet 或 Whisper"}.get(
                    language, "请换 Whisper 模型")
        return (f"⚠ {spec['label'].split('—')[0]} 不支持"
                f"{names.get(language, language)}，{hint}")
    return None


def resolve_llm_model(cfg):
    custom = (cfg.get("custom_gguf_path") or "").strip()
    if cfg.get("translate_mode") == "custom_gguf":
        if custom and file_ok(custom):
            return custom, None
        return DEFAULT_LLM_MODEL, f"自定义翻译模型不存在或太小：{custom}，已回退内置 Qwen3-4B"
    return DEFAULT_LLM_MODEL, None


def fmt_size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}TB"

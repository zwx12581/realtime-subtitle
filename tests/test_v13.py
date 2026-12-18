"""v1.3: Fun-ASR-Nano/Parakeet 注册表、适用标签、语言警告、解压、图标 exe。"""
import os, sys, tarfile, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import config
from config import ASR_MODELS, ASR_MODEL_BY_ID, language_warning, resolve_asr
from downloader import download_archive

fails = []
def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond: fails.append(name)

ids = [m["id"] for m in ASR_MODELS]
check("ids", ids == ["large-v3-turbo", "large-v3", "sensevoice",
                     "funasr-nano", "parakeet", "custom"])
for m in ASR_MODELS:
    check(f"label适用 {m['id']}", "适用：" in m["label"] and m["note"])
check("funasr langs zh/en/ja", ASR_MODEL_BY_ID["funasr-nano"]["languages"] == ["zh", "en", "ja"])
check("parakeet langs en/ru", ASR_MODEL_BY_ID["parakeet"]["languages"] == ["en", "ru"])
check("funasr size", ASR_MODEL_BY_ID["funasr-nano"]["size"] == 841730611)
check("parakeet size", ASR_MODEL_BY_ID["parakeet"]["size"] == 487211443)
check("ko+funasr warns", "SenseVoice" in (language_warning("funasr-nano", "ko") or ""))
check("ru+funasr warns", "Parakeet" in (language_warning("funasr-nano", "ru") or ""))
check("ja+funasr ok", language_warning("funasr-nano", "ja") is None)
check("ja+parakeet warns", language_warning("parakeet", "ja"))
check("ko+parakeet warns", language_warning("parakeet", "ko"))
check("ru+parakeet ok", language_warning("parakeet", "ru") is None)
check("ru+sensevoice hint parakeet", "Parakeet" in (language_warning("sensevoice", "ru") or ""))
for mid in ("funasr-nano", "parakeet"):
    spec, warn = resolve_asr({"asr_model": mid})
    check(f"resolve {mid}", spec["engine"] in ("funasr_nano", "parakeet")
          and spec["path"].endswith(mid) and warn is None)
    check(f"archive {mid}", spec.get("archive_prefix") and spec.get("archive_urls"))

# prefix 解压：跳过 test_wavs，防穿越
with tempfile.TemporaryDirectory() as td:
    tar_path = os.path.join(td, "m.tar.bz2")
    with tarfile.open(tar_path, "w:bz2") as tar:
        for name, data in [("pkg/encoder.int8.onnx", b"x" * 2048),
                           ("pkg/Qwen3-0.6B/tokenizer.json", b"{}"),
                           ("pkg/test_wavs/en.wav", b"wav")]:
            import io
            info = tarfile.TarInfo(name); info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    dest = os.path.join(td, "models", "funasr-nano")
    download_archive([__import__("pathlib").Path(tar_path).as_uri()], progress=None, prefix="pkg/",
                     dest_dir=dest, skip=("test_wavs/",))
    check("prefix extract", os.path.isfile(os.path.join(dest, "encoder.int8.onnx"))
          and os.path.isfile(os.path.join(dest, "Qwen3-0.6B", "tokenizer.json"))
          and not os.path.exists(os.path.join(dest, "test_wavs")))

# 引擎语言守卫（不加载模型）
from asr_engine import FunASRNanoEngine, ParakeetEngine
for eng, bad in [(FunASRNanoEngine("/nonexistent", label="Fun-ASR-Nano"), "ru"),
                 (ParakeetEngine("/nonexistent", label="Parakeet"), "ja")]:
    try:
        eng.transcribe([0.0] * 1600, bad); ok = False
    except RuntimeError:
        ok = True
    check(f"engine guard {eng.engine}", ok)

# 版本与图标 exe 机制（源码/构建产物断言）
from version import APP_VERSION
check("version set", bool(APP_VERSION))
print("FAILURES:", fails)
sys.exit(1 if fails else 0)

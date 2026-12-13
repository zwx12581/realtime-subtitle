"""v0.5 识别模型选择单测：注册表/解析/俄语警告/删除/迁移/SenseVoice 实测。"""
import json, os, sys, tempfile

APP = os.path.join(os.path.dirname(__file__), "..", "app")
sys.path.insert(0, APP)
sys.path.insert(0, "/tmp/sherpa-py")  # Linux 实测用（Windows 打包内置）

import config as cfgmod
from config import (ASR_MODELS, ASR_MODEL_BY_ID, resolve_asr,
                    language_warning, model_downloaded, delete_model)

passed = []
def check(name, cond):
    assert cond, name
    passed.append(name)

# 注册表：四个模型都有大小+适用场景说明（界面与文档共用）
check("four models", [m["id"] for m in ASR_MODELS] ==
      ["large-v3-turbo", "large-v3", "sensevoice", "funasr-nano", "parakeet", "custom"])
for m in ASR_MODELS:
    check(f"{m['id']} note", len(m["note"]) > 5)
    check(f"{m['id']} label has size or custom",
          "GB" in m["label"] or "MB" in m["label"] or m["id"] == "custom")
check("turbo note realtime", "实时" in ASR_MODEL_BY_ID["large-v3-turbo"]["note"])
check("large-v3 note movie", "电影" in ASR_MODEL_BY_ID["large-v3"]["note"])
check("sensevoice note no-ru", "不支持俄语" in ASR_MODEL_BY_ID["sensevoice"]["note"])
check("sizes", ASR_MODEL_BY_ID["large-v3"]["size"] > 3_000_000_000
      and ASR_MODEL_BY_ID["sensevoice"]["size"] < 200_000_000)

base = dict(cfgmod.DEFAULTS)
spec, warn = resolve_asr(base, "realtime")
check("default turbo", spec["id"] == "large-v3-turbo" and warn is None
      and spec["path"].endswith("ggml-large-v3-turbo.bin"))
spec, _ = resolve_asr(base, "file")
check("file follows realtime", spec["id"] == "large-v3-turbo")
cfg = dict(base, file_asr_model="large-v3")
spec, _ = resolve_asr(cfg, "file")
check("file large-v3 separate", spec["id"] == "large-v3"
      and spec["path"].endswith("ggml-large-v3.bin"))
spec, _ = resolve_asr(cfg, "realtime")
check("realtime unaffected", spec["id"] == "large-v3-turbo")
cfg = dict(base, asr_model="sensevoice")
spec, _ = resolve_asr(cfg, "realtime")
check("sensevoice dir path", spec["engine"] == "sensevoice"
      and spec["path"].endswith("sensevoice"))

# 自定义失效回退
cfg = dict(base, asr_model="custom", asr_model_path="/nonexistent/x.bin")
spec, warn = resolve_asr(cfg, "realtime")
check("custom fallback", spec["id"] == "large-v3-turbo" and warn)
with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as f:
    f.write(b"\0" * (11 * 1024 * 1024)); custom_path = f.name
cfg = dict(base, asr_model="custom", asr_model_path=custom_path)
spec, warn = resolve_asr(cfg, "realtime")
check("custom ok", spec["id"] == "custom" and spec["path"] == custom_path)
os.remove(custom_path)

# 俄语警告
check("ru+sensevoice warns", language_warning("sensevoice", "ru"))
check("ja+sensevoice ok", language_warning("sensevoice", "ja") is None)
check("ru+turbo ok", language_warning("large-v3-turbo", "ru") is None)
check("auto ok", language_warning("sensevoice", "auto") is None)

# 删除模型（假 spec 指向临时文件）
with tempfile.TemporaryDirectory() as d:
    f1 = os.path.join(d, "m.bin")
    open(f1, "wb").write(b"x" * 1000)
    open(f1 + ".part", "wb").write(b"x" * 500)
    fake = {"id": "large-v3", "files": [f1]}
    freed = delete_model(fake)
    check("delete frees", freed == 1500 and not os.path.exists(f1))
try:
    delete_model(ASR_MODEL_BY_ID["custom"])
    check("custom delete refused", False)
except ValueError:
    check("custom delete refused", True)

# 旧配置迁移：只有自定义路径 -> custom
with tempfile.TemporaryDirectory() as d:
    old = cfgmod.CONFIG_PATH
    cfgmod.CONFIG_PATH = os.path.join(d, "config.json")
    json.dump({"asr_model_path": "D:/models/my.bin"}, open(cfgmod.CONFIG_PATH, "w"))
    cfg = cfgmod.load()
    check("migration custom", cfg["asr_model"] == "custom"
          and cfg["file_asr_model"] == "follow")
    json.dump({"asr_model": "bogus"}, open(cfgmod.CONFIG_PATH, "w"))
    check("bogus id fallback", cfgmod.load()["asr_model"] == "large-v3-turbo")
    cfgmod.CONFIG_PATH = old

# SenseVoice 真模型实测（Linux sherpa-onnx + 官方模型包解压件）
sv_dir = "/tmp/sensevoice/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"
if os.path.exists(os.path.join(sv_dir, "model.int8.onnx")):
    import time, wave
    import numpy as np
    from asr_engine import SenseVoiceEngine, transcribe_file_sensevoice
    eng = SenseVoiceEngine(sv_dir)
    for lang in ("en", "ja", "ko"):
        with wave.open(os.path.join(sv_dir, "test_wavs", f"{lang}.wav")) as w:
            audio = np.frombuffer(w.readframes(w.getnframes()),
                                  dtype=np.int16).astype(np.float32) / 32768
        t0 = time.time()
        text, got = eng.transcribe(audio)
        print(f"  sensevoice {lang}: {time.time()-t0:.2f}s [{got}] {text}")
        check(f"sensevoice {lang}", len(text) > 3 and got == lang)
    try:
        eng.transcribe(np.zeros(16000, dtype=np.float32), language="ru")
        check("sensevoice ru refused", False)
    except RuntimeError:
        check("sensevoice ru refused", True)
    segs, lang = transcribe_file_sensevoice(
        sv_dir, os.path.join(sv_dir, "test_wavs", "ja.wav"))
    print(f"  sensevoice file ja: {segs}")
    check("sensevoice file segs", segs and lang == "ja"
          and segs[0][1] > segs[0][0])
else:
    print("  (skip sensevoice real-model test: model not in /tmp)")

print(f"ALL {len(passed)} CHECKS PASSED")

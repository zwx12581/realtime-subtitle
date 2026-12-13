"""Transcribe 4 samples with faster-whisper small CPU int8; translate via MyMemory free API."""
import json, time, urllib.parse, urllib.request, subprocess, numpy as np
from faster_whisper import WhisperModel

meta = json.load(open("tests/samples.json"))
t0 = time.time()
model = WhisperModel("small", device="cpu", compute_type="int8")
print(f"model load (incl download): {time.time()-t0:.1f}s")

def translate(text, src):
    q = urllib.parse.quote(text)
    url = f"https://api.mymemory.translated.net/get?q={q}&langpair={src}|zh-CN"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    d = json.load(urllib.request.urlopen(req, timeout=30))
    return d["responseData"]["translatedText"]

results = []
for m in meta:
    t0 = time.time()
    raw = subprocess.check_output(["ffmpeg","-v","error","-i",m["file"],"-ar","16000","-ac","1","-f","f32le","-"])
    audio = np.frombuffer(raw, dtype=np.float32)
    segments, info = model.transcribe(audio, beam_size=5, vad_filter=True)
    text = "".join(s.text for s in segments).strip()
    asr_s = time.time() - t0
    t0 = time.time()
    try:
        zh = translate(text, m["lang"])
    except Exception as e:
        zh = f"[translate failed: {e}]"
    tr_s = time.time() - t0
    r = {**m, "detected": info.language, "lang_prob": round(info.language_probability, 3),
         "transcript": text, "zh": zh, "asr_seconds": round(asr_s, 2), "translate_seconds": round(tr_s, 2)}
    results.append(r)
    print(json.dumps(r, ensure_ascii=False))
json.dump(results, open("tests/results.json", "w"), ensure_ascii=False, indent=2)

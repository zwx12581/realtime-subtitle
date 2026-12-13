"""Realtime-config timing: greedy beam=1, warm model, per-sample latency."""
import json, time, subprocess
import numpy as np
from faster_whisper import WhisperModel
meta = json.load(open("tests/samples.json"))
model = WhisperModel("small", device="cpu", compute_type="int8", cpu_threads=4)
for m in meta:
    raw = subprocess.check_output(["ffmpeg","-v","error","-i",m["file"],"-ar","16000","-ac","1","-f","f32le","-"])
    audio = np.frombuffer(raw, dtype=np.float32)
    dur = len(audio)/16000
    for beam in (1, 5):
        t0=time.time()
        segs, info = model.transcribe(audio, beam_size=beam, vad_filter=True)
        text = "".join(s.text for s in segs).strip()
        dt = time.time()-t0
        print(f"{m['lang']} beam={beam} audio={dur:.1f}s asr={dt:.1f}s RTF={dt/dur:.2f} text={text}")

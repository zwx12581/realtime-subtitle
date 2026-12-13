import sys, os, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'app'))
import numpy as np
from realtime import RealtimeSession, is_duplicate_cue, SAMPLE_RATE

class FakeASR:
    def transcribe(self, audio, language=None):
        return "こんにちは世界", "ja"
class FakeTr:
    def reset_context(self): pass
    def translate(self, text, lang, context_limit=None, record_history=True):
        return "你好世界"
class FakeOverlay:
    def __init__(self): self.shown=[]; self.cleared=0
    def show(self, zh, src="", src_lang=None, interim=False):
        self.shown.append((zh, interim))
    def clear_queue(self): self.cleared+=1

def make():
    ov=FakeOverlay(); logs=[]
    s=RealtimeSession(FakeASR(), FakeTr(), ov, diag=logs.append)
    s.t0=time.time()-100
    return s, ov, logs

# 1 interim admission: queue busy -> dropped
s,ov,logs=make()
s.asr_jobs.put((0,999,{"partial":False}))
assert s._enqueue(np.zeros(SAMPLE_RATE,dtype=np.float32), 5, partial=True) is False
assert s.dropped_interim==1
print("interim admission drop ok")

# 2 dedupe containment + 60s window
recent=[(10.0,"今日は良い天気ですね","今天天气真好啊")]
assert is_duplicate_cue("今日は良い天気ですね、はい","今天天气真好啊是的",recent,50.0)
assert not is_duplicate_cue("全然違う台詞です","完全不同的台词",recent,50.0)
print("dedupe containment ok")

# 3 stale final skipped when behind + queue nonempty; log breakdown
s,ov,logs=make()
import threading
t=threading.Thread(target=s._asr_worker,daemon=True); t.start()
old=np.zeros(SAMPLE_RATE,dtype=np.float32)
s._enqueue(old, 1, partial=False)
# make it stale: patch queued job end_wall
items=list(s.asr_jobs.queue)
for _,_,job in items:
    if job: job["end_wall"]=time.time()-20
s._enqueue(old, 2, partial=False)  # newer behind -> stale skipped, new processed
time.sleep(1.5)
assert s.dropped_stale_final>=1, s.dropped_stale_final
assert any("过期定稿跳过" in l for l in logs), logs
print("stale final drop + log ok")

# 4 out-of-order final never redisplayed + clear queue on seek
s,ov,logs=make()
s._max_shown_seg=10
s.tr_jobs.put({"partial":False,"seg_id":3,"text":"古い台詞です","lang":"ja",
               "start_s":0,"end_s":2,"dur":2,"end_wall":time.time(),
               "asr_ms":100,"tr_enqueue_wall":time.time()})
t=threading.Thread(target=s._tr_worker,daemon=True); t.start()
time.sleep(1.0)
assert ov.shown==[], ov.shown
s._on_sync_event("seek", 600.0, "test", time.time())
assert ov.cleared>=1
print("out-of-order guard + seek clear ok")
print("ALL v1.3.2 TESTS PASS")

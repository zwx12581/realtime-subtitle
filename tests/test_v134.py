import sys, os, tempfile, csv, time, threading
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'app'))
from latency_report import LatencyRecorder

tmp = tempfile.mkdtemp()
rec = LatencyRecorder(path=os.path.join(tmp, 'r.json'))
rec.record(asr_model='funasr-nano',
           translation='ollama:huihui_ai/hunyuan-mt-abliterated:7b-chimera',
           language='ja', chunk_s=2.0, queue_ms=0, asr_ms=171,
           translation_ms=2105, total_lag_s=2.4,
           original_text='明日の朝までにこの町を出なければ',
           translated_text='天亮前必须离开这座城市')
rec.record(asr_model='sensevoice',
           translation='ollama:huihui_ai/hunyuan-mt-abliterated:7b-chimera',
           language='ja', chunk_s=4.0, queue_ms=832, asr_ms=48,
           translation_ms=2177, total_lag_s=3.08,
           original_text='彼らに見つかってしまう',
           translated_text='不然会被他们找到')
rec.records.append({'timestamp': '2026-12-13 03:00:00',
                    'asr_model': 'sensevoice', 'translation': 'ollama:qwen3:4b',
                    'language': 'ja', 'chunk_s': 4.0, 'queue_ms': 0,
                    'asr_ms': 47, 'translation_ms': 10582,
                    'total_lag_s': 133.0, 'queue_depth': 14})
txt, csvp = rec.export(os.path.join(tmp, 'out'), app_version='1.3.4')
text = open(txt, encoding='utf-8').read()
for needle in ('原文 / 译文对照', '【配置1】', '【配置2】',
               '原文：明日の朝までにこの町を出なければ',
               '译文：天亮前必须离开这座城市',
               '原文：彼らに見つかってしまう', '译文：不然会被他们找到',
               '（旧记录无文本）'):
    assert needle in text, needle
rows = list(csv.DictReader(open(csvp, encoding='utf-8-sig')))
assert rows[0]['original_text'] == '明日の朝までにこの町を出なければ'
assert rows[0]['translated_text'] == '天亮前必须离开这座城市'
assert rows[2]['original_text'] == ''
print('text record/export ok')

from realtime import RealtimeSession
shown = []
class FakeASR:
    def transcribe(self, audio, language=None):
        time.sleep(0.3); return 'こんにちは', 'ja'
class FakeTr:
    active_mode = 'ollama'; ollama_model = 'qwen3:4b'
    def reset_context(self): pass
    def translate(self, text, lang, context_limit=None, record_history=True):
        time.sleep(0.3); return '你好'
class FakeOverlay:
    def show(self, zh, src='', src_lang=None, interim=False):
        shown.append(zh)
rec2 = LatencyRecorder(path=os.path.join(tmp, 'r2.json'))
s = RealtimeSession(FakeASR(), FakeTr(), FakeOverlay(),
                    latency_recorder=rec2, asr_model_label='sensevoice',
                    translation_cfg={'translate_mode': 'ollama'})
s.t0 = time.time()
for target in (s._asr_worker, s._tr_worker):
    threading.Thread(target=target, daemon=True).start()
import numpy as np
for i in range(5):
    s._on_segment(np.zeros(16000, dtype=np.float32), i + 1)
time.sleep(0.1)
s.stop()
assert s.asr_jobs.qsize() <= 1 and s.tr_jobs.qsize() == 0, \
    (s.asr_jobs.qsize(), s.tr_jobs.qsize())
time.sleep(1.2)
assert shown == [], shown
assert rec2.count() == 0
assert s._enqueue(np.zeros(1600, dtype=np.float32), 99, False) is False
print('stop clears queue ok')

import translator as trmod
captured = {}
def fake_http(url, payload, timeout=120):
    captured['url'] = url; captured['payload'] = payload
    return {'message': {'content': '你好'}}
orig = trmod._http_json
trmod._http_json = fake_http
try:
    t = trmod.Translator({'translate_mode': 'ollama',
                          'ollama_url': 'http://localhost:11434',
                          'ollama_model': 'qwen3:4b'})
    t.ollama_model = 'qwen3:4b'
    out = t._ollama('こんにちは', 'ja')
    assert out == '你好'
    p = captured['payload']
    assert p['think'] is False, p
    assert p['messages'][-1]['content'].rstrip().endswith('/no_think'), p
    t.ollama_model = 'huihui_ai/hunyuan-mt-abliterated:7b-chimera'
    t._ollama('こんにちは', 'ja')
    p2 = captured['payload']
    assert 'think' not in p2
    assert '/no_think' not in p2['messages'][-1]['content']
finally:
    trmod._http_json = orig
print('qwen payload ok')
print('ALL v1.3.4 TESTS PASSED')

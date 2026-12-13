import sys, os, tempfile, csv, time, threading
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'app'))
from latency_report import (LatencyRecorder, group_records, metric_stats,
                            percentile, render_report_text,
                            translation_label)

tmp = tempfile.mkdtemp()
path = os.path.join(tmp, 'latency_records.json')
rec = LatencyRecorder(path=path)
# config A: sensevoice + hunyuan, 10 cues translation 2000..2900
for i in range(10):
    rec.record(asr_model='sensevoice',
               translation='ollama:huihui_ai/hunyuan-mt-abliterated:7b-chimera',
               language='ja', chunk_s=2.0, queue_ms=0, asr_ms=30,
               translation_ms=2000 + i * 100, total_lag_s=2.2,
               queue_asr=0, queue_tr=0, dropped_interim=i,
               timestamp=f'2026-12-13 03:2{i}:00')
# config B: sensevoice + translategemma:4b, 5 cues
for i in range(5):
    rec.record(asr_model='sensevoice',
               translation='ollama:translategemma:4b', language='ja',
               chunk_s=4.0, queue_ms=1300, asr_ms=45,
               translation_ms=2500, total_lag_s=3.9,
               queue_asr=0, queue_tr=1, dropped_interim=20)
assert rec.count() == 15
n, g = rec.summary(); assert (n, g) == (15, 2), (n, g)
print('record+summary ok')

# grouping + stats: median/p90/max
groups = group_records(rec.records)
assert groups[0]['asr_model'] == 'sensevoice'
med, p90, mx = groups[0]['stats']['translation_ms']
assert med == 2450 and p90 == 2800 and mx == 2900, (med, p90, mx)
assert groups[1]['stats']['queue_ms'] == (1300.0, 1300.0, 1300.0)
assert groups[0]['dropped_interim_max'] == 9
assert percentile([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 90) == 9
assert metric_stats([]) == (None, None, None)
print('grouping/stats ok')

# persistence across sessions + clear
rec2 = LatencyRecorder(path=path)
assert rec2.count() == 15
print('persistence ok')

# export txt+csv
out = os.path.join(tmp, 'export')
txt, csvp = rec.export(out, app_version='1.3.3')
assert os.path.basename(txt).startswith('延迟报告-') and txt.endswith('.txt')
assert csvp.endswith('.csv') and os.path.exists(txt) and os.path.exists(csvp)
text = open(txt, encoding='utf-8').read()
for needle in ('配置1', '配置2', 'sensevoice', 'translategemma:4b',
               '中位数', 'p90', '逐句明细', '切句2.0秒', '翻译2000ms'):
    assert needle in text, needle
rows = list(csv.DictReader(open(csvp, encoding='utf-8-sig')))
assert len(rows) == 15 and rows[0]['asr_model'] == 'sensevoice'
assert rows[0]['queue_depth'] == '0' and rows[-1]['queue_depth'] == '1'
print('export ok')

# empty export still works; clear
rec.clear(); assert rec.count() == 0
assert LatencyRecorder(path=path).count() == 0
txt2, _ = rec.export(out)
assert '暂无记录' in open(txt2, encoding='utf-8').read()
print('clear+empty export ok')

# translation label: active_mode fallback wins
class FakeTr:
    active_mode = 'ollama'; ollama_model = 'qwen3:4b'
assert translation_label({'translate_mode': 'bundled'}, FakeTr()) == 'ollama:qwen3:4b'
assert translation_label({'translate_mode': 'bundled'}) == 'bundled:Qwen3-4B'
assert translation_label({'translate_mode': 'ollama', 'ollama_model': 'x:7b'}) == 'ollama:x:7b'
print('translation label ok')

# realtime integration: final cue recorded with config labels
import numpy as np
from realtime import RealtimeSession
class FakeASR:
    def transcribe(self, audio, language=None): return 'こんにちは世界です', 'ja'
class FakeTr2:
    active_mode = 'ollama'; ollama_model = 'huihui_ai/hunyuan-mt-abliterated:7b-chimera'
    def reset_context(self): pass
    def translate(self, text, lang, context_limit=None, record_history=True):
        return '你好世界啊'
class FakeOverlay:
    def show(self, zh, src='', src_lang=None, interim=False): pass
rec3 = LatencyRecorder(path=os.path.join(tmp, 'r3.json'))
s = RealtimeSession(FakeASR(), FakeTr2(), FakeOverlay(),
                    latency_recorder=rec3, asr_model_label='sensevoice',
                    translation_cfg={'translate_mode': 'ollama'})
s.t0 = time.time() - 10
t = threading.Thread(target=s._tr_worker, daemon=True); t.start()
s.tr_jobs.put({'partial': False, 'seg_id': 1, 'text': 'こんにちは世界です',
               'lang': 'ja', 'start_s': 0, 'end_s': 2, 'dur': 2.0,
               'end_wall': time.time(), 'asr_ms': 29,
               'asr_queue_wait_ms': 0, 'tr_enqueue_wall': time.time()})
time.sleep(1.0)
assert rec3.count() == 1, rec3.records
r = rec3.records[0]
assert r['asr_model'] == 'sensevoice' and 'hunyuan' in r['translation']
assert r['language'] == 'ja' and r['chunk_s'] == 2.0 and r['asr_ms'] == 29
print('realtime integration ok')
print('ALL v1.3.3 TESTS PASSED')

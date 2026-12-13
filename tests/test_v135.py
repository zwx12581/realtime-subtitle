import sys, os, tempfile, csv, time, threading
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'app'))
import numpy as np
from latency_report import LatencyRecorder, group_records

tmp = tempfile.mkdtemp()
rec = LatencyRecorder(path=os.path.join(tmp, 'r.json'))
base = dict(asr_model='funasr-nano', translation='ollama:chimera',
            language='ja', chunk_s=2.0, queue_ms=0, asr_ms=171,
            translation_ms=2105, total_lag_s=2.4)
rec.record(**base, original_text='行くぞ', translated_text='走吧',
           displayed=True)
rec.record(**base, original_text='行くぞ', translated_text='走吧',
           displayed=True, repeat_count=1)
rec.record(**base, original_text='待て', translated_text='等等',
           displayed=False, not_displayed_reason='deduped')
rec.record(**base, original_text='何だ', translated_text='',
           displayed=False, not_displayed_reason='empty-translation')
rec.record(**base, original_text='', translated_text='',
           displayed=False, not_displayed_reason='stale-skipped',
           translation_empty=False)
# 旧记录无 displayed 字段：视为已显示
rec.records.append({'timestamp': '2026-12-13 03:00:00',
                    'asr_model': 'sensevoice', 'translation': 'ollama:x',
                    'language': 'ja', 'chunk_s': 4.0, 'queue_ms': 0,
                    'asr_ms': 47, 'translation_ms': 2000,
                    'total_lag_s': 3.0, 'queue_depth': 1})
g = group_records(rec.records)
d = g[0]['display']
assert d['total'] == 5 and d['displayed'] == 2, d
assert abs(d['rate'] - 0.4) < 1e-9
assert d['reasons'] == {'deduped': 1, 'empty-translation': 1,
                        'stale-skipped': 1}, d
assert d['repeats'] == 1 and d['empty_translations'] == 1, d
assert d['last_display_time'], d
assert g[1]['display']['displayed'] == 1  # 旧记录兼容
txt, csvp = rec.export(os.path.join(tmp, 'out'), app_version='1.3.5')
text = open(txt, encoding='utf-8').read()
for needle in ('显示验证：定稿5句 显示2句（40%）', 'deduped×1',
               'empty-translation×1', 'stale-skipped×1',
               '重复显示1次', '空翻译1句', '最后显示时间',
               '未显示:deduped', '已显示（重复第2次）'):
    assert needle in text, needle
rows = list(csv.DictReader(open(csvp, encoding='utf-8-sig')))
assert rows[0]['displayed'] == 'True' and rows[0]['display_timestamp']
assert rows[2]['displayed'] == 'False'
assert rows[2]['not_displayed_reason'] == 'deduped'
assert rows[3]['translation_empty'] == 'True'
assert rows[1]['repeat_count'] == '1'
print('display record/summary/export ok')

# ---- 流水线：显示 / 去重未显示 / 空翻译未显示 / 重复计数 ----
from realtime import RealtimeSession
shown = []
texts = iter(['明日の朝までに町を出る', '明日の朝までに町を出る', '何だこれは一体', '明日の朝までに町を出る'])
zhs = iter(['天亮前必须离开这座城市', '天亮前必须离开这座城市', '', '天亮前必须离开这座城市'])
class FakeASR:
    def transcribe(self, audio, language=None):
        return next(texts), 'ja'
class FakeTr:
    active_mode = 'ollama'; ollama_model = 'chimera'
    def reset_context(self): pass
    def translate(self, text, lang, context_limit=None, record_history=True):
        return next(zhs)
class FakeOverlay:
    def show(self, zh, src='', src_lang=None, interim=False):
        shown.append(zh)
rec2 = LatencyRecorder(path=os.path.join(tmp, 'r2.json'))
s = RealtimeSession(FakeASR(), FakeTr(), FakeOverlay(),
                    latency_recorder=rec2, asr_model_label='funasr-nano',
                    translation_cfg={'translate_mode': 'ollama'},
                    streaming=False)
s.t0 = time.time() - 200  # start_s 拉开，避开60秒去重窗测真重复
for target in (s._asr_worker, s._tr_worker):
    threading.Thread(target=target, daemon=True).start()
for i in range(4):
    if i == 3:
        s.t0 -= 120  # 第4句与第1句相隔>60秒：角色真重复，应放行并计重复
    s._on_segment(np.zeros(16000, dtype=np.float32), i + 1)
    time.sleep(0.15)
deadline = time.time() + 5
while rec2.count() < 4 and time.time() < deadline:
    time.sleep(0.05)
recs = rec2.records
assert len(recs) == 4, recs
assert [r['displayed'] for r in recs] == [True, False, False, True], recs
assert recs[1]['not_displayed_reason'] == 'deduped', recs[1]
assert recs[2]['not_displayed_reason'] == 'empty-translation', recs[2]
assert recs[2]['translation_empty'] is True
assert recs[3]['repeat_count'] == 1, recs[3]  # 同译文第二次真显示
assert shown == ['天亮前必须离开这座城市'] * 2, shown  # 空翻译不刷空白
assert s.last_display_at is not None  # 心跳
d2 = group_records(recs)[0]['display']
assert d2['displayed'] == 2 and d2['repeats'] == 1, d2
print('pipeline display verification ok')
print('ALL v1.3.5 TESTS PASSED')

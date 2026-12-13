import sys, os, tempfile, time, threading
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'app'))
import numpy as np
from asr_engine import clean_asr_text, is_silence_marker
from translator import strip_echo
from realtime import is_duplicate_cue, RealtimeSession
from latency_report import LatencyRecorder, group_records

# ---- 1) 静音/噪声标记过滤（报告实测：/sil 连刷、SenseVoice 纯句号）----
for marker in ('/sil', '<sil>', '[silence]', '(silence)', '[noise]',
               '<noise>', '[music]', '[laughter]', '<|nospeech|>',
               '<|HAPPY|>', '。', '！', '……', '、', '♪♪'):
    assert clean_asr_text(marker) == '', marker
    assert is_silence_marker(marker), marker
assert clean_asr_text('/sil 行くぞ') == '行くぞ'
assert clean_asr_text('行くぞ <|ja|>') == '行くぞ'
assert clean_asr_text('あああああ') == 'あああああ'  # 真喊叫不误杀
assert clean_asr_text('呜呜呜呜') == '呜呜呜呜'
print('silence marker filter ok')

# ---- 2) 译文回声句级剥离（报告原文例子）----
assert strip_echo(
    '就算是消费也好，只要在通关游戏时还活着就好了……'
    '无论什么样的伤都能痊愈，哪怕失去了手臂或腿也没关系。',
    [('x', '如果是消费的话，只要在通关游戏时还活着就好了……')]
) == '无论什么样的伤都能痊愈，哪怕失去了手臂或腿也没关系。'
assert strip_echo(
    '无论是什么样的伤，都能痊愈的。哪怕失去了手臂或腿也没关系。'
    '在街上啊……那是什么啊？',
    [('x', '无论什么样的伤都能痊愈，哪怕失去了手臂或腿也没关系。')]
) == '在街上啊……那是什么啊？'
assert strip_echo(
    '大阪队会把所有对手都解决掉的。雅子会帮你的。'
    '大阪队会把所有对手都解决掉的。至于最终的大反派……那可就由我来对付了。',
    [('x', '大阪队会把所有对手都解决掉的。'), ('y', '雅子会帮你的。')]
) == '至于最终的大反派……那可就由我来对付了。'
# 整段只有回声：保留一句交给下游按原文去重，不剥成空
assert strip_echo('走吧。', [('x', '走吧。')]) == '走吧。'
# 新句不误剥
assert strip_echo('太好了，西君。', [('x', '可以拿到特别奖励呢。')]) == '太好了，西君。'
# 注释幻觉剥离
assert '注' not in strip_echo('（注：此处省略。）走吧。', [])
print('echo strip ok')

# ---- 3) 去重只按原文：新原文译文含旧句也必须显示 ----
recent = [(100.0, '大阪チームが全部やっつけてくれるよ',
           '大阪队会把所有对手都解决掉的。')]
assert not is_duplicate_cue(
    'ラスボスは俺がいただく',
    '大阪队会把所有对手都解决掉的。至于最终的大反派由我来对付。',
    recent, 105.0)
assert is_duplicate_cue('大阪チームが全部やっつけてくれるよ',
                        '大阪队全解决了。', recent, 105.0)
assert not is_duplicate_cue('大阪チームが全部やっつけてくれるよ',
                            '大阪队全解决了。', recent, 200.0)  # 超窗真重复
assert not is_duplicate_cue('行くぞ', '走吧', [(100.0, '行くぞ', '走吧')],
                            105.0)  # 短句不误杀
print('dedupe by original ok')

# ---- 4) 流水线：/sil 与纯标点不显示不翻译，报告记 filtered-silence ----
shown, translated = [], []
texts = iter(['/sil', '。', 'ラスボスは俺がいただく'])
class FakeASR:
    def transcribe(self, audio, language=None):
        return next(texts), 'ja'
class FakeTr:
    active_mode = 'ollama'; ollama_model = 'chimera'
    def reset_context(self): pass
    def translate(self, text, lang, context_limit=None, record_history=True):
        translated.append(text)
        return '最终的大反派由我来对付。'
class FakeOverlay:
    def show(self, zh, src='', src_lang=None, interim=False):
        shown.append(zh)
tmp = tempfile.mkdtemp()
rec = LatencyRecorder(path=os.path.join(tmp, 'r.json'))
s = RealtimeSession(FakeASR(), FakeTr(), FakeOverlay(),
                    latency_recorder=rec, asr_model_label='funasr-nano',
                    translation_cfg={'translate_mode': 'ollama'},
                    streaming=False)
for target in (s._asr_worker, s._tr_worker):
    threading.Thread(target=target, daemon=True).start()
for i in range(3):
    s._on_segment(np.zeros(16000, dtype=np.float32), i + 1)
    time.sleep(0.15)
deadline = time.time() + 5
while rec.count() < 3 and time.time() < deadline:
    time.sleep(0.05)
recs = rec.records
assert len(recs) == 3, recs
assert [r['not_displayed_reason'] for r in recs] == \
    ['filtered-silence', 'filtered-silence', ''], recs
assert recs[2]['displayed'] is True
assert shown == ['最终的大反派由我来对付。'], shown
assert translated == ['ラスボスは俺がいただく'], translated
d = group_records(recs)[0]['display']
assert d['reasons'] == {'filtered-silence': 2}, d
print('pipeline silence filter ok')
print('ALL v1.3.6 TESTS PASSED')

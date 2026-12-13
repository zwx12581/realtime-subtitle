"""v1.3.7: SenseVoice 日/中文空格清洗。"""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from asr_engine import clean_asr_text
assert clean_asr_text("明日 の 朝 まで に この 街 を 出 なけれ ば", "ja") == "明日の朝までにこの街を出なければ"
assert clean_asr_text("你 好 世 界", "zh") == "你好世界"
assert clean_asr_text("hello world", "en") == "hello world"
assert clean_asr_text("해가 뜨 기 전 에", "ko") == "해가 뜨 기 전 에"  # 韩语保留空格
assert clean_asr_text("/sil", "ja") == ""
print("ALL v1.3.7 TESTS PASSED")

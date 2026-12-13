"""Generate EN/JA/KO/RU test speech via Google Translate TTS endpoint (free, synthetic clean speech)."""
import json, os, urllib.parse, urllib.request
SAMPLES = [
    ("en", "We need to leave this city before sunrise, or they will find us."),
    ("ja", "明日の朝までにこの町を出なければ、彼らに見つかってしまう。"),
    ("ko", "해가 뜨기 전에 이 도시를 떠나야 해요. 그렇지 않으면 그들이 우리를 찾을 거예요."),
    ("ru", "Мы должны покинуть этот город до рассвета, иначе они нас найдут."),
]
meta = []
for lang, text in SAMPLES:
    url = "https://translate.google.com/translate_tts?ie=UTF-8&client=tw-ob&tl=%s&q=%s" % (lang, urllib.parse.quote(text))
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    data = urllib.request.urlopen(req, timeout=30).read()
    out = f"tests/sample_{lang}.mp3"
    open(out, "wb").write(data)
    meta.append({"lang": lang, "text": text, "file": out, "source": "Google Translate TTS synthetic"})
    print(out, len(data))
json.dump(meta, open("tests/samples.json", "w"), ensure_ascii=False, indent=2)

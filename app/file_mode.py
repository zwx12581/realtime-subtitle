"""文件模式：电影 -> ffmpeg 抽音频 -> 识别（Whisper/SenseVoice）-> 上下文翻译 -> 双语 SRT。

识别模型由设置「电影文件识别模型」决定：推荐 large-v3 完整版（准确率最高），
也可跟随实时模型。SenseVoice 不支持俄语。
"""
import os, subprocess

from asr_engine import transcribe_file_srt, transcribe_file_sherpa
from config import APP_DIR, bundled_path


def _ffmpeg():
    p = bundled_path("ffmpeg.exe")
    return p if os.path.exists(p) else "ffmpeg"


def process_file(path, asr_spec, translator, language=None, progress=print):
    """asr_spec 为 config.resolve_asr 的 spec（含 engine/path/label）。"""
    if isinstance(asr_spec, str):  # 兼容旧调用：纯路径按 Whisper
        asr_spec = {"engine": "whisper", "path": asr_spec, "label": "Whisper"}
    wav_path = os.path.splitext(path)[0] + ".16k.wav"
    progress("抽取音频中…")
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = subprocess.CREATE_NO_WINDOW
    subprocess.run([_ffmpeg(), "-y", "-v", "error", "-i", path, "-vn",
                    "-ar", "16000", "-ac", "1", wav_path],
                   check=True, **kw)
    try:
        progress(f"识别中（{asr_spec['label']}，整部电影需要一些时间）…")
        if asr_spec["engine"] in ("sensevoice", "funasr_nano", "parakeet"):
            segs, lang = transcribe_file_sherpa(
                asr_spec, wav_path, language, progress=progress)
        else:
            segs, lang = transcribe_file_srt(asr_spec["path"], wav_path, language)
    finally:
        if os.path.exists(wav_path):
            os.remove(wav_path)
    progress(f"识别完成，语言 {lang}，共 {len(segs)} 句，翻译中…")
    translator.reset_context()
    out_path = os.path.splitext(path)[0] + ".zh.srt"
    with open(out_path, "w", encoding="utf-8") as f:
        for i, (start, end, text) in enumerate(segs, 1):
            zh = translator.translate(text, lang) if text else ""
            f.write(f"{i}\n{_ts(start)} --> {_ts(end)}\n{zh}\n{text}\n\n")
            if i % 20 == 0:
                progress(f"翻译中 {i}/{len(segs)}…")
    progress(f"字幕已生成: {out_path}")
    return out_path


def _ts(seconds):
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

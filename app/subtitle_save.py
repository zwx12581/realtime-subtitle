"""字幕保存（v0.8）：自动保存 / 每次询问 / 不保存 三档。

保存内容：双语 SRT（中文大字行 + 原文小字行，带时间轴）+ TXT 记录
（[时:分:秒] 原文 / 译文）。时间轴以本次实时字幕开始为 0 点。
- auto：开始时就建文件，每句定稿立即追加写入并 flush，崩溃/断电不丢。
- ask：先存内存，停止时由界面询问，确认后一次性写文件，放弃则丢弃。
- off：不保存，也不占内存攒句子。
文件名带日期时间：实时字幕-20261213-004500.srt / .txt。
"""
import os
from datetime import datetime

from timeline import MovieClock, merge_segments

SAVE_MODES = ("auto", "ask", "off")


def default_save_dir():
    docs = os.path.join(os.path.expanduser("~"), "Documents")
    return os.path.join(docs, "实时字幕")


def srt_time(seconds):
    seconds = max(0.0, float(seconds))
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def clock_time(seconds):
    seconds = max(0, int(seconds))
    return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


class SubtitleSaver:
    """一次实时会话的字幕保存器。只记定稿句，临时字幕不入档。"""

    def __init__(self, mode="ask", save_dir="", now=None):
        self.mode = mode if mode in SAVE_MODES else "ask"
        self.save_dir = (save_dir or "").strip() or default_save_dir()
        self.entries = []          # [(电影start, 电影end, src, zh, lang, 分段)]
        self.clock = MovieClock()  # 电影时间校准（v0.9）
        self.srt_path = None
        self.txt_path = None
        self._srt_f = None
        self._txt_f = None
        self._now = now or datetime.now
        self._finished = False

    # ---- 文件 ----
    def _open_files(self):
        os.makedirs(self.save_dir, exist_ok=True)
        stamp = self._now().strftime("%Y%m%d-%H%M%S")
        base = os.path.join(self.save_dir, f"实时字幕-{stamp}")
        n = 1
        while os.path.exists(base + ".srt") or os.path.exists(base + ".txt"):
            n += 1
            base = os.path.join(self.save_dir, f"实时字幕-{stamp}-{n}")
        self.srt_path = base + ".srt"
        self.txt_path = base + ".txt"
        self._srt_f = open(self.srt_path, "a", encoding="utf-8")
        self._txt_f = open(self.txt_path, "a", encoding="utf-8")
        return self.srt_path

    def _write_entry(self, idx, start, end, src, zh):
        if end <= start:
            end = start + 1.0
        lines = [str(idx), f"{srt_time(start)} --> {srt_time(end)}", zh]
        if src and src.strip() and src.strip() != zh.strip():
            lines.append(src)
        self._srt_f.write("\n".join(lines) + "\n\n")
        self._txt_f.write(f"[{clock_time(start)}] {src}\n"
                          f"[{clock_time(start)}] {zh}\n\n")
        self._srt_f.flush()
        self._txt_f.flush()
        try:
            os.fsync(self._srt_f.fileno())
            os.fsync(self._txt_f.fileno())
        except Exception:
            pass

    def _close_files(self):
        for f in (self._srt_f, self._txt_f):
            if f:
                try:
                    f.close()
                except Exception:
                    pass
        self._srt_f = self._txt_f = None

    # ---- 会话 ----
    def start(self):
        """auto 模式立即建文件（增量写）；ask/off 不建。返回文件路径或 None。"""
        if self.mode == "auto":
            return self._open_files()
        return None

    def add(self, start_s, end_s, src, zh, lang="", confidence=0.5):
        if self.mode == "off" or self._finished:
            return
        if not (zh or "").strip():
            return
        m_start, seg = self.clock.movie_time(float(start_s))
        m_end, _ = self.clock.movie_time(float(end_s))
        if m_end <= m_start:
            m_end = m_start + max(0.5, float(end_s) - float(start_s))
        entry = (m_start, m_end, src or "", zh, lang, seg, float(confidence))
        self.entries.append(entry)
        if self.mode == "auto":
            if self._srt_f is None:
                self._open_files()
            # 增量写保崩溃不丢；结束时按分段合并重写排序去重
            self._write_entry(len(self.entries), *entry[:4])

    @property
    def count(self):
        return len(self.entries)

    def _rewrite_merged(self):
        """多遍校对合并（v1.1）：本遍记录并入校对项目文件，与以前
        各遍按时间戳对齐投票，SRT/TXT 只导出确认版。
        返回 (确认版句数, 多遍确认句数)。"""
        from refine import RefineProject, confirmed_summary
        project = RefineProject(self.save_dir)
        project.add_pass([
            {"start": e[0], "end": e[1], "src": e[2], "zh": e[3],
             "lang": e[4], "confidence": e[6] if len(e) > 6 else 0.5}
            for e in self.entries])
        project.save()
        self.project_path = project.path
        cues = project.confirmed()
        with open(self.srt_path, "w", encoding="utf-8") as sf, \
                open(self.txt_path, "w", encoding="utf-8") as tf:
            self._srt_f, self._txt_f = sf, tf
            for i, c in enumerate(cues, 1):
                self._write_entry(i, c["start"], c["end"], c["src"], c["zh"])
            self._srt_f = self._txt_f = None
        return confirmed_summary(cues)

    def finish(self, ask_callback=None):
        """会话结束。返回 (saved_path_or_None, message)。

        ask 模式且有句子时调用 ask_callback(count) -> bool；
        无回调时默认不保存（避免无界面时误写）。
        """
        if self._finished:
            return self.srt_path, ""
        self._finished = True
        if self.mode == "off":
            return None, "字幕未保存（保存开关为「不保存」）"
        if not self.entries:
            self._close_files()
            # auto 模式建了空文件：删掉，不留空壳
            for p in (self.srt_path, self.txt_path):
                if p and os.path.exists(p) and os.path.getsize(p) == 0:
                    try:
                        os.remove(p)
                    except Exception:
                        pass
            return None, "本次没有识别到字幕，未生成保存文件"
        if self.mode == "auto":
            self._close_files()
            n, multi = self._rewrite_merged()
            return self.srt_path, (f"字幕已自动保存（确认版 {n} 句，其中 "
                                   f"{multi} 句多遍校对确认）：{self.srt_path}")
        # ask
        want = bool(ask_callback(len(self.entries))) if ask_callback else False
        if not want:
            self.entries = []
            return None, "已放弃保存本次字幕"
        self._open_files()
        self._close_files()
        n, multi = self._rewrite_merged()
        return self.srt_path, (f"字幕已保存（确认版 {n} 句，其中 "
                               f"{multi} 句多遍校对确认）：{self.srt_path}")

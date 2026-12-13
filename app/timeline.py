"""电影时间轴校准（v0.9）：快进/倒退/暂停后保存字幕仍对齐画面。

原理：软件读不到播放器进度，靠用户在开始、快进、倒退后点
「校准电影时间」告诉软件当前画面是电影的第几分几秒（锚点）。
锚点之后识别的每句字幕，保存时间 = 锚点电影时间 + 锚点后
实际播放时长（扣除暂停同步期间）。每次校准开一个新分段；
保存时各分段按电影时间合并排序，倒退重看产生的重叠句，
以较新分段的为准（旧的同时间段字幕被替换），避免重复。
"""
import re


def parse_clock(text):
    """'01:23:45' / '23:45' / '90'（秒）-> 秒(float)；非法返回 None。"""
    if text is None:
        return None
    t = str(text).strip()
    if not t:
        return None
    if re.fullmatch(r"\d+(\.\d+)?", t):
        return float(t)
    parts = t.split(":")
    if len(parts) not in (2, 3):
        return None
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        return None
    if any(n < 0 for n in nums):
        return None
    if len(nums) == 2:
        m, s = nums
        if s >= 60:
            return None
        return m * 60 + s
    h, m, s = nums
    if m >= 60 or s >= 60:
        return None
    return h * 3600 + m * 60 + s


def format_clock(seconds):
    seconds = max(0, int(round(float(seconds))))
    return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


class MovieClock:
    """会话流逝时间 -> 电影时间。锚点 + 暂停同步。"""

    def __init__(self):
        self.anchors = []      # [(elapsed, movie_s)] 按 elapsed 升序
        self.pauses = []       # [(pause_elapsed, resume_elapsed或None)]
        self.segment = 0       # 当前分段号（每次校准+1）

    def set_anchor(self, elapsed, movie_s):
        elapsed, movie_s = float(elapsed), max(0.0, float(movie_s))
        # 同一时刻重复校准：替换最后一个锚点，不新增分段
        if self.anchors and abs(self.anchors[-1][0] - elapsed) < 0.01:
            self.anchors[-1] = (elapsed, movie_s)
        else:
            self.anchors.append((elapsed, movie_s))
            self.segment = len(self.anchors) - 1
        return self.segment

    @property
    def anchored(self):
        return bool(self.anchors)

    @property
    def paused(self):
        return bool(self.pauses) and self.pauses[-1][1] is None

    def pause(self, elapsed):
        if not self.paused:
            self.pauses.append((float(elapsed), None))

    def resume(self, elapsed):
        if self.paused:
            self.pauses[-1] = (self.pauses[-1][0], float(elapsed))

    def _paused_between(self, a, b, now=None):
        total = 0.0
        for p_start, p_end in self.pauses:
            end = p_end if p_end is not None else (now if now is not None else b)
            lo, hi = max(a, p_start), min(b, end)
            if hi > lo:
                total += hi - lo
        return total

    def movie_time(self, elapsed):
        """elapsed（会话开始后秒数）-> (电影秒, 分段号)。无锚点时电影秒=elapsed。"""
        elapsed = float(elapsed)
        if not self.anchors:
            return max(0.0, elapsed), 0
        seg = 0
        for i, (a_elapsed, _m) in enumerate(self.anchors):
            if a_elapsed <= elapsed:
                seg = i
            else:
                break
        a_elapsed, a_movie = self.anchors[seg]
        played = (elapsed - a_elapsed) - self._paused_between(
            a_elapsed, elapsed, now=elapsed)
        return max(0.0, a_movie + max(0.0, played)), seg

    def current_movie_time(self, elapsed):
        return self.movie_time(elapsed)[0]


def merge_segments(entries):
    """entries: [(start, end, src, zh, lang, segment)] 电影时间。

    按电影时间排序合并；重叠时较新分段优先：与已保留的较新分段
    字幕时间重叠的旧分段字幕丢弃（倒退重看以新识别为准）。
    返回排序后的 [(start, end, src, zh, lang)]。
    """
    ordered = sorted(entries, key=lambda e: (-e[5], e[0]))
    kept = []
    for e in ordered:
        start, end = e[0], max(e[1], e[0] + 0.1)
        overlap = any(start < k[1] and end > k[0] for k in kept)
        if not overlap:
            kept.append((start, end, e[2], e[3], e[4]))
    kept.sort(key=lambda e: e[0])
    return kept


# ---------- SRT 读写与整体偏移（保存后调整工具） ----------
_TIME_RE = re.compile(
    r"(\d+):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*"
    r"(\d+):(\d{2}):(\d{2})[,.](\d{1,3})")


def _to_s(h, m, s, ms):
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000


def parse_srt(text):
    """-> [(start, end, [行...])]，容忍 BOM/空行/序号缺失。"""
    cues = []
    blocks = re.split(r"\r?\n\s*\r?\n", (text or "").lstrip("\ufeff").strip())
    for block in blocks:
        lines = [ln.rstrip() for ln in block.splitlines() if ln.strip()]
        for i, ln in enumerate(lines):
            m = _TIME_RE.search(ln)
            if m:
                start = _to_s(*m.groups()[:4])
                end = _to_s(*m.groups()[4:])
                cues.append((start, end, lines[i + 1:]))
                break
    return cues


def shift_cues(cues, offset_s):
    """整体偏移秒数（可负）；偏移后小于0的钳到0，结束不早于开始+0.1。"""
    out = []
    for start, end, lines in cues:
        ns = max(0.0, start + offset_s)
        ne = max(ns + 0.1, end + offset_s)
        out.append((ns, ne, lines))
    return out


def srt_time(seconds):
    seconds = max(0.0, float(seconds))
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def render_srt(cues):
    parts = []
    for i, (start, end, lines) in enumerate(cues, 1):
        parts.append("\n".join(
            [str(i), f"{srt_time(start)} --> {srt_time(end)}"] + list(lines)))
    return "\n\n".join(parts) + ("\n" if parts else "")

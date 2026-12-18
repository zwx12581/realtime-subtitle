"""语义定稿（text commit）与防闪烁原位修订（v1.4.0，自研实现）。

语义定稿：流式识别每 1.2 秒给一份整句快照。旧版要等静音切句才定稿，
长句（连续说话不停顿）积压到强制切分才出字幕。本模块在快照文本层面
提前定稿：某句在连续两次快照里句末文本一致、且它后面已经出现下一句
内容时，该句视为说完，立即定稿送翻译，不等静音。

防闪烁：每条字幕段有稳定 ID + 单调递增修订号。已显示行只原位修订
不重排；句号变逗号这类纯标点变化只改标点、不与下一句合并；迟到或
过期（修订号不大于已显示、或段序早于已定稿段）的结果一律拒绝，
避免旧字幕盖新字幕造成闪烁/回跳。
"""
import re

_SENT_END = "。！？!?…"
# 句末标点后可跟的收尾符号（引号/括号），切分时归入本句
_CLOSERS = "」』”’\"'）)]】"
_PUNCT_RE = re.compile(r"[\s，。！？.!?；;：:、…·\"'“”‘’()（）\[\]「」『』]")


def normalize_for_compare(text):
    """比较用归一化：去空白/标点/大小写，只留实义字符。"""
    return _PUNCT_RE.sub("", (text or "").lower())


def split_sentences(text):
    """按句末标点切句，标点保留在本句末尾；无句末标点的尾巴单独成段。

    返回 [句子...]，最后一项可能是未说完的尾巴（无句末标点）。
    小数点/缩写里的 '.' 不切（前后都是字母数字时跳过）。
    """
    t = (text or "").strip()
    if not t:
        return []
    out, start, i, n = [], 0, 0, len(t)
    while i < n:
        ch = t[i]
        if ch in _SENT_END or ch == ".":
            if ch == "." and 0 < i < n - 1 and \
                    t[i - 1].isalnum() and t[i + 1].isalnum():
                i += 1
                continue
            j = i + 1
            while j < n and t[j] in _SENT_END + ".":
                j += 1
            while j < n and t[j] in _CLOSERS:
                j += 1
            seg = t[start:j].strip()
            if seg:
                out.append(seg)
            start = j
            i = j
        else:
            i += 1
    tail = t[start:].strip()
    if tail:
        out.append(tail)
    return out


def _ends_sentence(seg):
    s = (seg or "").rstrip(_CLOSERS + " ")
    return bool(s) and s[-1] in _SENT_END + "."


class SemanticCommitter:
    """逐段（seg）跟踪流式快照，产出可提前定稿的句子。

    feed(seg_id, text) -> [已定稿句子]（可能为空）。
    定稿条件（全部满足）：
      1. 该句以句末标点结尾，且不是快照的最后一句（后面已有下一句内容）；
      2. 同一句（归一化后一致）在上一次快照里也以同样的句末形态出现
         （连续两次一致，排除识别中途的临时句号）；
      3. 该句尚未定稿过。
    句号变逗号：上次是「……。」这次变「……，后续」时，该句不再是
    独立句，条件 1/2 不满足，不定稿、也不合并已定稿内容——等它真正
    说完再整句定稿。
    """

    MIN_COMMIT_CHARS = 2  # 归一化后至少 2 字才提前定稿（防"嗯。"误定）

    def __init__(self):
        self._seg_id = None
        self._prev_ready = []      # 上次快照中"已完整且后面有内容"的句
        self._committed = []       # 本段已定稿句（原文顺序）
        self._committed_norm = ""

    def reset(self, seg_id=None):
        self._seg_id = seg_id
        self._prev_ready = []
        self._committed = []
        self._committed_norm = ""

    @property
    def seg_id(self):
        return self._seg_id

    @property
    def committed(self):
        return list(self._committed)

    def committed_prefix_norm(self):
        return self._committed_norm

    def _ready_sentences(self, text):
        """快照里可定稿候选：非最后一句、句末标点结尾的句子（按序）。
        已定稿部分先从文本头部剥掉再判断，避免重复定稿。"""
        rest = strip_committed_prefix(text, self._committed_norm)
        sents = split_sentences(rest)
        if len(sents) < 2:
            return []
        ready = []
        for idx, seg in enumerate(sents[:-1]):
            if not _ends_sentence(seg):
                break  # 前面出现未完句，后面的句序不可信，停
            if len(normalize_for_compare(seg)) < self.MIN_COMMIT_CHARS:
                continue
            # 后面必须真有下一句实义内容
            following = "".join(sents[idx + 1:])
            if not normalize_for_compare(following):
                break
            ready.append(seg)
        return ready

    def feed(self, seg_id, text):
        if seg_id != self._seg_id:
            self.reset(seg_id)
        ready = self._ready_sentences(text)
        prev_norms = [normalize_for_compare(s) for s in self._prev_ready]
        newly = []
        # 只定稿"连续两次一致"的前缀部分：一旦某句与上次不一致，
        # 它及之后的句都等下一次快照再判断（句序稳定性）。
        for idx, seg in enumerate(ready):
            if idx < len(prev_norms) and \
                    normalize_for_compare(seg) == prev_norms[idx]:
                newly.append(seg)
            else:
                break
        self._prev_ready = ready
        if newly:
            self._committed.extend(newly)
            self._committed_norm = normalize_for_compare(
                "".join(self._committed))
            # 定稿后候选基线随之推进：剩余候选下次仍需连续两次一致
            self._prev_ready = ready[len(newly):]
        return newly


def strip_committed_prefix(text, committed_norm):
    """从整句文本头部剥掉已定稿前缀（按归一化字符对齐），返回剩余原文。

    识别文本每轮可能微调标点/空格，故按归一化字符逐个对齐剥离，
    剥到已定稿实义字符耗尽为止；对不齐（识别改了已定稿部分）时
    保守返回原文，不误删新内容。
    """
    t = text or ""
    if not committed_norm:
        return t
    need = len(committed_norm)
    seen = 0
    for i, ch in enumerate(t):
        if _PUNCT_RE.match(ch):
            continue
        if seen >= need:
            return t[i:].lstrip(" ，。！？.!?；;：:、…")
        if ch.lower() != committed_norm[seen]:
            return t  # 已定稿部分被识别改写：不剥，交给去重兜底
        seen += 1
    return "" if seen >= need else t


class CueStore:
    """字幕段稳定 ID + 修订号的接受/拒绝判定（防闪烁原位修订）。

    - 同一 cue_id 修订号必须严格递增，迟到/重复修订拒绝；
    - 已定稿段之后到达的更早段（段序更小）拒绝，防旧句盖新句；
    - 纯标点变化（句号变逗号等）判定为 punctuation_only，调用方
      只原位改标点，不触发合并/重排/重新翻译。
    """

    def __init__(self):
        self._revisions = {}       # cue_id -> 已接受的最大修订号
        self._texts = {}           # cue_id -> 当前文本
        self._max_final_order = None  # 已定稿的最大段序 (seg_id, sub)

    def accept(self, cue_id, revision, text, order=None, final=False):
        """返回 (是否接受, 变化类型)。
        变化类型: new / revision / punctuation_only / stale / expired。"""
        if order is not None and self._max_final_order is not None \
                and tuple(order) < tuple(self._max_final_order) \
                and cue_id not in self._revisions:
            return False, "expired"  # 比已定稿段还旧的新段：过期拒绝
        prev_rev = self._revisions.get(cue_id)
        if prev_rev is not None and revision <= prev_rev:
            return False, "stale"    # 迟到/重复修订拒绝
        prev_text = self._texts.get(cue_id)
        if prev_text is None:
            kind = "new"
        elif normalize_for_compare(prev_text) == \
                normalize_for_compare(text):
            kind = "punctuation_only"  # 只改标点：原位修订，不合并
        else:
            kind = "revision"
        self._revisions[cue_id] = revision
        self._texts[cue_id] = text
        if final and order is not None:
            if self._max_final_order is None or \
                    tuple(order) > tuple(self._max_final_order):
                self._max_final_order = tuple(order)
        return True, kind

    def revision_of(self, cue_id):
        return self._revisions.get(cue_id, 0)

    def prune_before(self, order):
        """丢弃早于 order 的段记录，防长会话内存增长（保留修订判定
        所需的 max_final_order）。"""
        # cue_id 形如 "seg:sub"，按 seg 数值清理
        try:
            seg_limit = int(tuple(order)[0])
        except Exception:
            return
        for cid in [c for c in self._revisions
                    if c.split(":")[0].isdigit()
                    and int(c.split(":")[0]) < seg_limit - 5]:
            self._revisions.pop(cid, None)
            self._texts.pop(cid, None)

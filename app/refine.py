"""多遍识别校对（v1.1）：重看同一段，多遍字幕互相对照取最正确版。

原理：每遍观看/重看产生的每句字幕都作为一条 pass 记录保存
（电影时间戳 + 原文 + 译文 + 置信度），存入保存文件夹里的
校对项目文件。导出时按时间戳重叠把同一句的各遍记录对齐成簇，
投票选出确认版：
- 原文相同（归一化后一致）的遍数多者胜（多数决）；
- 遍数相同，识别置信度高者胜（引擎不提供置信度时为默认值，
  自动落到下一条）；
- 再相同，句子更完整者胜（更长、句末标点齐全，碎片落败）。
译文在获胜原文的那几遍里同样投票选最佳；获胜原文没有译文时
标记 needs_retranslate，导出暂用原文顶替并在界面提示。
最终 SRT 只导出确认版，每句带「已确认×N」计数供界面显示，
各遍备选原文保留在项目文件里可查看。
"""
import difflib
import json
import os
import re
import statistics
import time

PROJECT_FILENAME = "实时字幕-校对项目.json"
_PUNCT = re.compile(r"[\s，。！？、；：「」『』（）()【】\[\]\"'“”‘’.,!?;:…—\-~·]+")


def normalize(text):
    return _PUNCT.sub("", (text or "")).lower()


def similarity(a, b):
    na, nb = normalize(a), normalize(b)
    if not na or not nb:
        return 0.0
    return difflib.SequenceMatcher(None, na, nb).ratio()


def completeness(text):
    """完整度：长度为主，句末标点加分，过短碎片扣分。"""
    t = (text or "").strip()
    score = len(normalize(t))
    if t and t[-1] in "。！？.!?…":
        score += 3
    if score < 4:
        score -= 5
    return score


def overlap_ratio(a_start, a_end, b_start, b_end):
    lo, hi = max(a_start, b_start), min(a_end, b_end)
    if hi <= lo:
        return 0.0
    shorter = min(a_end - a_start, b_end - b_start)
    return (hi - lo) / shorter if shorter > 0 else 0.0


def same_cue(a, b):
    """两条 pass 是否同一句：时间重叠够多，或时间接近且原文很像。"""
    if overlap_ratio(a["start"], a["end"], b["start"], b["end"]) >= 0.3:
        return True
    if abs(a["start"] - b["start"]) <= 1.5 and \
            similarity(a.get("src", ""), b.get("src", "")) >= 0.6:
        return True
    return False


def cluster_passes(passes):
    """按电影时间把各遍记录对齐成簇（同一句一簇）。"""
    clusters = []
    for p in sorted(passes, key=lambda x: (x["start"], x["end"])):
        placed = False
        for c in clusters:
            if any(same_cue(p, q) for q in c):
                c.append(p)
                placed = True
                break
        if not placed:
            clusters.append([p])
    clusters.sort(key=lambda c: statistics.median(q["start"] for q in c))
    return clusters


def _vote(groups):
    """groups: {归一化文本: [pass...]} -> 获胜组。多数>置信度>完整度。"""
    def score(items):
        avg_conf = sum(float(i.get("confidence", 0.5)) for i in items) / len(items)
        best_complete = max(completeness(i.get("_text", "")) for i in items)
        return (len(items), round(avg_conf, 1), best_complete)
    return max(groups.values(), key=score)


def confirm_cluster(cluster):
    """一簇各遍记录 -> 确认版字幕 dict。"""
    src_groups = {}
    for p in cluster:
        src_groups.setdefault(normalize(p.get("src", "")), []).append(
            dict(p, _text=p.get("src", "")))
    non_empty = {k: v for k, v in src_groups.items() if k}
    win = _vote(non_empty or src_groups)
    src = max(win, key=lambda p: completeness(p.get("src", "")))["src"]
    zh_groups = {}
    for p in win:
        if (p.get("zh") or "").strip():
            zh_groups.setdefault(normalize(p["zh"]), []).append(
                dict(p, _text=p["zh"]))
    if zh_groups:
        zh_win = _vote(zh_groups)
        zh = max(zh_win, key=lambda p: completeness(p.get("zh", "")))["zh"]
        needs_retranslate = False
    else:
        zh, needs_retranslate = src, True
    start = statistics.median(p["start"] for p in win)
    return {
        "start": start,
        "end": max(statistics.median(p["end"] for p in win), start + 0.5),
        "src": src,
        "zh": zh,
        "lang": win[0].get("lang", ""),
        "confirmed_count": len(win),
        "pass_count": len(cluster),
        "needs_retranslate": needs_retranslate,
        "alternatives": [
            {"src": p.get("src", ""), "zh": p.get("zh", ""),
             "start": p["start"], "end": p["end"],
             "confidence": p.get("confidence", 0.5),
             "pass_id": p.get("pass_id", "")}
            for p in sorted(cluster, key=lambda x: x.get("pass_id", ""))],
    }


def confirm_all(passes):
    return [confirm_cluster(c) for c in cluster_passes(passes)]


class RefineProject:
    """校对项目文件：保存文件夹里一份，跨会话保留各遍记录。

    同一部电影重看时新遍记录并入同一项目投票；换新电影前应在
    界面点「清空校对项目」，否则不同电影同时间段字幕会互相投票。
    """

    def __init__(self, save_dir):
        self.path = os.path.join(save_dir, PROJECT_FILENAME)
        self.passes = []
        self.load()

    def load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            self.passes = list(data.get("passes", []))
        except Exception:
            self.passes = []
        return self.passes

    def save(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "passes": self.passes}, f,
                      ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)
        return self.path

    def add_pass(self, entries, pass_id=None):
        """entries: [(start,end,src,zh,lang)] 或带 confidence 的 dict 列表。"""
        pid = pass_id or time.strftime("%Y%m%d-%H%M%S")
        n = 0
        for e in entries:
            if isinstance(e, dict):
                start, end = e["start"], e["end"]
                src, zh, lang = e.get("src", ""), e.get("zh", ""), e.get("lang", "")
                conf = e.get("confidence", 0.5)
            else:
                start, end, src, zh = e[0], e[1], e[2], e[3]
                lang = e[4] if len(e) > 4 else ""
                conf = e[5] if len(e) > 5 else 0.5
            if not (src or "").strip() and not (zh or "").strip():
                continue
            self.passes.append({
                "start": float(start), "end": float(max(end, start + 0.1)),
                "src": src or "", "zh": zh or "", "lang": lang or "",
                "confidence": float(conf), "pass_id": pid})
            n += 1
        return n

    def confirmed(self):
        return confirm_all(self.passes)

    def clear(self):
        self.passes = []
        try:
            os.remove(self.path)
        except Exception:
            pass


def confirmed_summary(cues):
    """界面/状态栏摘要：共N句，其中M句多遍确认（已确认×2以上）。"""
    multi = sum(1 for c in cues if c["confirmed_count"] >= 2)
    return len(cues), multi

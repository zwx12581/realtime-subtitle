"""延迟记录与诊断报告（v1.3.3，v1.3.4 起含原文/译文，
v1.3.5 起含显示验证：每句定稿是否真显示/重复/空翻译）。

实时字幕每句定稿自动记录状态栏同款延迟分解：切句时长、排队、
识别、翻译、总延迟、队列深度、丢弃临时数，并标注当时的识别模型、
翻译方式/模型、语言。记录持久化到 latency_records.json（软件目录），
跨会话保留直到用户点「清空延迟记录」。

导出：一键生成 延迟报告-日期时间.txt（按配置分组汇总：句数 +
各指标中位数/p90/最大值 + 逐句明细）与同名 .csv（逐句原始数据，
方便发给助手分析）。测试方法：每种配置测 1-2 分钟，切换模型继续测，
最后导出报告把文件发给助手。
"""
import csv
import json
import os
import statistics
import threading
from datetime import datetime

try:
    from config import APP_DIR  # 单文件 exe 时为 exe 目录（v1.4.0）
except Exception:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_RECORDS_PATH = os.path.join(APP_DIR, "latency_records.json")

# 汇总统计的指标：(字段, 显示名, 单位, 小数位)
METRICS = [
    ("chunk_s", "切句时长", "秒", 2),
    ("queue_ms", "排队", "ms", 0),
    ("asr_ms", "识别", "ms", 0),
    ("translation_ms", "翻译", "ms", 0),
    ("total_lag_s", "总延迟(句末到显示)", "秒", 2),
    ("queue_depth", "队列深度", "", 0),
]

CSV_FIELDS = ["timestamp", "asr_model", "translation", "language",
              "original_text", "translated_text",
              "displayed", "display_timestamp", "not_displayed_reason",
              "repeat_count", "translation_empty",
              "chunk_s", "queue_ms", "asr_queue_wait_ms",
              "tr_queue_wait_ms", "asr_ms", "translation_ms",
              "total_lag_s", "queue_asr", "queue_tr", "queue_depth",
              "dropped_interim", "dropped_stale_final"]


def _fallback_path():
    docs = os.path.join(os.path.expanduser("~"), "Documents", "实时字幕")
    return os.path.join(docs, "latency_records.json")


def percentile(values, pct):
    """最近秩百分位：p90 = 排序后第 ceil(0.9*n) 个。空返回 None。"""
    vals = sorted(values)
    if not vals:
        return None
    if pct <= 0:
        return vals[0]
    import math
    rank = max(1, math.ceil(pct / 100.0 * len(vals)))
    return vals[min(rank, len(vals)) - 1]


def metric_stats(values):
    """一组数值的 (中位数, p90, 最大值)；空组全 None。"""
    vals = [float(v) for v in values if v is not None]
    if not vals:
        return (None, None, None)
    return (statistics.median(vals), percentile(vals, 90), max(vals))


def group_records(records):
    """按配置（识别模型 + 翻译方式/模型）分组，保持首次出现顺序。

    返回 [{"asr_model","translation","records":[...],
           "languages":[...], "stats":{字段:(中位,p90,最大)},
           "dropped_interim_max":int, "dropped_stale_max":int}, ...]
    """
    groups = []
    by_key = {}
    for rec in records:
        key = (rec.get("asr_model", "?"), rec.get("translation", "?"))
        if key not in by_key:
            by_key[key] = {"asr_model": key[0], "translation": key[1],
                           "records": []}
            groups.append(by_key[key])
        by_key[key]["records"].append(rec)
    for g in groups:
        recs = g["records"]
        g["languages"] = sorted({r.get("language") or "?" for r in recs})
        g["stats"] = {field: metric_stats([r.get(field) for r in recs])
                      for field, _, _, _ in METRICS}
        g["dropped_interim_max"] = max(
            (int(r.get("dropped_interim") or 0) for r in recs), default=0)
        g["dropped_stale_max"] = max(
            (int(r.get("dropped_stale_final") or 0) for r in recs),
            default=0)
        # v1.3.5 显示验证汇总。旧记录无 displayed 字段：旧版只记录
        # 显示成功的定稿，故缺省视为已显示。
        shown = [r for r in recs if r.get("displayed", True)]
        reasons = {}
        for r in recs:
            if not r.get("displayed", True):
                reason = r.get("not_displayed_reason") or "unknown"
                reasons[reason] = reasons.get(reason, 0) + 1
        g["display"] = {
            "total": len(recs),
            "displayed": len(shown),
            "rate": (len(shown) / len(recs)) if recs else 0.0,
            "reasons": reasons,
            "repeats": sum(int(r.get("repeat_count") or 0) for r in recs),
            "empty_translations": sum(
                1 for r in recs if r.get("translation_empty")),
            "last_display_time": max(
                (r.get("display_timestamp") or "" for r in shown),
                default=""),
        }
    return groups


def _fmt(value, decimals):
    if value is None:
        return "-"
    return f"{float(value):.{decimals}f}"


def render_report_text(records, app_version="", now=None):
    now = now or datetime.now()
    lines = []
    lines.append("实时字幕延迟诊断报告")
    lines.append(f"导出时间：{now.strftime('%Y-%m-%d %H:%M:%S')}"
                 + (f"　软件版本：v{app_version}" if app_version else ""))
    lines.append(f"共记录定稿句：{len(records)} 句"
                 f"（临时字幕不计入；总延迟 = 一句话说完到字幕显示，"
                 f"体感延迟约为切句时长的一部分 + 总延迟）")
    lines.append("测试方法回顾：每种配置测 1-2 分钟，切换识别/翻译模型"
                 "继续测，最后导出本报告发给助手分析。")
    lines.append("")
    groups = group_records(records)
    if not groups:
        lines.append("（暂无记录：先开始实时字幕播放视频，"
                     "每句定稿会自动记录。）")
        return "\n".join(lines) + "\n"
    lines.append("=" * 60)
    lines.append("按配置汇总（中位数 / p90 / 最大值）")
    lines.append("=" * 60)
    for i, g in enumerate(groups, 1):
        lines.append("")
        lines.append(f"【配置{i}】识别：{g['asr_model']}　"
                     f"翻译：{g['translation']}")
        lines.append(f"句数：{len(g['records'])}　语言："
                     f"{'/'.join(g['languages'])}　"
                     f"丢弃临时(累计最大)：{g['dropped_interim_max']}　"
                     f"跳过过期定稿(累计最大)：{g['dropped_stale_max']}")
        d = g["display"]
        reason_text = "、".join(
            f"{k}×{v}" for k, v in sorted(d["reasons"].items())) or "无"
        lines.append(
            f"  显示验证：定稿{d['total']}句 显示{d['displayed']}句"
            f"（{d['rate'] * 100:.0f}%） 未显示原因：{reason_text} "
            f"重复显示{d['repeats']}次 空翻译{d['empty_translations']}句 "
            f"最后显示时间：{d['last_display_time'] or '-'}")
        for field, label, unit, dec in METRICS:
            med, p90, mx = g["stats"][field]
            lines.append(f"  {label}：中位数 {_fmt(med, dec)}{unit} / "
                         f"p90 {_fmt(p90, dec)}{unit} / "
                         f"最大 {_fmt(mx, dec)}{unit}")
    lines.append("")
    lines.append("=" * 60)
    lines.append("原文 / 译文对照（按配置分组，供分析顺畅度/本意/本地化）")
    lines.append("=" * 60)
    for i, g in enumerate(groups, 1):
        lines.append("")
        lines.append(f"【配置{i}】识别：{g['asr_model']}　"
                     f"翻译：{g['translation']}")
        for j, rec in enumerate(g["records"], 1):
            orig = (rec.get("original_text") or "").strip()
            zh = (rec.get("translated_text") or "").strip()
            if rec.get("displayed", True):
                disp = "已显示"
                if int(rec.get("repeat_count") or 0):
                    disp += f"（重复第{int(rec['repeat_count']) + 1}次）"
            else:
                disp = "未显示:" + (rec.get("not_displayed_reason")
                                    or "unknown")
            if rec.get("translation_empty"):
                disp += " 空翻译"
            lines.append(f"{j}. [{rec.get('timestamp', '')}] {disp} "
                         f"总延迟约{_fmt(rec.get('total_lag_s'), 1)}秒")
            lines.append(f"   原文：{orig if orig else '（旧记录无文本）'}")
            lines.append(f"   译文：{zh if zh else '（旧记录无文本）'}")
    lines.append("")
    lines.append("=" * 60)
    lines.append("逐句明细（与状态栏同款分解）")
    lines.append("=" * 60)
    for rec in records:
        lines.append(
            f"{rec.get('timestamp', '')} [{rec.get('language', '?')}] "
            f"识别模型={rec.get('asr_model', '?')} "
            f"翻译={rec.get('translation', '?')} "
            f"切句{_fmt(rec.get('chunk_s'), 1)}秒 "
            f"排队{int(rec.get('queue_ms') or 0)}ms "
            f"(识别排队{int(rec.get('asr_queue_wait_ms') or 0)}ms+"
            f"翻译排队{int(rec.get('tr_queue_wait_ms') or 0)}ms) "
            f"识别{int(rec.get('asr_ms') or 0)}ms "
            f"翻译{int(rec.get('translation_ms') or 0)}ms "
            f"总延迟约{_fmt(rec.get('total_lag_s'), 1)}秒 "
            f"队列{int(rec.get('queue_asr') or 0)}/"
            f"{int(rec.get('queue_tr') or 0)} "
            f"丢弃临时{int(rec.get('dropped_interim') or 0)} "
            f"显示={'是' if rec.get('displayed', True) else '否'}"
            + (f"({rec.get('not_displayed_reason')})"
               if not rec.get('displayed', True) else "")
            + f" 重复{int(rec.get('repeat_count') or 0)}"
            + (" 空翻译" if rec.get('translation_empty') else ""))
    lines.append("")
    return "\n".join(lines) + "\n"


class LatencyRecorder:
    """逐句延迟记录器：线程安全，落盘持久化，跨会话保留直到清空。"""

    def __init__(self, path=None):
        self.path = path or DEFAULT_RECORDS_PATH
        self._lock = threading.Lock()
        self.records = self._load()

    def _load(self):
        for p in (self.path, _fallback_path()):
            try:
                with open(p, encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list):
                    return [r for r in data if isinstance(r, dict)]
            except Exception:
                continue
        return []

    def _save_locked(self):
        for p in (self.path, _fallback_path()):
            try:
                os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
                tmp = p + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self.records, f, ensure_ascii=False)
                os.replace(tmp, p)
                self.path = p
                return True
            except Exception:
                continue
        return False

    def record(self, asr_model, translation, language, chunk_s,
               queue_ms, asr_ms, translation_ms, total_lag_s,
               queue_asr=0, queue_tr=0, dropped_interim=0,
               dropped_stale_final=0, asr_queue_wait_ms=0,
               tr_queue_wait_ms=0, timestamp=None,
               original_text="", translated_text="", displayed=True,
               display_timestamp=None, not_displayed_reason="",
               repeat_count=0, translation_empty=None):
        rec = {
            "timestamp": timestamp or datetime.now().strftime(
                "%Y-%m-%d %H:%M:%S"),
            "asr_model": str(asr_model or "?"),
            "translation": str(translation or "?"),
            "language": str(language or "?"),
            "chunk_s": round(float(chunk_s or 0), 3),
            "queue_ms": int(queue_ms or 0),
            "asr_queue_wait_ms": int(asr_queue_wait_ms or 0),
            "tr_queue_wait_ms": int(tr_queue_wait_ms or 0),
            "asr_ms": int(asr_ms or 0),
            "translation_ms": int(translation_ms or 0),
            "total_lag_s": round(float(total_lag_s or 0), 3),
            "queue_asr": int(queue_asr or 0),
            "queue_tr": int(queue_tr or 0),
            "queue_depth": int(queue_asr or 0) + int(queue_tr or 0),
            "dropped_interim": int(dropped_interim or 0),
            "dropped_stale_final": int(dropped_stale_final or 0),
            "original_text": str(original_text or ""),
            "translated_text": str(translated_text or ""),
            "displayed": bool(displayed),
            "display_timestamp": (display_timestamp or (
                datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                if displayed else "")),
            "not_displayed_reason": ("" if displayed else
                                     str(not_displayed_reason
                                         or "unknown")),
            "repeat_count": int(repeat_count or 0),
            "translation_empty": (not str(translated_text or "").strip()
                                  if translation_empty is None
                                  else bool(translation_empty)),
        }
        with self._lock:
            self.records.append(rec)
            self._save_locked()
        return rec

    def count(self):
        with self._lock:
            return len(self.records)

    def summary(self):
        """(总句数, 配置组数) 供界面显示。"""
        with self._lock:
            recs = list(self.records)
        return len(recs), len(group_records(recs))

    def clear(self):
        with self._lock:
            self.records = []
            self._save_locked()

    def export(self, export_dir, app_version="", now=None):
        """导出 TXT + CSV 到 export_dir，返回 (txt路径, csv路径)。"""
        now = now or datetime.now()
        os.makedirs(export_dir, exist_ok=True)
        base = os.path.join(
            export_dir, "延迟报告-" + now.strftime("%Y%m%d-%H%M%S"))
        n = 1
        while os.path.exists(base + ".txt") or os.path.exists(base + ".csv"):
            n += 1
            base = os.path.join(
                export_dir,
                "延迟报告-" + now.strftime("%Y%m%d-%H%M%S") + f"-{n}")
        with self._lock:
            recs = list(self.records)
        txt_path = base + ".txt"
        with open(txt_path, "w", encoding="utf-8") as f:
            f.write(render_report_text(recs, app_version=app_version,
                                       now=now))
        csv_path = base + ".csv"
        with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=CSV_FIELDS,
                                    extrasaction="ignore")
            writer.writeheader()
            for rec in recs:
                writer.writerow(rec)
        return txt_path, csv_path


def translation_label(cfg, translator=None):
    """翻译方式/模型的记录标签，如 ollama:translategemma:4b。

    translator 实际生效方式（active_mode，回退后会变）优先于设置值。
    """
    cfg = cfg or {}
    mode = getattr(translator, "active_mode", None) or \
        cfg.get("translate_mode", "ollama")
    if mode == "ollama":
        model = (getattr(translator, "ollama_model", "") or
                 cfg.get("ollama_model", "") or "").strip()
        return f"ollama:{model}" if model else "ollama:(自动选择)"
    if mode == "bundled":
        return "bundled:Qwen3-4B"
    if mode == "custom_gguf":
        name = os.path.basename(cfg.get("custom_gguf_path", "") or "")
        return f"custom_gguf:{name}" if name else "custom_gguf"
    if mode == "local_api":
        model = (cfg.get("local_api_model", "") or "").strip()
        return f"local_api:{model}" if model else "local_api"
    return str(mode)

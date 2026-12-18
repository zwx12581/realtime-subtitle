"""实时语音转中文字幕 — 主界面 + 模型设置（版本见 version.py）。

识别：设置里选模型——large-v3-turbo（实时默认，英日韩俄）/ large-v3 完整版
（电影预生成，准确率最高）/ SenseVoice-Small（日韩实时低延迟，不支持俄语）/
自定义 ggml .bin。首次使用自动下载，可删除腾空间。实时与电影模式可分别选。
翻译：Ollama（优先，自动检测已装模型）/ 内置 Qwen3-4B / 自定义 GGUF /
      本地 API（LM Studio 等）/ 在线。设置保存在同目录 config.json。
"""
import os, threading
import tkinter as tk
from tkinter import colorchooser, filedialog, font as tkfont, messagebox, ttk

import config as cfgmod
from version import APP_VERSION, APP_NAME
from config import (DEFAULT_LLM_MODEL, ASR_MODELS, ASR_MODEL_BY_ID,
                    FILE_MODEL_FOLLOW, LLM_MODEL_URLS, fmt_size, file_ok,
                    resolve_asr, model_downloaded, model_disk_size,
                    delete_model, language_warning, resolve_llm_model)
from downloader import download, download_archive
from translator import Translator, detect_ollama, pick_ollama_model
from latency_report import LatencyRecorder
from asr_engine import make_asr_engine
from appearance import (DEFAULT_APPEARANCE, RAINBOW_STRIPES,
                        build_font_choices, display_label, draw_outlined_text,
                        load_bundled_fonts, make_tk_font, normalize_appearance,
                        parse_display_label)

LANG_OPTIONS = [("auto", "自动判断"), ("en", "英语"), ("ja", "日语"),
                ("ko", "韩语"), ("ru", "俄语")]
FOLLOW_LABEL = "跟随系统默认（推荐，插耳机自动切换）"
MODE_OPTIONS = [("ollama", "Ollama 本机模型（推荐）"),
                ("bundled", "内置 Qwen3-4B（需下载约2.4GB）"),
                ("custom_gguf", "自定义 GGUF 模型文件"),
                ("local_api", "本地 API（LM Studio 等）"),
                ("online", "在线翻译（质量最差）")]

APP_USER_MODEL_ID = "Vencent.RealtimeSubtitle.App.1"


def set_app_user_model_id():
    """v1.2.2 任务栏图标修复：进程实际是 pythonw.exe，不设
    AppUserModelID 时 Windows 按 Python 程序分组，固定到任务栏
    显示 Python 图标。建窗口前设置后，任务栏按本应用分组并
    使用窗口/启动器图标。"""
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            APP_USER_MODEL_ID)
        return True
    except Exception:
        return False


class App:
    FOLLOW_LABEL = FOLLOW_LABEL

    def __init__(self, root):
        self.root = root
        self.cfg = cfgmod.load()
        self.asr = None
        self.translator = None
        self.session = None
        self.overlay = None
        self.latency_recorder = LatencyRecorder()  # v1.3.3 延迟记录
        self._asr_spec = None
        # 内置启功风格书法字体私有加载（不装系统），下拉里可选
        load_bundled_fonts(os.path.join(cfgmod.RESOURCE_DIR, "fonts"))
        root.title(f"{APP_NAME} v{APP_VERSION}")
        root.geometry("680x800")
        # v1.2.3 任务栏图标强修复：iconbitmap + 多尺寸 PNG iconphoto 双保险。
        # 仅 iconbitmap 时 Tk 任务栏大图标常回退到 pythonw 的 Python 图标；
        # iconphoto 提供 16-256 全尺寸，任务栏/Alt-Tab 都用应用图标。
        self._icon_images = []
        try:
            for size in (16, 24, 32, 48, 64, 128, 256):
                p = os.path.join(cfgmod.RESOURCE_DIR, "icons", f"app-{size}.png")
                if os.path.exists(p):
                    self._icon_images.append(tk.PhotoImage(file=p))
            if self._icon_images:
                root.iconphoto(True, *self._icon_images)
        except Exception:
            pass
        try:
            root.iconbitmap(default=os.path.join(cfgmod.RESOURCE_DIR, "app.ico"))
        except Exception:
            try:
                root.iconbitmap(os.path.join(cfgmod.RESOURCE_DIR, "app.ico"))
            except Exception:
                pass
        nb = ttk.Notebook(root)
        nb.pack(expand=True, fill="both", padx=8, pady=8)
        self.tab_main = ttk.Frame(nb)
        set_outer = ttk.Frame(nb)
        self.tab_set = self._scrollable(set_outer)
        self.tab_look = ttk.Frame(nb)
        nb.add(self.tab_main, text="字幕")
        nb.add(set_outer, text="模型设置")
        nb.add(self.tab_look, text="字幕外观")
        self._build_main()
        self._build_settings()
        self._build_appearance()
        self.status_var = tk.StringVar(value="就绪")
        ttk.Label(root, textvariable=self.status_var, wraplength=620).pack(
            fill="x", padx=8, pady=(0, 8))
        root.protocol("WM_DELETE_WINDOW", self._on_exit)
        self._collect_cfg()
        threading.Thread(target=self._startup_checks, daemon=True).start()
        self._refresh_audio_devices()

    # ---------------- 主界面 ----------------
    def _build_main(self):
        f = self.tab_main
        ttk.Label(f, text="英语 / 日语 / 韩语 / 俄语语音，实时转中文字幕",
                  font=("Microsoft YaHei", 13, "bold")).pack(pady=14)
        row = ttk.Frame(f); row.pack(pady=6)
        ttk.Label(row, text="语言：").pack(side="left")
        self.lang_var = tk.StringVar(value=self.cfg["language"])
        lang_combo = ttk.Combobox(row, textvariable=self.lang_var,
                                  state="readonly", width=14,
                                  values=[v for _, v in LANG_OPTIONS])
        lang_combo.pack(side="left")
        lang_combo.bind("<<ComboboxSelected>>",
                        lambda e: self._refresh_asr_notes())
        self.lang_var.set(dict(LANG_OPTIONS).get(self.cfg["language"], "自动判断"))
        self.btn_realtime = ttk.Button(f, text="开始实时字幕（网页视频 / 本地播放器）",
                                       command=self._toggle_realtime)
        self.btn_realtime.pack(pady=8, ipadx=10, ipady=6)
        # v1.2.1 音频电平表：等待语音时一眼看清抓没抓到声音/抓哪个设备
        self.level_var = tk.DoubleVar(value=0)
        self.level_label_var = tk.StringVar(value="音频电平：未开始（开始实时字幕后显示抓取设备与电平）")
        ttk.Label(f, textvariable=self.level_label_var).pack(pady=(6,2))
        self.level_bar = ttk.Progressbar(f, variable=self.level_var, maximum=100, length=420)
        self.level_bar.pack(pady=(0,6))
        self.root.after(250, self._poll_audio_level)
        ttk.Button(f, text="选择电影文件生成双语字幕（零延迟）",
                   command=self._pick_file).pack(pady=8, ipadx=10, ipady=6)
        ttk.Label(f, text="实时模式抓系统声音，影音先锋、PotPlayer、浏览器网页都能用。\n"
                          "边说边出临时字幕（淡色…），整句说完替换成正式字幕。悬浮窗可拖动，双击关闭。\n"
                          "觉得慢：设置里识别模型换 SenseVoice-Small（低延迟，不支持俄语）。",
                  justify="center").pack(pady=10)
        # ---- 电影时间校准（v0.9）：快进后保存字幕仍对齐 ----
        ttk.Separator(f).pack(fill="x", pady=6)
        ttk.Label(f, text="电影时间同步（自动扫描播放进度对齐字幕，快进自动跟上）",
                  font=("Microsoft YaHei", 11, "bold")).pack(pady=4)
        self.auto_sync_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(f, text="自动扫描播放进度（系统媒体会话/播放器标题，手动校准后暂停自动）",
                        variable=self.auto_sync_var,
                        command=self._toggle_auto_sync).pack(pady=2)
        self.pause_link_var = tk.BooleanVar(
            value=bool(self.cfg.get("pause_link_subtitles", True)))
        ttk.Checkbutton(f, text="暂停时同步暂停字幕生成（视频暂停，字幕生成与时间轴一起冻结，恢复自动继续）",
                        variable=self.pause_link_var,
                        command=self._toggle_pause_link).pack(pady=2)
        row = ttk.Frame(f); row.pack(pady=2)
        ttk.Label(row, text="当前画面时间：").pack(side="left")
        self.movie_time_var = tk.StringVar(value="00:00:00")
        ttk.Entry(row, textvariable=self.movie_time_var, width=11).pack(side="left")
        ttk.Button(row, text="校准电影时间 (F8)",
                   command=self._calibrate).pack(side="left", padx=6)
        self.btn_pause_sync = ttk.Button(row, text="暂停字幕",
                                         command=self._toggle_pause_sync)
        self.btn_pause_sync.pack(side="left")
        row = ttk.Frame(f); row.pack(pady=2)
        for label, delta in (("-1分钟", -60), ("-10秒", -10),
                             ("+10秒", 10), ("+1分钟", 60)):
            ttk.Button(row, text=label, width=8,
                       command=lambda d=delta: self._quick_anchor(d)).pack(
                           side="left", padx=2)
        self.movie_clock_var = tk.StringVar(
            value="未校准：保存时间从开始算。开始看/快进后，填播放器显示的时间点校准。")
        ttk.Label(f, textvariable=self.movie_clock_var,
                  wraplength=620, justify="center").pack(pady=4)
        ttk.Button(f, text="字幕时间轴调整（打开已保存 SRT 整体提前/延后）",
                   command=self._srt_shift_tool).pack(pady=6)
        row = ttk.Frame(f); row.pack(pady=2)
        ttk.Button(row, text="查看多遍校对结果（已确认×N / 备选原文）",
                   command=self._view_refine).pack(side="left", padx=4)
        ttk.Button(row, text="清空校对项目（换新电影前点）",
                   command=self._clear_refine).pack(side="left", padx=4)
        ttk.Label(f, text="重看同一部电影时，各遍字幕自动对照投票，保存的 SRT 只留"
                          "确认版；换新电影前先清空校对项目。",
                  wraplength=620, justify="center").pack(pady=2)
        # ---- 延迟记录/导出诊断报告（v1.3.3）----
        ttk.Separator(f).pack(fill="x", pady=6)
        ttk.Label(f, text="延迟记录 / 导出诊断报告（测各模型延迟用）",
                  font=("Microsoft YaHei", 11, "bold")).pack(pady=4)
        self.latency_count_var = tk.StringVar(value="")
        ttk.Label(f, textvariable=self.latency_count_var).pack(pady=2)
        row = ttk.Frame(f); row.pack(pady=2)
        ttk.Button(row, text="导出延迟报告（TXT+CSV）",
                   command=self._export_latency_report).pack(
                       side="left", padx=4)
        ttk.Button(row, text="清空延迟记录（新一轮测试前点）",
                   command=self._clear_latency_records).pack(
                       side="left", padx=4)
        ttk.Label(f, text="测法：每种配置（识别模型+翻译模型）播视频测 1-2 分钟，"
                          "停下来切换模型继续测，全部测完点「导出延迟报告」，"
                          "把生成的 TXT 文件发给助手分析。记录跨重启保留，"
                          "不清不丢；新一轮测试前先清空。",
                  wraplength=620, justify="center").pack(pady=2)
        self._refresh_latency_count()
        self.root.bind("<F8>", lambda e: self._calibrate())
        self._pause_sync_on = False
        self.root.after(1000, self._tick_movie_time)

    # ---------------- 设置 ----------------
    def _build_settings(self):
        f = self.tab_set
        pad = {"padx": 10, "pady": 4, "anchor": "w"}

        ttk.Label(f, text="声音输出设备（实时模式抓哪个设备的声音）",
                  font=("Microsoft YaHei", 11, "bold")).pack(**pad)
        row = ttk.Frame(f); row.pack(fill="x", padx=10)
        self.audio_device_var = tk.StringVar(value=self._audio_device_label())
        self.audio_combo = ttk.Combobox(row, textvariable=self.audio_device_var,
                                        state="readonly", width=44,
                                        values=[self.FOLLOW_LABEL])
        self.audio_combo.pack(side="left")
        ttk.Button(row, text="刷新设备", command=self._refresh_audio_devices).pack(side="left", padx=4)
        ttk.Label(f, text="选「跟随系统默认」时插拔耳机自动切换，不用重启软件；"
                          "手动选音箱/耳机则固定抓该设备。蓝牙耳机通话模式音质较差属正常。",
                  wraplength=600).pack(**pad)
        # v1.4.0 单应用采集：只抓某个应用的声音（Windows 进程回环）
        row = ttk.Frame(f); row.pack(fill="x", padx=10, pady=2)
        ttk.Label(row, text="采集方式：").pack(side="left")
        self._audio_modes = {"全系统声音（默认）": "system",
                             "只抓单个应用（其他声音不进字幕）": "process"}
        self.audio_mode_var = tk.StringVar(value={
            v: k for k, v in self._audio_modes.items()}.get(
                self.cfg.get("audio_source_mode", "system"),
                "全系统声音（默认）"))
        ttk.Combobox(row, textvariable=self.audio_mode_var,
                     state="readonly", width=36,
                     values=list(self._audio_modes)).pack(side="left")
        row = ttk.Frame(f); row.pack(fill="x", padx=10, pady=2)
        ttk.Label(row, text="目标应用：").pack(side="left")
        self.audio_process_var = tk.StringVar(
            value=self.cfg.get("audio_process", ""))
        self.process_combo = ttk.Combobox(
            row, textvariable=self.audio_process_var, width=44,
            values=[self.cfg["audio_process"]] if self.cfg.get(
                "audio_process") else [])
        self.process_combo.pack(side="left")
        ttk.Button(row, text="刷新应用列表",
                   command=self._refresh_processes).pack(side="left", padx=4)
        ttk.Label(f, text="选「只抓单个应用」后从列表选播放器/浏览器（先打开该应用再刷新）；"
                          "只抓它的声音，游戏/提示音不干扰。需 Windows 10 2004+，"
                          "抓不到会自动改抓全系统并在状态栏明示。",
                  wraplength=600).pack(**pad)
        ttk.Separator(f).pack(fill="x", pady=8)
        ttk.Label(f, text="识别模型（选哪个用哪个，首次使用自动下载）",
                  font=("Microsoft YaHei", 11, "bold")).pack(**pad)
        row = ttk.Frame(f); row.pack(fill="x", padx=10, pady=2)
        ttk.Label(row, text="实时识别模型：", width=16).pack(side="left")
        self.asr_model_var = tk.StringVar(
            value=ASR_MODEL_BY_ID[self.cfg["asr_model"]]["label"])
        self.asr_combo = ttk.Combobox(
            row, textvariable=self.asr_model_var, state="readonly", width=58,
            values=[m["label"] for m in ASR_MODELS])
        self.asr_combo.pack(side="left")
        self.asr_combo.bind("<<ComboboxSelected>>",
                            lambda e: self._refresh_asr_notes())
        self.asr_note = ttk.Label(f, text="", wraplength=620,
                                  foreground="#555555")
        self.asr_note.pack(**pad)
        row = ttk.Frame(f); row.pack(fill="x", padx=10, pady=2)
        ttk.Label(row, text="电影文件模型：", width=16).pack(side="left")
        file_label = ("跟随实时模型" if self.cfg["file_asr_model"] == FILE_MODEL_FOLLOW
                      else ASR_MODEL_BY_ID[self.cfg["file_asr_model"]]["label"])
        self.file_model_var = tk.StringVar(value=file_label)
        self.file_combo = ttk.Combobox(
            row, textvariable=self.file_model_var, state="readonly", width=58,
            values=["跟随实时模型"] + [m["label"] for m in ASR_MODELS])
        self.file_combo.pack(side="left")
        self.file_combo.bind("<<ComboboxSelected>>",
                             lambda e: self._refresh_asr_notes())
        self.file_note = ttk.Label(f, text="", wraplength=620,
                                   foreground="#555555")
        self.file_note.pack(**pad)
        self.asr_warn = ttk.Label(f, text="", wraplength=620,
                                  foreground="#c00000")
        self.asr_warn.pack(**pad)
        row = ttk.Frame(f); row.pack(fill="x", padx=10, pady=2)
        ttk.Label(row, text="自定义 .bin：", width=16).pack(side="left")
        self.asr_path_var = tk.StringVar(value=self.cfg["asr_model_path"])
        ttk.Entry(row, textvariable=self.asr_path_var).pack(
            side="left", expand=True, fill="x")
        ttk.Button(row, text="选择文件…",
                   command=lambda: self._pick_model(self.asr_path_var,
                                                    [("ggml 模型", "*.bin")])).pack(side="left")
        row = ttk.Frame(f); row.pack(fill="x", padx=10, pady=4)
        ttk.Button(row, text="下载所选实时模型",
                   command=lambda: self._download_asr(self._selected_asr_id())
                   ).pack(side="left", padx=4)
        ttk.Button(row, text="下载所选电影模型",
                   command=lambda: self._download_asr(self._selected_file_id())
                   ).pack(side="left", padx=4)
        ttk.Button(row, text="删除所选实时模型（腾空间）",
                   command=self._delete_asr).pack(side="left", padx=4)
        self.dl_progress = ttk.Progressbar(f, mode="determinate", maximum=100)
        self.dl_progress.pack(fill="x", padx=10, pady=2)

        ttk.Separator(f).pack(fill="x", pady=8)
        ttk.Label(f, text="翻译方式", font=("Microsoft YaHei", 11, "bold")).pack(**pad)
        self.mode_var = tk.StringVar(value=self.cfg["translate_mode"])
        for val, label in MODE_OPTIONS:
            ttk.Radiobutton(f, text=label, value=val,
                            variable=self.mode_var).pack(anchor="w", padx=16)

        row = ttk.Frame(f); row.pack(fill="x", padx=10, pady=2)
        ttk.Label(row, text="Ollama 地址：").pack(side="left")
        self.ollama_url_var = tk.StringVar(value=self.cfg["ollama_url"])
        ttk.Entry(row, textvariable=self.ollama_url_var, width=28).pack(side="left")
        ttk.Button(row, text="检测模型", command=self._detect_ollama).pack(side="left", padx=4)
        row = ttk.Frame(f); row.pack(fill="x", padx=10, pady=2)
        ttk.Label(row, text="Ollama 模型：").pack(side="left")
        self.ollama_model_var = tk.StringVar(value=self.cfg["ollama_model"])
        self.ollama_combo = ttk.Combobox(row, textvariable=self.ollama_model_var, width=42)
        self.ollama_combo.pack(side="left")

        row = ttk.Frame(f); row.pack(fill="x", padx=10, pady=2)
        ttk.Label(row, text="自定义 GGUF：").pack(side="left")
        self.gguf_path_var = tk.StringVar(value=self.cfg["custom_gguf_path"])
        ttk.Entry(row, textvariable=self.gguf_path_var).pack(
            side="left", expand=True, fill="x")
        ttk.Button(row, text="选择 .gguf…",
                   command=lambda: self._pick_model(self.gguf_path_var,
                                                    [("GGUF 模型", "*.gguf")])).pack(side="left")
        ttk.Button(f, text="下载内置翻译模型 Qwen3-4B（约2.4GB）",
                   command=lambda: self._download_model("llm")).pack(**pad)

        row = ttk.Frame(f); row.pack(fill="x", padx=10, pady=2)
        ttk.Label(row, text="本地 API 地址：").pack(side="left")
        self.api_url_var = tk.StringVar(value=self.cfg["local_api_url"])
        ttk.Entry(row, textvariable=self.api_url_var, width=28).pack(side="left")
        ttk.Label(row, text="模型名：").pack(side="left")
        self.api_model_var = tk.StringVar(value=self.cfg["local_api_model"])
        ttk.Entry(row, textvariable=self.api_model_var, width=20).pack(side="left")

        ttk.Separator(f).pack(fill="x", pady=8)
        ttk.Label(f, text="延迟优化（字幕慢就调这里）",
                  font=("Microsoft YaHei", 11, "bold")).pack(**pad)
        self.streaming_var = tk.BooleanVar(
            value=bool(self.cfg.get("streaming_subtitles", True)))
        ttk.Checkbutton(f, text="流式临时字幕：边说边出淡色临时字幕，整句说完替换正式字幕（推荐）",
                        variable=self.streaming_var).pack(anchor="w", padx=16)
        self.fast_ctx_var = tk.BooleanVar(
            value=bool(self.cfg.get("fast_context", True)))
        ttk.Checkbutton(f, text="快速翻译：只带前1句上下文（关掉带前3句，质量略好但慢一点）",
                        variable=self.fast_ctx_var).pack(anchor="w", padx=16)
        self.short_mode_var = tk.BooleanVar(
            value=bool(self.cfg.get("short_sentence_mode", True)))
        ttk.Checkbutton(f, text="短句模式：短句频繁出（每条约15-20字、最多两行，逐条停留够读完；翻译仍带上下文）",
                        variable=self.short_mode_var).pack(anchor="w", padx=16)
        self.semantic_commit_var = tk.BooleanVar(
            value=bool(self.cfg.get("semantic_commit", True)))
        ttk.Checkbutton(f, text="语义定稿：长句不等停顿，句末稳定就先出字幕（减少长句积压，推荐）",
                        variable=self.semantic_commit_var).pack(anchor="w", padx=16)
        self.ja_furigana_var = tk.BooleanVar(
            value=bool(self.cfg.get("ja_furigana", False)))
        ttk.Checkbutton(f, text="日语振假名：原文对照行汉字后加假名读音，如 明日（あした）（学日语用）",
                        variable=self.ja_furigana_var).pack(anchor="w", padx=16)
        row = ttk.Frame(f); row.pack(fill="x", padx=10, pady=2)
        ttk.Label(row, text="每句最长（秒）：").pack(side="left")
        self.chunk_max_var = tk.DoubleVar(
            value=float(self.cfg.get("chunk_max_s", 4.0)))
        ttk.Scale(row, from_=2, to=8, variable=self.chunk_max_var,
                  orient="horizontal").pack(side="left", expand=True, fill="x")
        self.chunk_label = ttk.Label(row, text="")
        self.chunk_label.pack(side="left", padx=4)
        self.chunk_max_var.trace_add("write", lambda *a: self.chunk_label.config(
            text=f"{self.chunk_max_var.get():.1f}秒"))
        self.chunk_label.config(text=f"{self.chunk_max_var.get():.1f}秒")
        row = ttk.Frame(f); row.pack(fill="x", padx=10, pady=2)
        ttk.Label(row, text="停顿切句（秒）：").pack(side="left")
        self.vad_silence_var = tk.DoubleVar(
            value=float(self.cfg.get("vad_silence_s", 0.35)))
        ttk.Scale(row, from_=0.2, to=0.8, variable=self.vad_silence_var,
                  orient="horizontal").pack(side="left", expand=True, fill="x")
        ttk.Label(row, textvariable=tk.StringVar()).pack(side="left")
        self.vad_label = ttk.Label(row, text="")
        self.vad_label.pack(side="left", padx=4)
        self.vad_silence_var.trace_add("write", lambda *a: self.vad_label.config(
            text=f"{self.vad_silence_var.get():.2f}秒"))
        self.vad_label.config(text=f"{self.vad_silence_var.get():.2f}秒")
        ttk.Label(f, text="停顿切句越小字幕出得越快，但句子可能被切碎；0.35秒是推荐值。"
                          "状态栏会显示每句识别/翻译毫秒数，方便对比模型："
                          "SenseVoice-Small 低延迟首选（不支持俄语），Whisper large-v3-turbo 准但慢。",
                  wraplength=620).pack(**pad)

        ttk.Separator(f).pack(fill="x", pady=8)
        ttk.Label(f, text="字幕保存（实时字幕存成双语 SRT + TXT）",
                  font=("Microsoft YaHei", 11, "bold")).pack(**pad)
        self._save_modes = {"自动保存（边看边存，不怕崩溃）": "auto",
                            "每次询问（停止时问我保存不保存）": "ask",
                            "不保存": "off"}
        self.save_mode_var = tk.StringVar(value={
            v: k for k, v in self._save_modes.items()}.get(
                self.cfg.get("save_mode", "ask"),
                "每次询问（停止时问我保存不保存）"))
        for label in self._save_modes:
            ttk.Radiobutton(f, text=label, value=label,
                            variable=self.save_mode_var).pack(anchor="w", padx=16)
        row = ttk.Frame(f); row.pack(fill="x", padx=10, pady=2)
        ttk.Label(row, text="保存文件夹：").pack(side="left")
        self.save_dir_var = tk.StringVar(value=self.cfg.get("save_dir", ""))
        ttk.Entry(row, textvariable=self.save_dir_var).pack(
            side="left", expand=True, fill="x")
        ttk.Button(row, text="选择文件夹…",
                   command=self._pick_save_dir).pack(side="left", padx=4)
        ttk.Label(f, text="留空默认存到「文档/实时字幕」，文件名带日期时间；"
                          "自动保存每句立即写入，软件崩溃也不丢。",
                  wraplength=620).pack(**pad)

        row = ttk.Frame(f); row.pack(pady=10)
        ttk.Button(row, text="保存设置", command=self._save_settings).pack(side="left", padx=6)
        ttk.Button(row, text="测试翻译", command=self._test_translate).pack(side="left", padx=6)
        self._refresh_asr_notes()

    # ---------------- 字幕外观 ----------------
    def _build_appearance(self):
        f = self.tab_look
        style = normalize_appearance(self.cfg)
        pad = {"padx": 10, "pady": 4, "anchor": "w"}
        ttk.Label(f, text="字幕外观（改动实时预览，保存后悬浮窗立即生效）",
                  font=("Microsoft YaHei", 11, "bold")).pack(**pad)

        row = ttk.Frame(f); row.pack(fill="x", padx=10, pady=2)
        ttk.Label(row, text="字体：").pack(side="left")
        try:
            families = list(tkfont.families())
        except Exception:
            families = []
        # 中文名（楷体/隶书）映射英文族名（KaiTi/LiSu）再渲染，否则 Tk
        # 匹配不到字体静默回退默认，预览全同形（v0.6 修）
        choices = build_font_choices(families + [style["font_family"]])
        self._font_choices = dict(choices)
        self._font_cache = {}
        self.font_family_var = tk.StringVar(
            value=display_label(style["font_family"]))
        combo = ttk.Combobox(row, textvariable=self.font_family_var,
                             values=[label for label, _ in choices], width=30)
        combo.pack(side="left")
        combo.bind("<<ComboboxSelected>>", lambda e: self._refresh_preview())
        self.font_family_var.trace_add("write", lambda *a: self._refresh_preview())
        self.font_bold_var = tk.BooleanVar(value=style["font_bold"])
        ttk.Checkbutton(row, text="粗体", variable=self.font_bold_var,
                        command=self._refresh_preview).pack(side="left", padx=8)
        ttk.Label(row, text="原文对照：").pack(side="left", padx=(10, 2))
        self._orig_modes = {"自动（中文不显示/外语显示）": "auto",
                            "始终显示": "always", "不显示": "never"}
        self.original_mode_var = tk.StringVar(value={
            v: k for k, v in self._orig_modes.items()}[style["original_mode"]])
        oc = ttk.Combobox(row, textvariable=self.original_mode_var,
                          values=list(self._orig_modes), width=24,
                          state="readonly")
        oc.pack(side="left")
        oc.bind("<<ComboboxSelected>>", lambda e: self._refresh_preview())
        self.swap_lines_var = tk.BooleanVar(value=style["swap_line_sizes"])
        ttk.Checkbutton(row, text="交换大小（原文大/中文小）",
                        variable=self.swap_lines_var,
                        command=self._refresh_preview).pack(side="left", padx=8)
        ttk.Label(f, text="大字是中文翻译，小字是识别到的原文。原文对照选「自动」时："
                          "中文语音只显示中文大字（不重复），英/日/韩/俄语音才显示原文小字；"
                          "也可始终显示或不显示。字幕框可拖中间移动、拖边缘/角缩放，"
                          "字体随框大小自动变化。",
                  wraplength=620).pack(**pad)

        self.font_status_var = tk.StringVar(value="")
        ttk.Label(f, textvariable=self.font_status_var,
                  wraplength=620).pack(**pad)
        self.font_size_var = tk.IntVar(value=style["font_size"])
        self._slider_row(f, "字号：", self.font_size_var, 12, 96)
        self.outline_width_var = tk.IntVar(value=style["outline_width"])
        self._slider_row(f, "描边粗细：", self.outline_width_var, 0, 10)
        self.bg_opacity_var = tk.IntVar(value=int(style["bg_opacity"] * 100))
        self._slider_row(f, "字幕框不透明度%：", self.bg_opacity_var, 0, 100)
        row = ttk.Frame(f); row.pack(fill="x", padx=10, pady=2)
        self.auto_scale_var = tk.BooleanVar(value=style["auto_scale_font"])
        ttk.Checkbutton(row, text="字体随字幕框大小自动缩放（关掉则用上面的手动字号）",
                        variable=self.auto_scale_var,
                        command=self._refresh_preview).pack(side="left")

        self.text_color_var = tk.StringVar(value=style["text_color"])
        self.outline_color_var = tk.StringVar(value=style["outline_color"])
        self.bg_color_var = tk.StringVar(value=style["bg_color"])
        self.frame_color_var = tk.StringVar(value=style["frame_color"])
        self._swatches = {}
        self._color_row(f, "文字颜色：", self.text_color_var)
        self._color_row(f, "描边（边框）颜色：", self.outline_color_var)
        self._color_row(f, "字幕框颜色：", self.bg_color_var)
        self._color_row(f, "字幕框边框颜色：", self.frame_color_var)
        ttk.Label(f, text="推荐：白字 + 黑描边，任何画面都清晰；亮画面可换黑字 + 白描边。",
                  wraplength=620).pack(**pad)

        ttk.Label(f, text="预览：", font=("Microsoft YaHei", 11, "bold")).pack(**pad)
        self.preview = tk.Canvas(f, width=620, height=130, highlightthickness=1,
                                 highlightbackground="#888888")
        self.preview.pack(padx=10, pady=4)
        row = ttk.Frame(f); row.pack(pady=8)
        ttk.Button(row, text="保存外观设置", command=self._save_appearance).pack(side="left", padx=6)
        ttk.Button(row, text="恢复默认（白字黑边）",
                   command=self._reset_appearance).pack(side="left", padx=6)
        self._refresh_preview()

    def _slider_row(self, parent, label, var, lo, hi):
        row = ttk.Frame(parent); row.pack(fill="x", padx=10, pady=2)
        ttk.Label(row, text=label, width=16).pack(side="left")
        ttk.Scale(row, from_=lo, to=hi, variable=var, orient="horizontal",
                  command=lambda v: self._refresh_preview()).pack(
                      side="left", expand=True, fill="x")
        ttk.Spinbox(row, from_=lo, to=hi, textvariable=var, width=5,
                    command=self._refresh_preview).pack(side="left", padx=4)
        var.trace_add("write", lambda *a: self._refresh_preview())

    def _color_row(self, parent, label, var):
        row = ttk.Frame(parent); row.pack(fill="x", padx=10, pady=2)
        ttk.Label(row, text=label, width=16).pack(side="left")
        sw = tk.Label(row, text="    ", bg=var.get(), relief="groove", width=4)
        sw.pack(side="left", padx=4)
        self._swatches[id(var)] = sw
        ttk.Entry(row, textvariable=var, width=10).pack(side="left")
        ttk.Button(row, text="选颜色…",
                   command=lambda: self._pick_color(var)).pack(side="left", padx=4)
        var.trace_add("write", lambda *a: self._refresh_preview())

    def _pick_color(self, var):
        _, hexcolor = colorchooser.askcolor(color=var.get(), parent=self.root,
                                            title="选择颜色")
        if hexcolor:
            var.set(hexcolor.lower())

    def _style_from_ui(self):
        return normalize_appearance({
            "font_family": parse_display_label(self.font_family_var.get()),
            "font_size": self.font_size_var.get(),
            "font_bold": self.font_bold_var.get(),
            "text_color": self.text_color_var.get(),
            "outline_color": self.outline_color_var.get(),
            "outline_width": self.outline_width_var.get(),
            "bg_color": self.bg_color_var.get(),
            "frame_color": self.frame_color_var.get(),
            "bg_opacity": self.bg_opacity_var.get() / 100,
            "original_mode": self._orig_modes.get(
                self.original_mode_var.get(), "auto"),
            "swap_line_sizes": self.swap_lines_var.get(),
            "auto_scale_font": self.auto_scale_var.get(),
        })

    def _refresh_preview(self):
        if not hasattr(self, "preview"):
            return
        try:
            style = self._style_from_ui()
        except Exception:
            return
        for var, key in ((self.text_color_var, "text_color"),
                         (self.outline_color_var, "outline_color"),
                         (self.bg_color_var, "bg_color"),
                         (self.frame_color_var, "frame_color")):
            sw = self._swatches.get(id(var))
            if sw:
                sw.config(bg=style[key])
        c = self.preview
        c.delete("all")
        # 预览背景：赤橙黄绿青蓝紫七色条（等宽竖条，顺序固定），
        # 字幕横跨七色，一眼看清文字/描边在各色画面上的清晰度
        stripe_w = 620 / len(RAINBOW_STRIPES)
        for i, (name, col) in enumerate(RAINBOW_STRIPES):
            c.create_rectangle(i * stripe_w, 0, (i + 1) * stripe_w, 130,
                               fill=col, outline="")
            c.create_text(i * stripe_w + stripe_w / 2, 121, text=name,
                          font=("Microsoft YaHei", 10, "bold"),
                          fill="#ffffff")
        # 背景条（按不透明度与画面混合的近似：用 stipple 模拟半透明）
        stipple = "" if style["bg_opacity"] > 0.85 else (
            "gray75" if style["bg_opacity"] > 0.6 else
            "gray50" if style["bg_opacity"] > 0.35 else
            "gray25" if style["bg_opacity"] > 0.1 else "")
        if style["bg_opacity"] > 0.02:
            c.create_rectangle(10, 18, 610, 112, fill=style["bg_color"],
                               stipple=stipple, outline=style["frame_color"],
                               width=3)
        # 用校验过的 Font 对象渲染：实际族名不符说明系统回退了默认字体
        font_obj, actual, ok, used_bold = make_tk_font(
            tkfont, style, cache=self._font_cache)
        if ok:
            note = f"当前字体：{display_label(style['font_family'])}，预览与悬浮窗均按此字体显示。"
            if style["font_bold"] and not used_bold:
                note += "（此字体无粗体字重，已用常规字重，避免系统回退默认字体）"
        else:
            note = (f"⚠ 系统未能渲染字体「{display_label(style['font_family'])}」，"
                    f"已回退为「{actual}」显示，请换一个字体。")
        self.font_status_var.set(note)
        # 大字=中文翻译，小字=原文；可隐藏原文或交换大小（与悬浮窗一致）
        from appearance import line_scales
        zh_s, src_s, zh_top = line_scales(style["original_mode"] != "never",
                                          style["swap_line_sizes"])
        zh_font, _, _, _ = make_tk_font(tkfont, style, scale=zh_s,
                                        cache=self._font_cache)
        if src_s == 0:
            draw_outlined_text(c, 310, 65, "我们必须在天亮之前离开这座城市",
                               style, scale=zh_s, width=580, font_obj=zh_font)
        else:
            src_font, _, _, _ = make_tk_font(tkfont, style, scale=src_s,
                                             cache=self._font_cache)
            zh_y, src_y = (48, 94) if zh_top else (94, 48)
            draw_outlined_text(c, 310, zh_y, "我们必须在天亮之前离开这座城市",
                               style, scale=zh_s, width=580, font_obj=zh_font)
            draw_outlined_text(c, 310, src_y,
                               "We need to leave this city before sunrise.",
                               dict(style, text_color="#dddddd"),
                               scale=src_s, width=580, font_obj=src_font)
        if self.overlay:
            self.overlay.apply_style(style)

    def _save_appearance(self):
        self.cfg.update(self._style_from_ui())
        cfgmod.save(self.cfg)
        if self.overlay:
            self.overlay.apply_style(self.cfg)
        self.status("字幕外观已保存，悬浮窗已生效")

    def _save_overlay_geometry(self, geo):
        """拖动/缩放字幕框后保存位置大小，重启恢复。"""
        self.cfg.update(geo)
        try:
            cfgmod.save(self.cfg)
        except Exception:
            pass

    def _reset_appearance(self):
        d = DEFAULT_APPEARANCE
        self.font_family_var.set(display_label(d["font_family"]))
        self.font_size_var.set(d["font_size"])
        self.font_bold_var.set(d["font_bold"])
        self.text_color_var.set(d["text_color"])
        self.outline_color_var.set(d["outline_color"])
        self.outline_width_var.set(d["outline_width"])
        self.bg_color_var.set(d["bg_color"])
        self.frame_color_var.set(d["frame_color"])
        self.bg_opacity_var.set(int(d["bg_opacity"] * 100))
        self.original_mode_var.set(
            {v: k for k, v in self._orig_modes.items()}[d["original_mode"]])
        self.swap_lines_var.set(d["swap_line_sizes"])
        self.auto_scale_var.set(d["auto_scale_font"])
        self._save_appearance()

    def _scrollable(self, outer):
        canvas = tk.Canvas(outer, highlightthickness=0)
        bar = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        inner = ttk.Frame(canvas)
        inner.bind("<Configure>", lambda e: canvas.configure(
            scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=inner, anchor="nw", width=640)
        canvas.configure(yscrollcommand=bar.set)
        canvas.pack(side="left", expand=True, fill="both")
        bar.pack(side="right", fill="y")
        canvas.bind_all("<MouseWheel>", lambda e: canvas.yview_scroll(
            -1 if e.delta > 0 else 1, "units"))
        return inner

    # ---------------- 识别模型选择 ----------------
    def _selected_asr_id(self):
        label = self.asr_model_var.get()
        for m in ASR_MODELS:
            if m["label"] == label:
                return m["id"]
        return "large-v3-turbo"

    def _selected_file_id(self):
        label = self.file_model_var.get()
        if label == "跟随实时模型":
            return self._selected_asr_id()
        for m in ASR_MODELS:
            if m["label"] == label:
                return m["id"]
        return self._selected_asr_id()

    def _model_note_text(self, model_id):
        spec = ASR_MODEL_BY_ID[model_id]
        cfg = dict(self.cfg, asr_model_path=self.asr_path_var.get().strip())
        if model_id == "custom":
            state = ("已选择文件" if model_downloaded(spec, cfg)
                     else "还没选文件（在下方选择 .bin 路径）")
        elif model_downloaded(spec, cfg):
            state = f"已下载（占 {fmt_size(model_disk_size(spec))}）"
        else:
            state = f"未下载，首次使用自动下载约 {fmt_size(spec['size'])}"
        return f"适用：{spec['note']}。{state}。"

    def _refresh_asr_notes(self):
        if not hasattr(self, "asr_note"):
            return
        self.asr_note.config(text=self._model_note_text(self._selected_asr_id()))
        if self.file_model_var.get() == "跟随实时模型":
            self.file_note.config(
                text="适用：与实时模型相同。拖入电影想质量最高，"
                     "可选 large-v3 完整版（慢但最准）。")
        else:
            self.file_note.config(
                text=self._model_note_text(self._selected_file_id()))
        lang = {v: k for k, v in LANG_OPTIONS}.get(self.lang_var.get(), "auto")
        warns = [w for w in (language_warning(self._selected_asr_id(), lang),
                             language_warning(self._selected_file_id(), lang)) if w]
        self.asr_warn.config(text="\n".join(dict.fromkeys(warns)))

    def _audio_device_label(self):
        return self.cfg.get("audio_device") or self.FOLLOW_LABEL

    def _refresh_audio_devices(self):
        def run():
            try:
                from realtime import list_render_devices
                devices = list_render_devices()
            except Exception as e:
                self.status(f"⚠ 读取声音设备失败：{e}")
                return
            names = [self.FOLLOW_LABEL] + [
                d["name"] + ("（系统默认）" if d["is_default"] else "")
                for d in devices]
            def done():
                self.audio_combo["values"] = names
                cur = self.audio_device_var.get()
                if cur not in names and cur != self.FOLLOW_LABEL:
                    # 已保存设备当前不在列表：保留显示，保存时仍按原名（回退逻辑处理）
                    self.audio_combo["values"] = names + [cur]
                self.status(f"找到 {len(devices)} 个输出设备："
                            + "、".join(d["name"] for d in devices))
            self.root.after(0, done)
        threading.Thread(target=run, daemon=True).start()

    def _refresh_processes(self):
        def run():
            try:
                from process_capture import list_window_processes
                procs = list_window_processes()
            except Exception as e:
                self.status(f"⚠ 读取应用列表失败：{e}")
                return
            labels, seen = [], set()
            for proc in procs:
                label = proc["exe"] + (f" — {proc['title'][:40]}"
                                       if proc.get("title") else "")
                if proc["exe"] not in seen:
                    seen.add(proc["exe"])
                    labels.append(label)
            def done():
                self.process_combo["values"] = labels
                self.status(f"找到 {len(labels)} 个应用，选一个后保存设置；"
                            "列表里没有就先打开该应用再刷新")
            self.root.after(0, done)
        threading.Thread(target=run, daemon=True).start()

    def _pick_model(self, var, types):
        p = filedialog.askopenfilename(filetypes=types + [("所有文件", "*.*")])
        if p:
            var.set(p)
            self.status(f"已选择 {os.path.basename(p)}（{fmt_size(os.path.getsize(p))}），记得保存设置")

    def _pick_save_dir(self):
        d = filedialog.askdirectory(title="选择字幕保存文件夹")
        if d:
            self.save_dir_var.set(d)

    def _detect_ollama(self):
        url = self.ollama_url_var.get().strip() or "http://localhost:11434"
        self.status("检测 Ollama 中…")
        def run():
            models = detect_ollama(url)
            def done():
                if models is None:
                    self.status("⚠ Ollama 未响应：确认 Ollama 已启动、地址正确")
                elif not models:
                    self.status("⚠ Ollama 已连接，但没有已装模型")
                else:
                    self.ollama_combo["values"] = models
                    if not self.ollama_model_var.get().strip():
                        self.ollama_model_var.set(pick_ollama_model(models))
                    self.status(f"Ollama 已连接，{len(models)} 个模型，"
                                f"已选 {self.ollama_model_var.get()}")
            self.root.after(0, done)
        threading.Thread(target=run, daemon=True).start()

    def _collect_cfg(self):
        lang_label = self.lang_var.get()
        lang = {v: k for k, v in LANG_OPTIONS}.get(lang_label, "auto")
        self.cfg.update({
            "language": lang,
            "asr_model": self._selected_asr_id(),
            "file_asr_model": (FILE_MODEL_FOLLOW
                               if self.file_model_var.get() == "跟随实时模型"
                               else self._selected_file_id()),
            "asr_model_path": self.asr_path_var.get().strip(),
            "translate_mode": self.mode_var.get(),
            "ollama_url": self.ollama_url_var.get().strip() or "http://localhost:11434",
            "ollama_model": self.ollama_model_var.get().strip(),
            "custom_gguf_path": self.gguf_path_var.get().strip(),
            "local_api_url": self.api_url_var.get().strip() or "http://localhost:1234/v1",
            "local_api_model": self.api_model_var.get().strip(),
            "streaming_subtitles": self.streaming_var.get(),
            "fast_context": self.fast_ctx_var.get(),
            "vad_silence_s": round(float(self.vad_silence_var.get()), 2),
            "save_mode": self._save_modes.get(self.save_mode_var.get(), "ask"),
            "save_dir": self.save_dir_var.get().strip(),
            "pause_link_subtitles": self.pause_link_var.get(),
            "short_sentence_mode": self.short_mode_var.get(),
            "chunk_max_s": round(float(self.chunk_max_var.get()), 1),
            **self._style_from_ui(),
            "audio_device": ("" if self.audio_device_var.get() == self.FOLLOW_LABEL
                             else self.audio_device_var.get()
                             .replace("（系统默认）", "").strip()),
            "audio_source_mode": self._audio_modes.get(
                self.audio_mode_var.get(), "system"),
            "audio_process": self.audio_process_var.get().split(" — ")[0].strip(),
            "semantic_commit": self.semantic_commit_var.get(),
            "ja_furigana": self.ja_furigana_var.get(),
        })
        return self.cfg

    def _save_settings(self):
        self._collect_cfg()
        cfgmod.save(self.cfg)
        # 路径校验与回退/语言不支持提示
        _, warn1 = resolve_asr(self.cfg, "realtime")
        _, warn2 = resolve_llm_model(self.cfg)
        warn3 = language_warning(self.cfg["asr_model"], self.cfg["language"])
        warns = [w for w in (warn1, warn2, warn3) if w]
        self._reset_engines()
        self._refresh_asr_notes()
        self.status("设置已保存" + ("；⚠ " + "；".join(warns) if warns else ""))

    def _reset_engines(self):
        if self.session:
            session, self.session = self.session, None
            session.stop()
            # 自动保存模式结算落盘；每次询问模式在改设置/退出时不弹窗、不保存
            threading.Thread(
                target=lambda: session.finish_save(ask_callback=lambda n: False),
                daemon=True).start()
            self.btn_realtime.config(text="开始实时字幕（网页视频 / 本地播放器）")
        if self.overlay:
            self.overlay.close(); self.overlay = None
        if self.asr:
            self.asr.stop(); self.asr = None
        if self.translator:
            self.translator.close(); self.translator = None

    # ---------------- 模型下载 ----------------
    def _dl_progress(self, done, total, url, name):
        if done < 0:
            self.status(url)
        elif total:
            pct = done * 100 // total
            self.status(f"下载{name}：{fmt_size(done)} / {fmt_size(total)}（{pct}%）")
            self.root.after(0, lambda: self.dl_progress.config(value=pct))

    def _download_asr_sync(self, spec):
        """同步下载识别模型（带进度条/状态），已下载则跳过。失败抛异常。"""
        if spec["id"] == "custom":
            if not model_downloaded(spec, self.cfg):
                raise RuntimeError("自定义模型文件不存在：到「模型设置」选择"
                                   "自己下载的 ggml .bin 文件")
            return
        if model_downloaded(spec, self.cfg):
            self.status(f"{spec['label']}已下载，不用重复下载")
            return
        self.status(f"首次使用，自动下载{spec['label']}（约{fmt_size(spec['size'])}，"
                    "断点续传，可中断后重试）…")
        prog = lambda d, t, u: self._dl_progress(d, t, u, spec["label"])
        if spec.get("archive_prefix"):
            download_archive(spec["archive_urls"], progress=prog,
                             prefix=spec["archive_prefix"],
                             dest_dir=spec["archive_dest_dir"],
                             skip=tuple(spec.get("archive_skip", ())))
        elif spec["engine"] == "sensevoice":
            download_archive(spec["archive_urls"], spec["archive_members"], prog)
        else:
            download(spec["urls"], spec["files"][0], prog)
        self.root.after(0, lambda: self.dl_progress.config(value=100))
        self.status(f"{spec['label']}下载完成")
        self.root.after(0, self._refresh_asr_notes)

    def _download_asr(self, model_id):
        spec = ASR_MODEL_BY_ID[model_id]
        if model_id == "custom":
            self.status("自定义模型不用下载，在下方选择自己下载的 .bin 文件")
            return
        def run():
            try:
                self._download_asr_sync(spec)
            except Exception as e:
                self.status(f"⚠ {spec['label']}下载失败：{e}（可重试，支持断点续传）")
        threading.Thread(target=run, daemon=True).start()

    def _delete_asr(self):
        model_id = self._selected_asr_id()
        spec = ASR_MODEL_BY_ID[model_id]
        if model_id == "custom":
            messagebox.showinfo("删除模型", "自定义模型文件不在软件目录内，"
                                            "请自己到文件所在位置删除。")
            return
        size = model_disk_size(spec)
        if not size:
            self.status(f"{spec['label']}还没下载，无需删除")
            return
        if not messagebox.askyesno(
                "删除模型", f"删除{spec['label']}（释放 {fmt_size(size)}）？\n"
                            "下次使用会自动重新下载。"):
            return
        self._reset_engines()
        freed = delete_model(spec)
        self._refresh_asr_notes()
        self.status(f"已删除{spec['label']}，释放 {fmt_size(freed)}")

    def _download_model(self, which):
        # 内置翻译模型下载（识别模型走 _download_asr）
        urls, dest, name = LLM_MODEL_URLS, DEFAULT_LLM_MODEL, "翻译模型 Qwen3-4B"
        if file_ok(dest):
            self.status(f"{name}已存在（{fmt_size(os.path.getsize(dest))}），不用重复下载")
            return
        self.status(f"下载{name}中…")
        def run():
            try:
                download(urls, dest,
                         lambda d, t, u: self._dl_progress(d, t, u, name))
                self.status(f"{name}下载完成")
            except Exception as e:
                self.status(f"⚠ {name}下载失败：{e}（可重试，支持断点续传）")
        threading.Thread(target=run, daemon=True).start()

    # ---------------- 运行 ----------------
    def status(self, text):
        self.root.after(0, lambda: self.status_var.set(text))

    def _poll_audio_level(self):
        try:
            if self.session:
                level, device, reason, diag = self.session.audio_level()
                self.level_var.set(min(100, level*400))
                txt = f"音频电平：{level:.3f}｜抓取设备：{device or '未知'}"
                if reason: txt += f"｜{reason}"
                elif level < 0.002: txt += "｜几乎无声，自动试抓其他设备中…｜" + diag
                self.level_label_var.set(txt)
            else:
                self.level_var.set(0)
        except Exception:
            pass
        self.root.after(250, self._poll_audio_level)

    def _write_diag_log(self, lines):
        try:
            import datetime
            path = os.path.join(cfgmod.APP_DIR, "diagnostics.log")
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(f"\n[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {APP_NAME} v{APP_VERSION}\n")
                fh.write("\n".join(lines)+"\n")
        except Exception:
            pass

    def _startup_checks(self):
        self._write_diag_log([f"version={APP_VERSION}",
            f"asr_realtime={self.cfg.get('asr_model')}",
            f"translate_mode={self.cfg.get('translate_mode')} ollama_model={self.cfg.get('ollama_model')}",
            f"audio_device={self.cfg.get('audio_device') or '跟随系统默认'}",
            f"pause_link={self.cfg.get('pause_link_subtitles')}"])
        spec, warn = resolve_asr(self.cfg, "realtime")
        if warn:
            self.status("⚠ " + warn)
        elif not model_downloaded(spec, self.cfg):
            self.status(f"识别模型{spec['label']}还没下载，首次开始字幕时"
                        f"自动下载（约{fmt_size(spec['size'])}），"
                        "也可在「模型设置」提前下载")
        if self.cfg["translate_mode"] == "ollama":
            models = detect_ollama(self.cfg["ollama_url"])
            if models:
                if not self.cfg["ollama_model"]:
                    self.cfg["ollama_model"] = pick_ollama_model(models)
                    cfgmod.save(self.cfg)
                    self.root.after(0, lambda: self.ollama_model_var.set(
                        self.cfg["ollama_model"]))
                    self.root.after(0, lambda: self.ollama_combo.config(values=models))
                self.status(f"Ollama 已连接，翻译模型 {self.cfg['ollama_model']}")
            else:
                self.status("⚠ Ollama 未响应，将回退其他翻译方式（设置里可改）")

    def _ensure_engines(self, mode="realtime"):
        """准备翻译 + 指定模式的识别模型（未下载自动下载）。返回识别 spec。"""
        self._collect_cfg()
        cfgmod.save(self.cfg)
        if mode == "translate":  # 只测翻译，不触发识别模型下载
            if self.translator is None:
                self.translator = Translator(self.cfg, status=self.status)
            else:
                self.translator.cfg = self.cfg
                self.translator.ollama_model = self.cfg["ollama_model"].strip()
            return None
        spec, warn = resolve_asr(self.cfg, mode)
        if warn:
            self.status("⚠ " + warn)
        lang_warn = language_warning(spec["id"], self.cfg["language"])
        if lang_warn:
            raise RuntimeError(lang_warn.replace("⚠ ", ""))
        self._download_asr_sync(spec)  # 首次使用自动下载（进度条+续传）
        if mode == "realtime":
            key = f"{spec['engine']}:{spec['path']}"
            if self.asr is None or getattr(self.asr, "engine_key", None) != key:
                if self.asr:
                    self.asr.stop()
                self.asr = make_asr_engine(spec, status=self.status)
        if self.translator is None:
            self.translator = Translator(self.cfg, status=self.status)
        else:
            self.translator.cfg = self.cfg
            self.translator.ollama_model = self.cfg["ollama_model"].strip()
        return spec

    def _toggle_realtime(self):
        if self.session:
            session, self.session = self.session, None
            session.stop()
            if self.overlay:
                overlay, self.overlay = self.overlay, None
                overlay.on_close = None
                overlay.close()
            self.btn_realtime.config(text="开始实时字幕（网页视频 / 本地播放器）")
            self.status("实时字幕已停止，正在结算保存…")
            def settle():
                def ask(count):
                    # 在主线程弹窗询问（每次询问模式）
                    result = {}
                    done = threading.Event()
                    def prompt():
                        result["yes"] = messagebox.askyesno(
                            "保存字幕",
                            f"本次共翻译 {count} 句字幕，保存成双语 SRT + TXT 吗？")
                        done.set()
                    self.root.after(0, prompt)
                    done.wait(timeout=300)
                    return result.get("yes", False)
                try:
                    _, msg = session.finish_save(ask_callback=ask)
                except Exception as e:
                    msg = f"⚠ 字幕保存失败：{e}"
                self.status(msg or "实时字幕已停止")
                self.root.after(0, self._refresh_latency_count)
            threading.Thread(target=settle, daemon=True).start()
            return
        def run():
            try:
                self._asr_spec = self._ensure_engines()
                self.asr.ensure()
                from overlay import SubtitleOverlay
                from realtime import RealtimeSession
                def make():
                  try:
                      self.overlay = SubtitleOverlay(
                          self.root, style=self.cfg, geometry=self.cfg,
                          on_geometry_change=self._save_overlay_geometry)
                      self.overlay.on_close = lambda: self.root.after(
                          0, self._toggle_realtime) if self.session else None
                      from subtitle_save import SubtitleSaver
                      saver = SubtitleSaver(
                          mode=self.cfg.get("save_mode", "ask"),
                          save_dir=self.cfg.get("save_dir", ""))
                      session = RealtimeSession(
                          self.asr, self.translator, self.overlay,
                          language=self.cfg["language"], status=self.status,
                          audio_device=self.cfg.get("audio_device", ""),
                          streaming=bool(self.cfg.get("streaming_subtitles", True)),
                          end_silence_s=float(self.cfg.get("vad_silence_s", 0.35)),
                          fast_context=bool(self.cfg.get("fast_context", True)),
                          saver=saver,
                          pause_link=bool(self.cfg.get("pause_link_subtitles", True)),
                          short_mode=bool(self.cfg.get("short_sentence_mode", True)),
                          chunk_max_s=float(self.cfg.get("chunk_max_s", 4.0)),
                          diag=lambda s: self._write_diag_log([s]),
                          latency_recorder=self.latency_recorder,
                          asr_model_label=(self._asr_spec or {}).get(
                              "id", "?"),
                          translation_cfg=dict(self.cfg),
                          audio_process=(self.cfg.get("audio_process", "")
                                         if self.cfg.get(
                                             "audio_source_mode") == "process"
                                         else ""),
                          semantic_commit=bool(
                              self.cfg.get("semantic_commit", True)),
                          ja_furigana=bool(
                              self.cfg.get("ja_furigana", False)))
                      session.start()
                      self.session = session
                      pending = getattr(self, "_pending_anchor", None)
                      if pending is not None:
                          session.set_anchor(pending)
                          self._pending_anchor = None
                      self.btn_realtime.config(text="停止实时字幕")
                  except Exception as e:
                    import traceback
                    self._write_diag_log(["启动实时字幕失败："+repr(e),
                                          traceback.format_exc()])
                    self.session = None
                    if self.overlay:
                        try: self.overlay.close()
                        except Exception: pass
                        self.overlay = None
                    self.btn_realtime.config(text="开始实时字幕（网页视频 / 本地播放器）")
                    self.status(f"⚠ 启动实时字幕失败：{e}")
                    messagebox.showerror("启动失败",
                        f"实时字幕启动失败：\n{e}\n\n详情已写 diagnostics.log")
                self.root.after(0, make)
            except Exception as e:
                self.status(f"⚠ 启动失败：{e}")
        threading.Thread(target=run, daemon=True).start()

    # ---------------- 延迟记录（v1.3.3） ----------------
    def _refresh_latency_count(self):
        try:
            n, groups = self.latency_recorder.summary()
            self.latency_count_var.set(
                f"已记录 {n} 句定稿延迟（{groups} 种配置组合）"
                if n else "暂无延迟记录：开始实时字幕后每句自动记录")
        except Exception:
            pass

    def _export_latency_report(self):
        from subtitle_save import default_save_dir
        export_dir = (self.save_dir_var.get().strip()
                      if hasattr(self, "save_dir_var") else "") \
            or default_save_dir()
        try:
            txt_path, csv_path = self.latency_recorder.export(
                export_dir, app_version=APP_VERSION)
        except Exception as e:
            messagebox.showerror("导出失败", f"延迟报告导出失败：\n{e}")
            return
        self._refresh_latency_count()
        self.status(f"延迟报告已导出：{txt_path}")
        messagebox.showinfo(
            "延迟报告已导出",
            f"已生成两个文件：\n{txt_path}\n{csv_path}\n\n"
            "把 TXT 文件发给助手分析即可（CSV 是逐句原始数据）。")
        # 打开导出文件夹方便找文件
        try:
            if os.name == "nt":
                os.startfile(export_dir)
            else:
                import subprocess
                subprocess.Popen(["xdg-open", export_dir])
        except Exception:
            pass

    def _clear_latency_records(self):
        n, _ = self.latency_recorder.summary()
        if n and not messagebox.askyesno(
                "清空延迟记录",
                f"清空已记录的 {n} 句延迟数据？导出过的报告文件不受影响。"):
            return
        self.latency_recorder.clear()
        self._refresh_latency_count()
        self.status("延迟记录已清空，可以开始新一轮测试")

    # ---------------- 电影时间校准（v0.9） ----------------
    def _calibrate(self):
        from timeline import parse_clock, format_clock
        movie_s = parse_clock(self.movie_time_var.get())
        if movie_s is None:
            self.status("⚠ 时间格式不对，填 时:分:秒，如 01:23:45")
            return
        if not self.session:
            self._pending_anchor = movie_s
            self.movie_clock_var.set(
                f"已记住校准时间 {format_clock(movie_s)}，开始实时字幕后自动生效。")
            return
        self.session.set_anchor(movie_s)
        self.auto_sync_var.set(False)
        self.movie_clock_var.set(
            f"已校准：当前画面 = 电影 {format_clock(movie_s)}，"
            "之后保存的字幕按电影时间记。快进/倒退后再校准一次。")
        self.status(f"电影时间已校准到 {format_clock(movie_s)}")

    def _quick_anchor(self, delta):
        from timeline import parse_clock, format_clock
        if self.session:
            base = self.session.current_movie_time()
        else:
            base = parse_clock(self.movie_time_var.get()) or 0
        target = max(0.0, base + delta)
        self.movie_time_var.set(format_clock(target))
        self._calibrate()

    def _toggle_auto_sync(self):
        if self.session:
            self.session.set_auto_sync(bool(self.auto_sync_var.get()))
            self.status("自动扫描播放进度已" +
                        ("开启" if self.auto_sync_var.get() else "关闭，用手动校准"))


    # ---------------- 多遍校对（v1.1） ----------------
    def _refine_project(self):
        from refine import RefineProject
        from subtitle_save import default_save_dir
        save_dir = (self.save_dir_var.get().strip()
                    if hasattr(self, "save_dir_var") else "") or default_save_dir()
        return RefineProject(save_dir)

    def _view_refine(self):
        project = self._refine_project()
        cues = project.confirmed()
        if not cues:
            messagebox.showinfo("多遍校对", "校对项目还是空的：保存过字幕后，"
                                            "重看同一段会自动多遍对照。")
            return
        win = tk.Toplevel(self.root)
        win.title("多遍校对结果（确认版）")
        win.geometry("640x520")
        text = tk.Text(win, wrap="word")
        text.pack(expand=True, fill="both", padx=8, pady=8)
        from timeline import format_clock
        lines = []
        for c in cues:
            lines.append(f"[{format_clock(c['start'])}] 已确认×{c['confirmed_count']}"
                         f"（共识别{c['pass_count']}遍）")
            lines.append(f"  中文：{c['zh']}")
            lines.append(f"  原文：{c['src']}")
            alts = [a for a in c["alternatives"]
                    if a["src"].strip() != c["src"].strip()]
            for a in alts:
                lines.append(f"  备选（{a['pass_id']}）：{a['src']} / {a['zh']}")
            if c["needs_retranslate"]:
                lines.append("  ⚠ 确认原文暂无译文，导出用原文顶替")
            lines.append("")
        text.insert("1.0", "\n".join(lines))
        text.config(state="disabled")

    def _clear_refine(self):
        if messagebox.askyesno("清空校对项目",
                               "清空各遍校对记录？已保存的 SRT 不受影响，"
                               "换新电影前清空可避免不同电影互相投票。"):
            self._refine_project().clear()
            self.status("校对项目已清空")

    def _toggle_pause_link(self):
        self.cfg["pause_link_subtitles"] = bool(self.pause_link_var.get())
        cfgmod.save(self.cfg)
        if self.session:
            self.session.set_pause_link(bool(self.pause_link_var.get()))
        self.status("暂停时同步暂停字幕生成已" +
                    ("开启" if self.pause_link_var.get() else "关闭（暂停时字幕继续生成）"))

    def _toggle_pause_sync(self):
        # 手动暂停按钮：冻结字幕生成+电影时间轴（无自动同步时同样有效）
        if not self.session:
            self.status("先开始实时字幕，再用暂停字幕")
            return
        self._pause_sync_on = not self._pause_sync_on
        self.session.set_manual_paused(self._pause_sync_on)
        if self._pause_sync_on:
            self.btn_pause_sync.config(text="恢复字幕")
            self.status("⏸ 已手动暂停：字幕生成与电影时间一起冻结，恢复播放时点「恢复字幕」")
        else:
            self.btn_pause_sync.config(text="暂停字幕")
            self.status("已恢复字幕生成")

    def _tick_movie_time(self):
        try:
            if self.session:
                from timeline import format_clock
                info = self.session.sync_info()
                source, pos, override = info[0], info[1], info[2]
                player = info[3] if len(info) > 3 else None
                hint = info[4] if len(info) > 4 else ""
                if override:
                    source = "手动校准（自动已暂停，勾选上方恢复）"
                scanned = f"，扫描位置 {format_clock(pos)}" if pos is not None else ""
                paused = "（⏸ 字幕已暂停）" if (self._pause_sync_on or self.session.paused) else ""
                pl = f"播放器：{player}；" if player else ""
                self.movie_clock_var.set(
                    f"{pl}同步来源：{source}{scanned}；电影时间 "
                    f"{format_clock(self.session.current_movie_time())}{paused}"
                    + (f"\n{hint}" if hint else ""))
        except Exception:
            pass
        self.root.after(1000, self._tick_movie_time)

    def _srt_shift_tool(self):
        from timeline import parse_srt, shift_cues, render_srt, format_clock
        path = filedialog.askopenfilename(
            filetypes=[("字幕文件", "*.srt"), ("所有文件", "*.*")])
        if not path:
            return
        try:
            with open(path, encoding="utf-8-sig") as fh:
                cues = parse_srt(fh.read())
        except Exception as e:
            messagebox.showerror("打开失败", str(e))
            return
        if not cues:
            messagebox.showerror("打开失败", "这个文件里没有识别到字幕条目")
            return
        win = tk.Toplevel(self.root)
        win.title("字幕时间轴调整")
        ttk.Label(win, text=f"共 {len(cues)} 句。整体偏移秒数"
                            "（正数延后，负数提前，如 -2.5）：").pack(
                                padx=10, pady=6, anchor="w")
        off_var = tk.StringVar(value="0")
        ttk.Entry(win, textvariable=off_var, width=12).pack(padx=10, anchor="w")
        preview = tk.StringVar()
        ttk.Label(win, textvariable=preview, justify="left").pack(
            padx=10, pady=6, anchor="w")

        def refresh(*_):
            try:
                off = float(off_var.get())
            except ValueError:
                preview.set("偏移秒数填数字，如 2 或 -2.5")
                return
            lines = []
            for start, end, text in shift_cues(cues[:3], off):
                lines.append(f"{format_clock(start)} --> {format_clock(end)}  "
                             + " / ".join(text))
            preview.set("调整后前3句预览：\n" + "\n".join(lines))
        off_var.trace_add("write", refresh)
        refresh()

        def save():
            try:
                off = float(off_var.get())
            except ValueError:
                return
            out = filedialog.asksaveasfilename(
                defaultextension=".srt",
                initialfile=path.rsplit(".", 1)[0].split("/")[-1].split("\\")[-1]
                + "-校准.srt",
                filetypes=[("字幕文件", "*.srt")])
            if not out:
                return
            with open(out, "w", encoding="utf-8") as fh:
                fh.write(render_srt(shift_cues(cues, off)))
            messagebox.showinfo("完成", f"已保存校准后的字幕：\n{out}")
            win.destroy()
        ttk.Button(win, text="保存校准后的字幕", command=save).pack(pady=8)


    def _pick_file(self):
        path = filedialog.askopenfilename(
            filetypes=[("视频", "*.mp4 *.mkv *.avi *.mov *.webm *.ts"),
                       ("所有文件", "*.*")])
        if not path:
            return
        def run():
            try:
                spec = self._ensure_engines(mode="file")
                from file_mode import process_file
                out = process_file(path, spec, self.translator,
                                   language=None if self.cfg["language"] == "auto"
                                   else self.cfg["language"],
                                   progress=self.status)
                self.root.after(0, lambda: messagebox.showinfo(
                    "完成", f"字幕已生成：\n{out}"))
            except Exception as e:
                self.status(f"⚠ 生成失败：{e}")
        threading.Thread(target=run, daemon=True).start()

    def _test_translate(self):
        self._save_settings()
        def run():
            try:
                self._ensure_engines(mode="translate")
                self.translator.reset_context()
                sample = ("We need to leave this city before sunrise, "
                          "or they will find us.")
                zh = self.translator.translate(sample, "en")
                self.status(f"测试翻译（{self.translator.active_mode}）：{zh}")
            except Exception as e:
                self.status(f"⚠ 测试失败：{e}")
        threading.Thread(target=run, daemon=True).start()

    def _on_exit(self):
        self._reset_engines()
        self.root.destroy()


if __name__ == "__main__":
    set_app_user_model_id()  # 必须在建窗口前
    root = tk.Tk()
    App(root)
    root.mainloop()

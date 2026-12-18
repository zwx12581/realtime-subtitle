"""悬浮字幕窗（v0.7）：canvas 绘制，字体/字号/颜色/描边/字幕框设置。

大字 = 中文翻译，小字 = 原文（识别到的外语），可在外观设置里
隐藏原文或交换大小。字幕框可拖中间移动、拖边缘/角缩放，
位置大小保存到 config.json；字体默认随框大小自动缩放（可关）。
背景不透明度通过整窗 alpha 实现（tkinter 无逐像素透明）：
alpha = 0.35 + 0.65*bg_opacity，文字始终清晰、框深浅可调。
"""
import time
import tkinter as tk
from tkinter import font as tkfont

def _blend(hex_a, hex_b, ratio):
    """两色混合（ratio=向 b 靠拢比例），临时字幕变淡用。"""
    try:
        a = [int(hex_a[i:i + 2], 16) for i in (1, 3, 5)]
        b = [int(hex_b[i:i + 2], 16) for i in (1, 3, 5)]
        return "#" + "".join(
            f"{round(x + (y - x) * ratio):02x}" for x, y in zip(a, b))
    except Exception:
        return hex_a


from appearance import (CURSORS, MIN_OVERLAY_H, MIN_OVERLAY_W,
                        draw_outlined_text, hit_zone, line_scales,
                        make_tk_font, normalize_appearance, resize_geometry,
                        scaled_font_size, should_show_original)


class SubtitleOverlay:
    def __init__(self, parent, style=None, font_size=None, show_original=None,
                 geometry=None, on_geometry_change=None):
        cfg = dict(style or {})
        if font_size is not None:
            cfg["font_size"] = font_size
        if show_original is not None:
            cfg["show_original"] = show_original
        self.style = normalize_appearance(cfg)
        self.zh_text = "等待语音…"
        self.last_display_at = None  # v1.3.5 心跳：最后一次真显示时刻
        self.last_display_text = ""
        self.src_text = ""
        self.src_lang = None
        self.interim = False   # 临时字幕（边说边出）：半透明灰，定稿后替换
        self.paused = False    # v1.1 视频暂停：字幕生成同步暂停，框上显示指示
        self.pause_reason = ""
        self._chunk_timer = None  # v1.1 短句逐条显示定时器
        self.current_cue_id = None    # v1.4.0 当前字幕段稳定 ID
        self.current_revision = 0     # v1.4.0 当前修订号（只增不减）
        self._show_gen = 0        # v1.2.3 显示代次：旧定时器回调作废，防旧句重现
        self.on_geometry_change = on_geometry_change
        self.win = tk.Toplevel(parent)
        self.win.title("实时字幕")
        self.win.attributes("-topmost", True)
        self.win.overrideredirect(True)
        sw = self.win.winfo_screenwidth()
        sh = self.win.winfo_screenheight()
        geo = geometry or cfg
        w = int(geo.get("overlay_w") or 0)
        h = int(geo.get("overlay_h") or 0)
        if w >= MIN_OVERLAY_W and h >= MIN_OVERLAY_H:
            self.width, self.height = w, h
            x = int(geo.get("overlay_x") or int(sw * 0.1))
            y = int(geo.get("overlay_y") or sh - h - 60)
        else:
            self.width, self.height = int(sw * 0.8), 170
            x, y = int(sw * 0.1), sh - 230
        # 自动缩放基准：首次的框大小对应手动字号，之后拖框按比例缩放
        self.base_w = int(geo.get("overlay_base_w") or 0) or self.width
        self.base_h = int(geo.get("overlay_base_h") or 0) or self.height
        self.win.geometry(f"{self.width}x{self.height}+{x}+{y}")
        self.canvas = tk.Canvas(self.win, width=self.width, height=self.height,
                                highlightthickness=0, bd=0)
        self.canvas.pack(expand=True, fill="both")
        self._drag = None
        self._font_cache = {}
        self.font_fallback = None  # 实际渲染族名与所选不符时记录，供界面提示
        self.on_close = None
        self.win.bind("<ButtonPress-1>", self._start_drag)
        self.win.bind("<B1-Motion>", self._on_drag)
        self.win.bind("<ButtonRelease-1>", self._end_drag)
        self.win.bind("<Motion>", self._hover)
        self.win.bind("<Double-Button-1>", lambda e: self.close())
        self.win.bind("<Configure>", lambda e: self._redraw())
        self._apply_window_style()
        self._redraw()

    def _apply_window_style(self):
        self.win.configure(bg=self.style["bg_color"])
        self.canvas.configure(bg=self.style["bg_color"])
        alpha = 0.35 + 0.65 * self.style["bg_opacity"]
        try:
            self.win.attributes("-alpha", alpha)
        except Exception:
            pass

    def apply_style(self, style):
        """设置变更时实时生效（主线程调用）。"""
        self.style = normalize_appearance(style)
        self._apply_window_style()
        self._redraw()

    def geometry_dict(self):
        return {"overlay_x": self.win.winfo_x(), "overlay_y": self.win.winfo_y(),
                "overlay_w": self.width, "overlay_h": self.height,
                "overlay_base_w": self.base_w, "overlay_base_h": self.base_h}

    def _redraw(self):
        try:
            w = self.canvas.winfo_width() or self.width
            h = self.canvas.winfo_height() or self.height
        except Exception:
            return
        if w <= 1 or h <= 1:
            w, h = self.width, self.height
        self.width, self.height = w, h
        self.canvas.delete("all")
        # 字幕框边框（颜色可在外观设置里选，与框背景色分开）
        self.canvas.create_rectangle(1, 1, w - 2, h - 2,
                                     outline=self.style["frame_color"],
                                     width=2)
        if self.paused:
            # v1.1 暂停指示：保留上一句字幕，顶部显示暂停标记
            from realtime import PAUSED_TEXT
            self.canvas.create_text(
                w // 2, 16, text=self.pause_reason or PAUSED_TEXT, anchor="center",
                font=("Microsoft YaHei", 13, "bold"), fill="#ffd54f")
        wrap = int(w * 0.94)
        # 字体随框大小自动缩放（可关）；手动字号是基准框大小下的字号
        eff = scaled_font_size(self.style["font_size"], w, h,
                               self.base_w, self.base_h,
                               auto=self.style["auto_scale_font"])
        style = dict(self.style, font_size=eff)
        if self.interim:
            # 临时字幕视觉区分：文字向背景色混合变淡 + 前缀省略号
            style["text_color"] = _blend(style["text_color"],
                                         style["bg_color"], 0.45)
        show_src = should_show_original(
            style["original_mode"], self.src_text, self.zh_text,
            src_lang=self.src_lang)
        zh_scale, src_scale, zh_top = line_scales(
            show_src, style["swap_line_sizes"])
        zh_font, actual, ok, _ = make_tk_font(
            tkfont, style, scale=zh_scale, cache=self._font_cache)
        self.font_fallback = None if ok else actual
        if src_scale == 0:
            draw_outlined_text(self.canvas, w // 2, h // 2, self._zh_display(),
                               style, scale=zh_scale, width=wrap,
                               font_obj=zh_font)
            return
        src_font, _, _, _ = make_tk_font(
            tkfont, style, scale=src_scale, cache=self._font_cache)
        src_style = dict(style, text_color="#dddddd")
        top_y, bot_y = int(h * 0.36), int(h * 0.80)
        if zh_top:  # 默认：大字中文翻译在上，小字原文在下
            draw_outlined_text(self.canvas, w // 2, top_y, self._zh_display(),
                               style, scale=zh_scale, width=wrap,
                               font_obj=zh_font)
            draw_outlined_text(self.canvas, w // 2, bot_y, self.src_text,
                               src_style, scale=src_scale, width=wrap,
                               font_obj=src_font)
        else:       # 交换：大字原文在上，小字中文在下
            draw_outlined_text(self.canvas, w // 2, top_y, self.src_text,
                               src_style, scale=src_scale, width=wrap,
                               font_obj=src_font)
            draw_outlined_text(self.canvas, w // 2, bot_y, self._zh_display(),
                               style, scale=zh_scale, width=wrap,
                               font_obj=zh_font)

    # ---- 拖动移动 / 拖边缩放 ----
    def _hover(self, e):
        if self._drag:
            return
        zone = hit_zone(e.x, e.y, self.width, self.height)
        try:
            self.win.configure(cursor=CURSORS.get(zone, "fleur"))
        except Exception:
            pass

    def _start_drag(self, e):
        zone = hit_zone(e.x, e.y, self.width, self.height)
        self._drag = {"zone": zone, "root_x": e.x_root, "root_y": e.y_root,
                      "x": self.win.winfo_x(), "y": self.win.winfo_y(),
                      "w": self.width, "h": self.height}

    def _on_drag(self, e):
        if not self._drag:
            return
        d = self._drag
        dx, dy = e.x_root - d["root_x"], e.y_root - d["root_y"]
        if d["zone"] == "move":
            self.win.geometry(f"+{d['x'] + dx}+{d['y'] + dy}")
        else:
            x, y, w, h = resize_geometry(d["x"], d["y"], d["w"], d["h"],
                                         d["zone"], dx, dy)
            self.width, self.height = w, h
            self.win.geometry(f"{w}x{h}+{x}+{y}")
        self._redraw()

    def _end_drag(self, e):
        if self._drag and self.on_geometry_change:
            try:
                self.on_geometry_change(self.geometry_dict())
            except Exception:
                pass
        self._drag = None

    def _zh_display(self):
        return ("… " + self.zh_text) if self.interim and self.zh_text else self.zh_text

    def set_paused(self, paused, reason=""):
        def _set():
            self.paused = bool(paused)
            self.pause_reason = reason if paused else ""
            if paused and self.zh_text == "等待语音…":
                self.zh_text = "⏸ 已暂停（见上方原因）"
            elif not paused and self.zh_text.startswith("⏸ 已暂停"):
                self.zh_text = "等待语音…"
            self._redraw()
        try:
            self.win.after(0, _set)
        except Exception:
            pass

    def _cancel_chunks(self):
        if self._chunk_timer is not None:
            try:
                self.win.after_cancel(self._chunk_timer)
            except Exception:
                pass
            self._chunk_timer = None

    def _stale(self, cue_id, revision):
        """v1.4.0 迟到/过期修订拒绝：同段修订号不大于当前已显示的，
        或更旧段在新段之后到达，都不刷屏（防闪烁回跳）。"""
        if cue_id is None or revision is None:
            return False
        if cue_id == self.current_cue_id:
            return revision <= self.current_revision
        try:
            new_seg = int(str(cue_id).split(":")[0])
            cur_seg = int(str(self.current_cue_id).split(":")[0])
        except Exception:
            return False
        return new_seg < cur_seg

    def show(self, zh, src="", src_lang=None, interim=False,
             cue_id=None, revision=None):
        def _set():
            if self._stale(cue_id, revision):
                return
            if (zh, src, interim) == (self.zh_text, self.src_text, self.interim):
                if cue_id is not None:
                    self.current_cue_id = cue_id
                    self.current_revision = max(self.current_revision,
                                                revision or 0)
                return  # 与当前显示完全相同，不重复刷
            same_cue = cue_id is not None and cue_id == self.current_cue_id
            if cue_id is not None:
                self.current_cue_id = cue_id
                self.current_revision = revision or 0
            if not same_cue:
                # 新段才打断短句队列；同段原位修订（改字/改标点）
                # 只换文本重绘，已显示行保留不重排
                self._show_gen += 1
                self._cancel_chunks()
            self.zh_text = zh
            self.last_display_at = time.time()
            self.last_display_text = zh
            self.src_text = src
            self.src_lang = src_lang
            self.interim = interim
            self._redraw()
        try:
            self.win.after(0, _set)
        except Exception:
            pass

    def show_chunks(self, chunks, src_lang=None, cue_id=None,
                    revision=None):
        """短句模式：多条短字幕逐条显示，每条停留够读完再出下一条；
        新字幕到来打断旧队列。每条约15-20字，最多两行。"""
        from realtime import display_seconds
        chunks = list(chunks)
        if not chunks:
            return
        gen = [None]
        def _step(i):
            if gen[0] != self._show_gen:
                return  # 已被新字幕取代，旧短句队列作废，不再重现
            if i >= len(chunks):
                self._chunk_timer = None
                return
            zh, src = chunks[i]
            self.zh_text, self.src_text = zh, src
            self.last_display_at = time.time()
            self.last_display_text = zh
            self.src_lang, self.interim = src_lang, False
            self._redraw()
            if i + 1 < len(chunks):
                self._chunk_timer = self.win.after(
                    int(display_seconds(zh) * 1000), lambda: _step(i + 1))
            else:
                self._chunk_timer = None
        def _start():
            if self._stale(cue_id, revision):
                return
            if cue_id is not None:
                self.current_cue_id = cue_id
                self.current_revision = revision or 0
            self._show_gen += 1
            gen[0] = self._show_gen
            self._cancel_chunks()
            _step(0)
        try:
            self.win.after(0, _start)
        except Exception:
            pass

    def clear_queue(self):
        """v1.3.2 seek/暂停时清短句队列：旧句不再在后面重现。"""
        def _clear():
            self._show_gen += 1
            self._cancel_chunks()
        try:
            self.win.after(0, _clear)
        except Exception:
            pass

    def close(self):
        try:
            self.win.destroy()
        except Exception:
            pass
        if self.on_close:
            self.on_close()

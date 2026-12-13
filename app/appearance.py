"""字幕外观：字体/字号/颜色/描边/背景的校验与描边偏移计算（纯逻辑，可单测）。

描边实现：canvas 上先在 8 个方向偏移处画描边色文字，再在中心画文字色，
偏移距离 = 描边粗细。粗细大时补一圈中间偏移，避免描边出现锯齿缺口。
"""
import os
import re

DEFAULT_APPEARANCE = {
    "font_family": "Microsoft YaHei",
    "font_size": 32,
    "font_bold": True,
    "text_color": "#ffffff",
    "outline_color": "#000000",
    "outline_width": 3,          # 像素，0 = 无描边
    "bg_color": "#000000",
    "bg_opacity": 0.55,          # 0~1，字幕框不透明度（整窗 alpha 的下限参考）
    "frame_color": "#444444",    # 字幕框边框颜色（与框背景色分开选）
    "show_original": True,       # 旧版开关，兼容保留（由 original_mode 决定）
    "original_mode": "auto",     # 原文对照：auto自动/always始终显示/never不显示
    "swap_line_sizes": False,    # True=原文大字、中文小字
    "auto_scale_font": True,     # 字体随字幕框大小自动缩放
}

# 字幕框最小尺寸与拖拽判定（v0.7）
MIN_OVERLAY_W = 320
MIN_OVERLAY_H = 90
RESIZE_MARGIN = 10  # 距边缘多少像素内算拖边缩放

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")

# Windows 中文字体的中文名 -> GDI/Tk 能匹配的英文族名。
# 根因（v0.6 修）：tkfont.families() 在中文 Windows 上可能返回「楷体/隶书」
# 等本地化名字，直接把中文名传给 canvas 的 font 参数匹配不到字体，
# Tk 静默回退默认字体，预览看起来全都一样。必须先映射成英文族名再渲染。
FONT_ALIASES = {
    "微软雅黑": "Microsoft YaHei",
    "微软雅黑 ui": "Microsoft YaHei UI",
    "黑体": "SimHei",
    "宋体": "SimSun",
    "新宋体": "NSimSun",
    "楷体": "KaiTi",
    "楷体_gb2312": "KaiTi_GB2312",
    "仿宋": "FangSong",
    "仿宋_gb2312": "FangSong_GB2312",
    "隶书": "LiSu",
    "幼圆": "YouYuan",
    "等线": "DengXian",
    "微软正黑体": "Microsoft JhengHei",
    "细明体": "MingLiU",
    "新细明体": "PMingLiU",
    "标楷体": "DFKai-SB",
    "华文细黑": "STXihei",
    "华文黑体": "STHeiti",
    "华文楷体": "STKaiti",
    "华文宋体": "STSong",
    "华文中宋": "STZhongsong",
    "华文仿宋": "STFangsong",
    "华文行楷": "STXingkai",
    "华文隶书": "STLiti",
    "华文新魏": "STXinwei",
    "华文彩云": "STCaiyun",
    "华文琥珀": "STHupo",
    "方正舒体": "FZShuTi",
    "方正姚体": "FZYaoTi",
}
_ALIAS_REVERSE = {v.lower(): k for k, v in FONT_ALIASES.items()}

# 预览背景：赤橙黄绿青蓝紫七色条（顺序固定），检验描边在各色上的清晰度
RAINBOW_STRIPES = [
    ("赤", "#ff0000"), ("橙", "#ff8000"), ("黄", "#ffff00"),
    ("绿", "#00b050"), ("青", "#00b0f0"), ("蓝", "#0000ff"),
    ("紫", "#7030a0"),
]

# 内置免费书法字体（启功风格）：正版方正启功体是商业字体，不能打包盗版；
# 改内置 Google Fonts 两款 OFL 开源毛笔/行书体，风格相近，许可证随包附带。
# 用户若自己装了正版启功体，系统字体枚举会自动出现在下拉里。
BUNDLED_FONTS = [
    # (下拉显示名, 字体族名, fonts/ 下文件名)
    ("马善政毛笔体（启功风格）", "Ma Shan Zheng", "MaShanZheng-Regular.ttf"),
    ("志莽行书（启功风格）", "Zhi Mang Xing", "ZhiMangXing-Regular.ttf"),
]
_BUNDLED_BY_LABEL = {label: fam for label, fam, _ in BUNDLED_FONTS}
_BUNDLED_BY_FAMILY = {fam.lower(): label for label, fam, _ in BUNDLED_FONTS}


def load_bundled_fonts(fonts_dir):
    """把内置字体以私有字体加载进本进程（Windows AddFontResourceEx）。

    FR_PRIVATE=0x10：只对本程序可见，不装进系统、不需要管理员权限。
    返回成功加载的族名列表；非 Windows 或失败返回空（界面靠实际族名
    校验提示回退，不会假装生效）。
    """
    loaded = []
    try:
        import ctypes
        gdi32 = ctypes.windll.gdi32
    except Exception:
        return loaded
    for _label, family, filename in BUNDLED_FONTS:
        path = os.path.join(fonts_dir, filename)
        if not os.path.isfile(path):
            continue
        try:
            if gdi32.AddFontResourceExW(path, 0x10, None):
                loaded.append(family)
        except Exception:
            pass
    return loaded


_PREFERRED_FONTS = [
    "Microsoft YaHei", "SimHei", "SimSun", "KaiTi", "LiSu", "FangSong",
    "YouYuan", "DengXian", "Microsoft JhengHei", "NSimSun", "STKaiti",
    "STSong", "Arial",
]


def canonical_family(name):
    """任意字体名 -> 可渲染的英文族名（中文名走别名表，未知原样返回）。"""
    if not isinstance(name, str):
        return name
    s = name.strip()
    return FONT_ALIASES.get(s.lower(), s)


def display_label(family):
    """下拉框显示名：楷体 (KaiTi)；无中文别名的只显示族名。"""
    fam = canonical_family(family)
    if fam.lower() in _BUNDLED_BY_FAMILY:
        return _BUNDLED_BY_FAMILY[fam.lower()]
    zh = _ALIAS_REVERSE.get(fam.lower())
    if zh and zh.lower() != fam.lower():
        # 别名表里有 _gb2312 等小写键，显示时还原大写后缀
        zh = zh.replace("_gb2312", "_GB2312").replace(" ui", " UI")
        return f"{zh} ({fam})"
    return fam


def parse_display_label(label):
    """下拉框显示名 -> 实际族名（兼容直接输入中文名/英文名）。"""
    if not isinstance(label, str):
        return label
    s = label.strip()
    if s in _BUNDLED_BY_LABEL:
        return _BUNDLED_BY_LABEL[s]
    m = re.match(r"^.*\(([^()]+)\)$", s)
    if m:
        return canonical_family(m.group(1))
    return canonical_family(s)


def build_font_choices(families):
    """枚举到的字体名 -> [(显示名, 实际族名)]，中英文同字体只留一条。

    常用中文字体置顶，其余按字母序。存入 config 的是实际族名（英文）。
    """
    seen = {}
    for name in families or []:
        if not isinstance(name, str) or not name.strip():
            continue
        fam = canonical_family(name)
        seen.setdefault(fam.lower(), fam)
    pref = [p for p in _PREFERRED_FONTS if p.lower() in seen]
    bundled = [fam for _label, fam, _fn in BUNDLED_FONTS]
    rest = sorted((f for k, f in seen.items()
                   if f not in pref and k not in _BUNDLED_BY_FAMILY),
                  key=str.lower)
    return ([(display_label(f), f) for f in pref]
            + [(label, fam) for label, fam, _fn in BUNDLED_FONTS]
            + [(display_label(f), f) for f in rest])


def resolve_family(requested, available):
    """在已装字体里解析请求字体，返回 (实际族名, 是否找到)。

    中文名先映射英文族名，再与枚举结果（同样映射后）大小写不敏感匹配；
    找不到时返回映射后的名字 + False，调用方应提示回退。
    """
    want = canonical_family(requested or "")
    for name in available or []:
        fam = canonical_family(name)
        if fam.lower() == want.lower():
            return fam, True
    return want, False


def make_tk_font(tkfont, style, scale=1.0, cache=None):
    """创建真正能渲染的 Tk Font 并校验实际族名。

    返回 (font, actual_family, ok, used_bold)。
    楷体/隶书等无粗体字重，带 bold 请求时部分系统会整字体回退默认，
    故实际族名不符时先去掉粗体重试；仍不符则 ok=False（已回退，
    调用方界面提示），font 仍可用（系统默认字体）。
    cache 必须由调用方长期持有，防止 Font 对象被回收后画布丢字体。
    """
    family = canonical_family(style["font_family"])
    size = max(8, int(round(style["font_size"] * scale)))
    attempts = [bool(style["font_bold"])]
    if attempts[0]:
        attempts.append(False)
    font = actual = None
    for bold in attempts:
        key = (family, size, bold)
        if cache is not None and key in cache:
            font = cache[key]
        else:
            font = tkfont.Font(family=family, size=size,
                               weight="bold" if bold else "normal")
            if cache is not None:
                cache[key] = font
        try:
            actual = font.actual("family")
        except Exception:
            actual = family
        if canonical_family(actual or "").lower() == family.lower():
            return font, actual, True, bold
    return font, actual, False, attempts[-1]


def valid_color(value, fallback):
    if isinstance(value, str) and _HEX.match(value.strip()):
        return value.strip().lower()
    return fallback


def clamp(value, lo, hi, fallback):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return fallback
    return max(lo, min(hi, v))


def _original_mode(cfg):
    """原文对照模式：auto/always/never；旧配置 show_original=False 迁移为 never。"""
    mode = (cfg or {}).get("original_mode")
    if mode in ("auto", "always", "never"):
        return mode
    if (cfg or {}).get("show_original") is False:
        return "never"
    return "auto"


def normalize_appearance(cfg):
    """从任意 config dict 提取合法外观设置，非法值回退默认。"""
    cfg = cfg or {}
    d = DEFAULT_APPEARANCE
    family = cfg.get("font_family")
    return {
        # 旧配置可能存了中文名（楷体），统一映射成可渲染的英文族名
        "font_family": canonical_family(family)
                       if isinstance(family, str) and family.strip()
                       else d["font_family"],
        "font_size": int(clamp(cfg.get("font_size", d["font_size"]), 12, 96,
                               d["font_size"])),
        "font_bold": bool(cfg.get("font_bold", d["font_bold"])),
        "text_color": valid_color(cfg.get("text_color"), d["text_color"]),
        "outline_color": valid_color(cfg.get("outline_color"), d["outline_color"]),
        "outline_width": int(clamp(cfg.get("outline_width", d["outline_width"]),
                                   0, 10, d["outline_width"])),
        "bg_color": valid_color(cfg.get("bg_color"), d["bg_color"]),
        "bg_opacity": round(clamp(cfg.get("bg_opacity", d["bg_opacity"]),
                                  0.0, 1.0, d["bg_opacity"]), 2),
        "frame_color": valid_color(cfg.get("frame_color"), d["frame_color"]),
        "show_original": _original_mode(cfg) != "never",
        "original_mode": _original_mode(cfg),
        "swap_line_sizes": bool(cfg.get("swap_line_sizes",
                                        d["swap_line_sizes"])),
        "auto_scale_font": bool(cfg.get("auto_scale_font",
                                        d["auto_scale_font"])),
    }


def outline_offsets(width):
    """描边偏移点集：width<=0 返回空；外圈 8 方向，width>=3 再补内圈。"""
    w = int(width)
    if w <= 0:
        return []
    pts = []
    for r in ([w] if w < 3 else [w, max(1, w // 2)]):
        for dx, dy in ((-r, 0), (r, 0), (0, -r), (0, r),
                       (-r, -r), (-r, r), (r, -r), (r, r)):
            if (dx, dy) not in pts:
                pts.append((dx, dy))
    return pts


def font_tuple(style, scale=1.0):
    size = max(8, int(round(style["font_size"] * scale)))
    return (canonical_family(style["font_family"]), size,
            "bold" if style["font_bold"] else "normal")


def draw_outlined_text(canvas, x, y, text, style, scale=1.0, width=0, tags="sub",
                       font_obj=None):
    """在 canvas 上画带描边文字（居中锚点）。

    font_obj 传 make_tk_font 校验过的 Font 对象（推荐）；不传则用
    font_tuple 元组（族名已映射英文，但无实际渲染校验）。
    """
    font = font_obj if font_obj is not None else font_tuple(style, scale)
    w = int(round(style["outline_width"] * scale))
    for dx, dy in outline_offsets(w):
        canvas.create_text(x + dx, y + dy, text=text, font=font, width=width,
                           justify="center", anchor="center",
                           fill=style["outline_color"], tags=tags)
    canvas.create_text(x, y, text=text, font=font, width=width,
                       justify="center", anchor="center",
                       fill=style["text_color"], tags=tags)


# ---------- v0.7：字幕框拖拽缩放 / 字体自动缩放（纯逻辑，可单测） ----------

def hit_zone(x, y, w, h, margin=RESIZE_MARGIN):
    """鼠标在框内的位置 -> 拖拽区域：n/s/e/w/ne/nw/se/sw 或 move（拖动移动）。"""
    left, right = x <= margin, x >= w - margin
    top, bottom = y <= margin, y >= h - margin
    vert = "n" if top else ("s" if bottom else "")
    horiz = "w" if left else ("e" if right else "")
    zone = vert + horiz
    return zone if zone else "move"


CURSORS = {"n": "size_ns", "s": "size_ns", "e": "size_we", "w": "size_we",
           "ne": "size_ne_sw", "sw": "size_ne_sw",
           "nw": "size_nw_se", "se": "size_nw_se", "move": "fleur"}


def resize_geometry(x, y, w, h, zone, dx, dy):
    """按拖拽区域与位移算新几何 (x,y,w,h)，不小于最小尺寸。

    拖左边/上边时对边固定：宽高被最小尺寸截断时位置同步修正，
    保证右/下边缘不动。
    """
    nx, ny, nw, nh = x, y, w, h
    if "e" in zone:
        nw = w + dx
    if "w" in zone:
        nw = w - dx
        nx = x + dx
    if "s" in zone:
        nh = h + dy
    if "n" in zone:
        nh = h - dy
        ny = y + dy
    if nw < MIN_OVERLAY_W:
        if "w" in zone:
            nx -= MIN_OVERLAY_W - nw
        nw = MIN_OVERLAY_W
    if nh < MIN_OVERLAY_H:
        if "n" in zone:
            ny -= MIN_OVERLAY_H - nh
        nh = MIN_OVERLAY_H
    return int(nx), int(ny), int(nw), int(nh)


def scaled_font_size(base_size, box_w, box_h, base_w, base_h, auto=True):
    """字体随框缩放：按宽高比例的几何平均缩放，拖宽或拖高都有效。

    auto=False 返回手动字号原样。结果限制在 12~120。
    """
    if not auto or base_w <= 0 or base_h <= 0 or box_w <= 0 or box_h <= 0:
        return int(base_size)
    ratio = ((box_w / base_w) * (box_h / base_h)) ** 0.5
    return max(12, min(120, int(round(base_size * ratio))))


def line_scales(show_original, swap):
    """返回 (中文行缩放, 原文行缩放, 中文在上)。

    默认大字=中文翻译、小字=原文；swap 后原文大字在上、中文小字在下；
    隐藏原文时中文独占整框。
    """
    if not show_original:
        return 1.0, 0.0, True
    if swap:
        return 0.5, 1.0, False
    return 1.0, 0.5, True


# ---------- 原文对照自动判断（v0.7） ----------
# 自动模式：原文语言与翻译目标（中文）相同就不显示原文行，避免重复；
# 英/日/韩/俄等外语显示原文小字对照。原文与译文基本相同时也隐藏。

def detect_script_lang(text):
    """按文字系统粗判语言：假名=ja 谚文=ko 西里尔=ru 汉字=zh 拉丁=en。

    日语汉字+假名混合时假名优先判 ja；中文夹少量英文仍判 zh。
    无字母返回 None。
    """
    counts = {"ja": 0, "ko": 0, "ru": 0, "zh": 0, "en": 0}
    for ch in text or "":
        o = ord(ch)
        if 0x3040 <= o <= 0x30FF or 0x31F0 <= o <= 0x31FF:
            counts["ja"] += 1
        elif 0xAC00 <= o <= 0xD7AF or 0x1100 <= o <= 0x11FF:
            counts["ko"] += 1
        elif 0x0400 <= o <= 0x04FF:
            counts["ru"] += 1
        elif 0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF:
            counts["zh"] += 1
        elif ch.isalpha() and o < 0x0250:
            counts["en"] += 1
    if counts["ja"]:
        return "ja"
    best = max(counts, key=counts.get)
    return best if counts[best] else None


def _norm_text(t):
    return "".join(ch.lower() for ch in (t or "") if ch.isalnum())


def texts_essentially_same(a, b):
    """两段文字去掉标点空格后是否基本相同（相等或相似度>=0.9）。"""
    na, nb = _norm_text(a), _norm_text(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    import difflib
    return difflib.SequenceMatcher(None, na, nb).ratio() >= 0.9


def should_show_original(mode, src_text, zh_text, src_lang=None,
                         target_lang="zh"):
    """是否显示原文行。mode=auto/always/never。

    auto：原文为空、与译文基本相同、或原文语言=目标语言（中文语音
    转中文字幕）时隐藏；外语显示。语言未知时按文字系统判断。
    """
    if mode == "never" or not (src_text or "").strip():
        return False
    if mode == "always":
        return True
    if texts_essentially_same(src_text, zh_text):
        return False
    lang = (src_lang or "").strip().lower()
    if lang in ("", "auto", "unknown"):
        lang = detect_script_lang(src_text)
    if lang is None:
        return False
    if lang in ("zh", "yue", "cmn", "zho", "chi") or lang == target_lang:
        return False
    return True

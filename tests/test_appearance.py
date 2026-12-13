"""v0.4 外观设置单测：校验/描边偏移/配置持久化（Linux 可跑）。"""
import json, os, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from appearance import (DEFAULT_APPEARANCE, font_tuple, normalize_appearance,
                        outline_offsets, valid_color)
import config as cfgmod


def test_defaults():
    s = normalize_appearance({})
    assert s == DEFAULT_APPEARANCE
    assert s["text_color"] == "#ffffff" and s["outline_color"] == "#000000"
    assert s["font_bold"] is True and s["font_size"] >= 28


def test_invalid_values_fallback():
    s = normalize_appearance({"text_color": "red", "outline_color": "#12345",
                              "font_size": 9999, "outline_width": -5,
                              "bg_opacity": 7, "font_family": "  "})
    assert s["text_color"] == "#ffffff"
    assert s["outline_color"] == "#000000"
    assert s["font_size"] == 96
    assert s["outline_width"] == 0
    assert s["bg_opacity"] == 1.0
    assert s["font_family"] == "Microsoft YaHei"


def test_custom_values_kept():
    s = normalize_appearance({"font_family": "SimHei", "font_size": 40,
                              "text_color": "#FFEE00", "outline_color": "#112233",
                              "outline_width": 5, "bg_color": "#001122",
                              "bg_opacity": 0.3, "font_bold": False})
    assert s["font_family"] == "SimHei" and s["font_size"] == 40
    assert s["text_color"] == "#ffee00" and s["outline_color"] == "#112233"
    assert s["outline_width"] == 5 and s["bg_opacity"] == 0.3
    assert font_tuple(s) == ("SimHei", 40, "normal")
    assert font_tuple(s, scale=0.5) == ("SimHei", 20, "normal")


def test_outline_offsets():
    assert outline_offsets(0) == []
    assert len(outline_offsets(1)) == 8
    assert len(outline_offsets(2)) == 8
    pts = outline_offsets(4)
    assert len(pts) == 16 and (4, 0) in pts and (2, 2) in pts
    assert valid_color("#aAbBcC", "#000000") == "#aabbcc"
    assert valid_color(None, "#000000") == "#000000"


def test_config_persistence():
    with tempfile.TemporaryDirectory() as td:
        cfgmod.CONFIG_PATH = os.path.join(td, "config.json")
        cfg = cfgmod.load()
        cfg.update(normalize_appearance({"font_family": "KaiTi",
                                         "outline_color": "#ff0000",
                                         "outline_width": 6}))
        cfgmod.save(cfg)
        again = cfgmod.load()
        assert again["font_family"] == "KaiTi"
        assert again["outline_color"] == "#ff0000"
        assert again["outline_width"] == 6
        # 旧版 config.json 缺外观字段时补默认
        with open(cfgmod.CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump({"language": "ja"}, f)
        old = cfgmod.load()
        assert old["language"] == "ja"
        assert normalize_appearance(old)["text_color"] == "#ffffff"




# ---------- v0.6：字体名映射 / 预览彩虹背景 ----------
from appearance import (RAINBOW_STRIPES, build_font_choices, canonical_family,
                        display_label, make_tk_font, parse_display_label,
                        resolve_family)


def test_font_alias_mapping():
    assert canonical_family("楷体") == "KaiTi"
    assert canonical_family("隶书") == "LiSu"
    assert canonical_family("宋体") == "SimSun"
    assert canonical_family("黑体") == "SimHei"
    assert canonical_family("微软雅黑") == "Microsoft YaHei"
    assert canonical_family("KaiTi") == "KaiTi"
    assert canonical_family(" Arial ") == "Arial"
    # 旧配置存中文名，normalize 后变英文族名
    assert normalize_appearance({"font_family": "楷体"})["font_family"] == "KaiTi"
    assert font_tuple(normalize_appearance({"font_family": "隶书"}))[0] == "LiSu"


def test_font_choices_dedupe_and_labels():
    choices = build_font_choices(
        ["楷体", "KaiTi", "隶书", "Microsoft YaHei", "微软雅黑", "Arial", ""])
    values = [v for _, v in choices]
    assert values.count("KaiTi") == 1 and values.count("Microsoft YaHei") == 1
    assert ("楷体 (KaiTi)", "KaiTi") in choices
    assert ("隶书 (LiSu)", "LiSu") in choices
    assert choices[0][1] == "Microsoft YaHei"  # 常用置顶
    assert parse_display_label("楷体 (KaiTi)") == "KaiTi"
    assert parse_display_label("隶书") == "LiSu"
    assert parse_display_label("Arial") == "Arial"
    assert display_label("KaiTi") == "楷体 (KaiTi)"


def test_resolve_family():
    avail = ["楷体", "Microsoft YaHei", "Arial"]
    assert resolve_family("KaiTi", avail) == ("KaiTi", True)
    assert resolve_family("楷体", avail) == ("KaiTi", True)
    assert resolve_family("arial", avail) == ("Arial", True)
    fam, ok = resolve_family("LiSu", avail)
    assert fam == "LiSu" and ok is False


class _FakeFont:
    """模拟 Tk Font：无粗体的字体带 bold 请求时回退默认族名。"""
    NO_BOLD = {"KaiTi", "LiSu"}

    def __init__(self, family, size, weight):
        self.family, self.size, self.weight = family, size, weight

    def actual(self, key):
        assert key == "family"
        if self.weight == "bold" and self.family in self.NO_BOLD:
            return "Microsoft YaHei"  # 系统静默回退
        if self.family == "NoSuchFont":
            return "Microsoft YaHei"
        return self.family


class _FakeTkFont:
    Font = _FakeFont


def test_make_tk_font_bold_fallback():
    style = normalize_appearance({"font_family": "楷体", "font_bold": True})
    font, actual, ok, used_bold = make_tk_font(_FakeTkFont, style, cache={})
    assert ok and actual == "KaiTi" and used_bold is False  # 去粗体后真渲染
    style = normalize_appearance({"font_family": "Microsoft YaHei",
                                  "font_bold": True})
    font, actual, ok, used_bold = make_tk_font(_FakeTkFont, style, cache={})
    assert ok and used_bold is True
    style = normalize_appearance({"font_family": "NoSuchFont"})
    font, actual, ok, used_bold = make_tk_font(_FakeTkFont, style, cache={})
    assert ok is False and actual == "Microsoft YaHei"  # 回退可被界面提示


def test_rainbow_order():
    assert [n for n, _ in RAINBOW_STRIPES] == \
        ["赤", "橙", "黄", "绿", "青", "蓝", "紫"]
    assert len({c for _, c in RAINBOW_STRIPES}) == 7


def test_bundled_qigong_style_fonts():
    from appearance import BUNDLED_FONTS, load_bundled_fonts
    labels = [label for label, _, _ in BUNDLED_FONTS]
    assert "马善政毛笔体（启功风格）" in labels
    assert "志莽行书（启功风格）" in labels
    assert parse_display_label("马善政毛笔体（启功风格）") == "Ma Shan Zheng"
    assert display_label("Zhi Mang Xing") == "志莽行书（启功风格）"
    choices = build_font_choices(["Microsoft YaHei", "Ma Shan Zheng"])
    assert [v for _, v in choices].count("Ma Shan Zheng") == 1
    fonts_dir = os.path.join(os.path.dirname(__file__), "..", "app", "fonts")
    for _label, _fam, fn in BUNDLED_FONTS:
        assert os.path.getsize(os.path.join(fonts_dir, fn)) > 1_000_000
    assert os.path.isfile(os.path.join(fonts_dir, "OFL-MaShanZheng.txt"))
    assert os.path.isfile(os.path.join(fonts_dir, "OFL-ZhiMangXing.txt"))
    if sys.platform != "win32":
        assert load_bundled_fonts(fonts_dir) == []


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn(); print("PASS", name)
    print("all appearance tests passed")

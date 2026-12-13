import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from appearance import (hit_zone, line_scales, normalize_appearance,
                        resize_geometry, scaled_font_size,
                        MIN_OVERLAY_W, MIN_OVERLAY_H)

def test_hit_zone():
    assert hit_zone(400, 85, 800, 170) == "move"
    assert hit_zone(2, 85, 800, 170) == "w"
    assert hit_zone(798, 85, 800, 170) == "e"
    assert hit_zone(400, 2, 800, 170) == "n"
    assert hit_zone(400, 168, 800, 170) == "s"
    assert hit_zone(2, 2, 800, 170) == "nw"
    assert hit_zone(798, 168, 800, 170) == "se"
    assert hit_zone(798, 2, 800, 170) == "ne"
    assert hit_zone(2, 168, 800, 170) == "sw"

def test_resize():
    assert resize_geometry(100, 100, 800, 170, "se", 100, 50) == (100, 100, 900, 220)
    assert resize_geometry(100, 100, 800, 170, "e", -100, 0) == (100, 100, 700, 170)
    # 拖左边缘：右边缘固定
    x, y, w, h = resize_geometry(100, 100, 800, 170, "w", 100, 0)
    assert (x, w, x + w) == (200, 700, 900)
    # 拖上边缘：下边缘固定
    x, y, w, h = resize_geometry(100, 100, 800, 170, "n", 0, 50)
    assert (y, h, y + h) == (150, 120, 270)
    # 最小尺寸截断，拖左时右边缘仍固定
    x, y, w, h = resize_geometry(100, 100, 800, 170, "w", 10000, 0)
    assert w == MIN_OVERLAY_W and x + w == 900
    x, y, w, h = resize_geometry(100, 100, 800, 170, "n", 0, 10000)
    assert h == MIN_OVERLAY_H and y + h == 270
    x, y, w, h = resize_geometry(100, 100, 800, 170, "se", -10000, -10000)
    assert (w, h) == (MIN_OVERLAY_W, MIN_OVERLAY_H)

def test_scaled_font():
    assert scaled_font_size(32, 800, 170, 800, 170) == 32
    assert scaled_font_size(32, 1600, 340, 800, 170) == 64   # 宽高都翻倍
    assert scaled_font_size(32, 1600, 170, 800, 170) == 45   # 只拖宽也变大
    assert scaled_font_size(32, 800, 340, 800, 170) == 45    # 只拖高也变大
    assert scaled_font_size(32, 400, 85, 800, 170) == 16
    assert scaled_font_size(32, 1600, 340, 800, 170, auto=False) == 32
    assert scaled_font_size(96, 8000, 1700, 800, 170) == 120  # 上限
    assert scaled_font_size(32, 0, 0, 800, 170) == 32         # 异常回退

def test_line_scales():
    assert line_scales(True, False) == (1.0, 0.5, True)    # 大中文小原文
    assert line_scales(True, True) == (0.5, 1.0, False)    # 交换
    assert line_scales(False, False) == (1.0, 0.0, True)   # 隐藏原文
    assert line_scales(False, True) == (1.0, 0.0, True)

def test_normalize_new_keys():
    st = normalize_appearance({"frame_color": "#FF0000", "swap_line_sizes": True,
                               "auto_scale_font": False, "show_original": False})
    assert st["frame_color"] == "#ff0000" and st["swap_line_sizes"] is True
    assert st["auto_scale_font"] is False and st["show_original"] is False
    st = normalize_appearance({"frame_color": "red"})  # 非法回退
    assert st["frame_color"] == "#444444" and st["auto_scale_font"] is True


def test_original_auto():
    from appearance import should_show_original as f
    # 中文语音 -> 中文字幕：不显示原文（避免重复）
    assert f("auto", "我们走吧", "我们走吧", src_lang="zh") is False
    assert f("auto", "我们走吧。", "我们走吧", src_lang="auto") is False
    assert f("auto", "我哋走啦", "我们走吧", src_lang="yue") is False
    # 外语 -> 中文：显示原文小字
    assert f("auto", "Let's go", "我们走吧", src_lang="en") is True
    assert f("auto", "行きましょう", "我们走吧", src_lang="ja") is True
    assert f("auto", "갑시다", "我们走吧", src_lang="ko") is True
    assert f("auto", "Пошли", "我们走吧", src_lang="ru") is True
    # 语言未知按文字系统判断
    assert f("auto", "行きましょう", "我们走吧") is True       # 假名
    assert f("auto", "갑시다", "我们走吧") is True            # 谚文
    assert f("auto", "Пошли домой", "我们回家吧") is True     # 西里尔
    assert f("auto", "Hello there", "你好") is True           # 拉丁
    assert f("auto", "你好啊朋友", "你好啊朋友") is False     # 汉字
    assert f("auto", "12345", "12345") is False
    assert f("auto", "", "你好", src_lang="en") is False
    # 原文与译文基本相同：隐藏
    assert f("auto", "OK!", "OK", src_lang="en") is False
    # 始终/不显示
    assert f("always", "我们走吧", "我们走吧", src_lang="zh") is True
    assert f("never", "Let's go", "我们走吧", src_lang="en") is False
    assert f("always", "", "你好") is False

def test_original_mode_migration():
    assert normalize_appearance({})["original_mode"] == "auto"
    assert normalize_appearance({"show_original": False})["original_mode"] == "never"
    assert normalize_appearance({"original_mode": "always",
                                 "show_original": False})["original_mode"] == "always"
    assert normalize_appearance({"original_mode": "bad"})["original_mode"] == "auto"

if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn(); print("ok", name)
    print("all passed")

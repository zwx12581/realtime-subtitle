import os, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from timeline import (MovieClock, merge_segments, parse_clock, format_clock,
                      parse_srt, shift_cues, render_srt)
from subtitle_save import SubtitleSaver


def test_parse_clock():
    assert parse_clock("01:23:45") == 5025
    assert parse_clock("23:45") == 1425
    assert parse_clock("90") == 90
    assert parse_clock("1:99") is None
    assert parse_clock("abc") is None
    assert format_clock(5025) == "01:23:45"


def test_anchor_math_fast_forward():
    c = MovieClock()
    c.set_anchor(0, 600)            # 开始时电影10:00
    assert c.movie_time(60) == (660, 0)
    c.set_anchor(120, 1800)         # 快进到电影30:00
    assert c.movie_time(150) == (1830, 1)   # 快进后30秒=30:30
    assert c.movie_time(60) == (660, 0)     # 旧分段不变


def test_pause_no_drift():
    c = MovieClock()
    c.set_anchor(0, 0)
    c.pause(100); c.resume(400)     # 暂停5分钟
    assert c.movie_time(460)[0] == 160


def test_merge_rewind_replaces():
    entries = [
        (600, 603, "old", "旧句", "en", 0),
        (610, 613, "keep", "保留", "en", 0),
        (601, 604, "new", "新句", "en", 1),   # 倒退重看，与旧句重叠
        (1800, 1803, "ff", "快进后", "en", 2),
    ]
    merged = merge_segments(entries)
    texts = [m[3] for m in merged]
    assert texts == ["新句", "保留", "快进后"], texts
    assert [m[0] for m in merged] == sorted(m[0] for m in merged)


def test_srt_shift():
    cues = parse_srt("1\n00:00:10,000 --> 00:00:12,000\n你好\nhello\n\n"
                     "2\n00:00:01,000 --> 00:00:02,000\n早\n")
    assert len(cues) == 2
    shifted = shift_cues(cues, -2.5)
    assert shifted[0][0] == 7.5
    assert shifted[1][0] == 0.0 and shifted[1][1] >= 0.1
    out = render_srt(shifted)
    assert "00:00:07,500 --> 00:00:09,500" in out


def test_saver_movie_timeline():
    with tempfile.TemporaryDirectory() as d:
        saver = SubtitleSaver(mode="ask", save_dir=d)
        saver.clock.set_anchor(0, 600)
        saver.add(10, 13, "hello", "你好", "en")       # 电影10:10
        saver.clock.set_anchor(100, 1800)              # 快进到30:00
        saver.add(110, 113, "world", "世界", "en")     # 电影30:10
        path, _ = saver.finish(ask_callback=lambda n: True)
        text = open(path, encoding="utf-8").read()
        assert "00:10:10,000" in text and "00:30:10,000" in text, text


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn(); print("PASS", name)
    print("all v0.9 tests passed")

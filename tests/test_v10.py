import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from autosync import PlaybackClock, parse_title_position, AutoSyncEngine, SOURCE_TITLE
from timeline import MovieClock

def test_clock_and_seek():
    c = PlaybackClock()
    assert c.feed(1000, 600, True, 1.0) == "first"
    assert c.feed(1005, 605, True, 1.0) is None
    assert abs(c.position_at(1003) - 603) < 0.01
    # 快进10分钟
    assert c.feed(1006, 1206, True, 1.0) == "seek"
    assert abs(c.position_at(1004) - 604) < 0.01  # 快进前说话仍映射旧位置
    assert abs(c.position_at(1010) - 1210) < 0.01
    assert len(c.seek_events) == 1

def test_pause_rate():
    c = PlaybackClock(); c.feed(0, 100, True, 2.0)
    assert abs(c.position_at(10) - 120) < 0.01  # 2倍速
    assert c.feed(10, 120, False, 2.0) == "pause"
    assert abs(c.position_at(70) - 120) < 0.01  # 暂停不走
    assert c.feed(70, 120, True, 1.0) == "resume"
    assert abs(c.position_at(80) - 130) < 0.01

def test_sentence_mapping_latency():
    # 说话在墙钟1002（电影602），翻译1007才完成，时间轴记602不记607
    c = PlaybackClock(); c.feed(1000, 600, True, 1.0); c.feed(1007, 607, True, 1.0)
    assert abs(c.position_at(1002) - 602) < 0.01

def test_title_parse():
    assert parse_title_position("movie.mkv [00:12:34 / 01:23:45] - PotPlayer") == (754.0, 5025.0)
    assert parse_title_position("12:34 / 23:45 - VLC") == (754.0, 1425.0)
    assert parse_title_position("01:02:03 - mpv") == (3723.0, None)
    assert parse_title_position("普通文档 12:34") is None
    assert parse_title_position("no time here") is None

class FakeSmtc:
    available = True
    def __init__(self, seq): self.seq = list(seq)
    def read(self): return self.seq.pop(0) if self.seq else None

def test_engine_mock_feed_and_anchor():
    events = []
    clock = MovieClock(); t0 = 1000.0
    def on_event(kind, pos, source, wall):
        events.append((kind, pos, source))
        if kind in ("first", "seek", "correct"):
            clock.set_anchor(wall - t0, pos)
    eng = AutoSyncEngine(on_event=on_event,
        smtc=FakeSmtc([(600, True, 1.0), (605, True, 1.0), (1806, True, 1.0)]),
        title_scan=lambda: None)
    eng.scan_once(wall=1000); eng.scan_once(wall=1005); eng.scan_once(wall=1006)
    assert [e[0] for e in events] == ["first", "seek"]
    assert clock.movie_time(4)[0] == 604      # 快进前句子
    assert clock.movie_time(16)[0] == 1816    # 快进后句子自动对齐

def test_engine_title_fallback():
    eng = AutoSyncEngine(smtc=FakeSmtc([]),
        title_scan=lambda: (754.0, "x [00:12:34 / 01:23:45]"))
    assert eng.scan_once(wall=2000) == "first"
    assert eng.last_source == SOURCE_TITLE and eng.last_position == 754.0

if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn(); print("PASS", name)
    print("all v1.0 tests passed")

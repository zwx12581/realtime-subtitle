import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from autosync import (identify_player, parse_player_title, detect_player,
                      scan_title_position, AutoSyncEngine,
                      PLAYER_XFPLAY, PLAYER_POTPLAYER)

# 识别
assert identify_player("xfplay.exe", "电影.mkv - 影音先锋") == PLAYER_XFPLAY
assert identify_player("", "影音先锋") == PLAYER_XFPLAY
assert identify_player("PotPlayerMini64.exe", "movie.mkv - PotPlayer") == PLAYER_POTPLAYER
assert identify_player("", "", "Daum.PotPlayer") == PLAYER_POTPLAYER
assert identify_player("chrome.exe", "YouTube") is None

# 标题解析：无时间属正常
assert parse_player_title("电影.mkv - 影音先锋", PLAYER_XFPLAY) is None
assert parse_player_title("movie.mkv - PotPlayer", PLAYER_POTPLAYER) is None
assert parse_player_title("[00:12:34 / 01:23:45] movie - PotPlayer", PLAYER_POTPLAYER) == (754.0, 5025.0)
assert parse_player_title("电影 00:12:34 影音先锋", PLAYER_XFPLAY) == (754.0, None)
assert parse_player_title("56:78 影音先锋", PLAYER_XFPLAY) is None

# 检测优先影音先锋
wins = [("a.mkv - PotPlayer", "PotPlayerMini64.exe"),
        ("b.mkv - 影音先锋", "xfplay.exe")]
assert detect_player(wins)[0] == PLAYER_XFPLAY
assert detect_player([("x", "chrome.exe")]) == (None, None)

# 标题扫描优先播放器窗口
got = scan_title_position(windows=[("12:00 / 13:00 其他", "a.exe"),
                                   ("[00:01:00 / 00:02:00] m - PotPlayer", "PotPlayerMini64.exe")])
assert got[0] == 60.0, got

# 引擎：SMTC 带播放器名
class FakeSmtc:
    def read(self): return (100.0, True, 1.0, PLAYER_POTPLAYER)
eng = AutoSyncEngine(smtc=FakeSmtc(), title_scan=lambda: None)
eng.scan_once(wall=1000.0)
assert eng.detected_player == PLAYER_POTPLAYER
assert "PotPlayer" in eng.last_source

# 引擎：影音先锋无进度 -> 明确引导，不假装同步
import autosync
orig = autosync.detect_player
autosync.detect_player = lambda windows=None: (PLAYER_XFPLAY, "b.mkv - 影音先锋")
class NoSmtc:
    def read(self): return None
eng2 = AutoSyncEngine(smtc=NoSmtc(), title_scan=lambda: None)
assert eng2.scan_once(wall=1000.0) is None
assert eng2.detected_player == PLAYER_XFPLAY
assert "F8" in eng2.player_hint and "手动校准" in eng2.last_source
assert not eng2.clock.synced
autosync.detect_player = orig
print("test_v12 all passed")

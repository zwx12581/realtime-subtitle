"""自动扫描播放进度对齐字幕（v1.2，影音先锋/PotPlayer 专用优化）。

原理：每 0.7 秒扫描一次播放器当前精确位置——优先 Windows 系统
媒体会话（SMTC，GlobalSystemMediaTransportControlsSessionManager，
经 winsdk 读取；浏览器/多数播放器会把进度报给系统），读不到时
退回解析播放器窗口标题里的时间（如 [00:12:34 / 01:23:45]），
再读不到才靠 v0.9 手动校准。

对齐引擎 PlaybackClock 维护「墙钟时刻 <-> 播放位置」模型：
位置 + 速率 + 播放/暂停。每句字幕按它说话发生的墙钟时刻映射到
当时播放位置记时间轴（不是翻译完成时刻），所以识别/翻译延迟
不会把字幕记晚。扫描位置与模型预测差 >2 秒判定快进/倒退
（seek），自动开新分段重新锚定，保存合并逻辑同 v0.9。
"""
import re
import threading
import time

POLL_INTERVAL_S = 0.7
SEEK_THRESHOLD_S = 2.0
CORRECT_THRESHOLD_S = 0.8
STALL_PAUSE_S = 2.1  # v1.1 位置不前进超过此秒数判定暂停（标题回退/缓冲）

SOURCE_SMTC = "自动-系统媒体会话"
SOURCE_TITLE = "自动-窗口标题"
SOURCE_MANUAL = "手动校准"
SOURCE_NONE = "未同步"


class PlaybackClock:
    """墙钟 -> 播放位置模型。feed 扫描样本，position_at 映射任意时刻。"""

    def __init__(self):
        self.samples = []   # [(wall, position, playing, rate)]
        self.source = SOURCE_NONE
        self.seek_events = []  # [(wall, from_pos, to_pos)]

    def _predict_from(self, sample, wall):
        w, pos, playing, rate = sample
        if playing:
            return pos + max(0.0, wall - w) * (rate or 1.0)
        return pos

    def feed(self, wall, position, playing=True, rate=1.0, source=SOURCE_SMTC):
        """喂一个扫描样本。返回事件: 'first'/'seek'/'correct'/'pause'/'resume'/None。"""
        wall, position = float(wall), max(0.0, float(position))
        rate = float(rate) if rate else 1.0
        event = None
        if not self.samples:
            event = "first"
        else:
            prev = self.samples[-1]
            predicted = self._predict_from(prev, wall)
            diff = position - predicted
            if abs(diff) > SEEK_THRESHOLD_S:
                event = "seek"
                self.seek_events.append((wall, predicted, position))
            elif prev[2] and not playing:
                event = "pause"   # 暂停/恢复优先于漂移修正，避免被掩盖
            elif not prev[2] and playing:
                event = "resume"
            elif abs(diff) > CORRECT_THRESHOLD_S:
                event = "correct"
        self.samples.append((wall, position, bool(playing), rate))
        if len(self.samples) > 7200:  # 约1.4小时样本，够映射整场
            self.samples = self.samples[-7200:]
        self.source = source
        return event

    def position_at(self, wall):
        """任意墙钟时刻的播放位置（说话时刻映射用）。无样本返回 None。"""
        if not self.samples:
            return None
        wall = float(wall)
        chosen = self.samples[0]
        for s in self.samples:
            if s[0] <= wall:
                chosen = s
            else:
                break
        if wall < self.samples[0][0]:
            # 说话在首次扫描之前：按首样本速率回推
            w, pos, playing, rate = self.samples[0]
            return max(0.0, pos - (w - wall) * (rate if playing else 0.0))
        return max(0.0, self._predict_from(chosen, wall))

    @property
    def playing(self):
        return bool(self.samples) and self.samples[-1][2]

    @property
    def synced(self):
        return bool(self.samples)



# ---------- 播放器检测（v1.2：影音先锋 / PotPlayer） ----------
# 调研结论（2026-12-13）：PotPlayer 240618+ 原生支持 SMTC 且时间轴
# 完整（官方更新日志「Added system media transport control function」）；
# 影音先锋（xfplay）无公开 SMTC/IPC 进度接口，窗口标题通常只有
# 文件名+「影音先锋」，仅有记忆播放（关闭时记位置续播）。故影音
# 先锋走：SMTC 若有则用 -> 标题含时间则解析 -> 否则明确提示手动
# 校准（F8），绝不假装同步。
PLAYER_XFPLAY = "影音先锋"
PLAYER_POTPLAYER = "PotPlayer"
_XFPLAY_EXE = ("xfplay", "xmp", "xfplayer")
_POTPLAYER_EXE = ("potplayer",)


def identify_player(exe_name="", title="", app_id=""):
    """由进程名/窗口标题/SMTC 应用标识识别播放器，返回名称或 None。"""
    exe = (exe_name or "").lower()
    aid = (app_id or "").lower()
    t = title or ""
    if any(k in exe for k in _POTPLAYER_EXE) or "potplayer" in aid \
            or t.rstrip().lower().endswith("potplayer") or " - potplayer" in t.lower():
        return PLAYER_POTPLAYER
    if any(k in exe for k in _XFPLAY_EXE) or "xfplay" in aid \
            or "影音先锋" in t:
        return PLAYER_XFPLAY
    return None


def parse_player_title(title, player=None):
    """按播放器解析标题位置。影音先锋/PotPlayer 标题多为
    「文件名 - 播放器名」无时间，返回 None 属正常（走 SMTC/手动）；
    皮肤显示 [当前/总时长] 时可解析。单时间需带播放器标识防误认。"""
    got = parse_title_position(title)
    if got:
        return got
    if player and title:
        # 「文件名 00:12:34 影音先锋」类单时间+播放器名
        low = title.lower()
        if player == PLAYER_XFPLAY and "影音先锋" in title or \
                player == PLAYER_POTPLAYER and "potplayer" in low:
            m = _TIME_TOKEN.search(title)
            if m:
                a, b, c = m.groups()
                if c is not None and int(b) < 60 and int(c) < 60:
                    return float(int(a)*3600+int(b)*60+int(c)), None
                if c is None and int(b) < 60:
                    return float(int(a)*60+int(b)), None
    return None


def read_windows_with_process():
    """Windows: [(标题, exe名)]。非 Windows 返回 []。"""
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:
        return []
    if not hasattr(ctypes, "windll"):
        return []
    out = []
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    proc_type = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def exe_of(hwnd):
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""
        h = kernel32.OpenProcess(0x1000, False, pid.value)  # QUERY_LIMITED
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = wintypes.DWORD(512)
            if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return buf.value.replace("\\", "/").rsplit("/", 1)[-1]
            return ""
        finally:
            kernel32.CloseHandle(h)

    def cb(hwnd, _lparam):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n > 0:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                if buf.value:
                    out.append((buf.value, exe_of(hwnd)))
        return True

    try:
        user32.EnumWindows(proc_type(cb), 0)
    except Exception:
        return []
    return out


def detect_player(windows=None):
    """检测正在运行的影音先锋/PotPlayer，影音先锋优先（用户主用）。
    返回 (player, title) 或 (None, None)。"""
    wins = windows if windows is not None else read_windows_with_process()
    found = {}
    for title, exe in wins:
        pl = identify_player(exe, title)
        if pl and pl not in found:
            found[pl] = title
    for pl in (PLAYER_XFPLAY, PLAYER_POTPLAYER):
        if pl in found:
            return pl, found[pl]
    return None, None

# ---------- 窗口标题时间解析（回退） ----------
_TIME_TOKEN = re.compile(r"(?<!\d)(\d{1,2}):(\d{2})(?::(\d{2}))?(?!\d)")
_PLAYER_HINTS = ("potplayer", "vlc", "mpv", "kmplayer", "gom", "mpc",
                 "media player", "播放器", "bilibili", "youtube")


def parse_title_position(title):
    """从窗口标题解析 (当前秒, 总时长秒或None)，解析不到返回 None。

    支持 '[00:12:34 / 01:23:45]'、'12:34 / 1:23:45'、单个时间
    （需标题含播放器提示词，避免误认时钟/文件名里的时间）。
    """
    if not title:
        return None
    tokens = []
    for m in _TIME_TOKEN.finditer(title):
        a, b, c = m.groups()
        if c is not None:
            if int(b) >= 60 or int(c) >= 60:
                continue
            tokens.append(int(a) * 3600 + int(b) * 60 + int(c))
        else:
            if int(b) >= 60:
                continue
            tokens.append(int(a) * 60 + int(b))
    if len(tokens) >= 2:
        cur, total = tokens[0], tokens[1]
        if 0 <= cur <= total + 5 and total > 0:
            return float(cur), float(total)
        return None
    if len(tokens) == 1:
        low = title.lower()
        if any(h in low for h in _PLAYER_HINTS):
            return float(tokens[0]), None
    return None


def read_window_titles():
    """Windows: 枚举可见窗口标题。非 Windows 返回 []。"""
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:
        return []
    if not hasattr(ctypes, "windll"):
        return []
    titles = []
    user32 = ctypes.windll.user32
    proc_type = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _lparam):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n > 0:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                if buf.value:
                    titles.append(buf.value)
        return True

    try:
        user32.EnumWindows(proc_type(cb), 0)
    except Exception:
        return []
    return titles


def scan_title_position(titles=None, windows=None):
    # v1.2 优先影音先锋/PotPlayer 窗口标题
    wins = windows
    if wins is None and titles is None:
        wins = read_windows_with_process()
    if wins:
        ordered = sorted(wins, key=lambda w: 0 if identify_player(w[1], w[0]) else 1)
        for title, exe in ordered:
            got = parse_player_title(title, identify_player(exe, title))
            if got:
                return got[0], title
        return None
    for t in (titles or []):
        got = parse_title_position(t)
        if got:
            return got[0], t
    return None


# ---------- SMTC 系统媒体会话 ----------
class SmtcReader:
    """经 winsdk 读 GlobalSystemMediaTransportControlsSessionManager。

    winsdk 是 cp312 win_amd64 官方轮子，打包内置。导入失败/无会话
    时 read() 返回 None，上层退回标题解析，绝不假装同步。
    """

    def __init__(self):
        self._mgr = None
        self.available = False
        self.error = ""
        try:
            from winsdk.windows.media.control import (  # noqa
                GlobalSystemMediaTransportControlsSessionManager)
            self._cls = GlobalSystemMediaTransportControlsSessionManager
            self.available = True
        except Exception as e:
            self.error = str(e)

    async def _read_async(self):
        if self._mgr is None:
            self._mgr = await self._cls.request_async()
        session = self._mgr.get_current_session()
        # v1.2 优先影音先锋/PotPlayer 会话（用户主用这两款）
        try:
            for s in self._mgr.get_sessions():
                app_id = ""
                try:
                    app_id = s.source_app_user_model_id or ""
                except Exception:
                    pass
                if identify_player(app_id=app_id):
                    info = s.get_playback_info()
                    if info and int(info.playback_status) in (4, 5):
                        session = s
                        break
        except Exception:
            pass
        if session is None:
            for s in self._mgr.get_sessions():
                info = s.get_playback_info()
                if info and int(info.playback_status) == 4:  # Playing
                    session = s
                    break
        if session is None:
            return None
        timeline = session.get_timeline_properties()
        info = session.get_playback_info()
        if timeline is None:
            return None
        position = timeline.position.total_seconds()
        # SMTC position 是上次更新时刻的位置，last_updated_time 补偿
        try:
            from datetime import datetime, timezone
            updated = timeline.last_updated_time
            age = (datetime.now(timezone.utc) - updated).total_seconds()
            playing = info is not None and int(info.playback_status) == 4
            rate = 1.0
            if info is not None and info.playback_rate:
                rate = float(info.playback_rate)
            if playing and 0 <= age < 3600:
                position += age * rate
        except Exception:
            playing = True
            rate = 1.0
        player = None
        try:
            player = identify_player(
                app_id=session.source_app_user_model_id or "")
        except Exception:
            pass
        return position, playing, rate, player

    def read(self):
        """-> (position_s, playing, rate) 或 None。同步阻塞，线程里调用。"""
        if not self.available:
            return None
        import asyncio
        try:
            return asyncio.run(self._read_async())
        except Exception as e:
            self.error = str(e)
            self._mgr = None
            return None


class AutoSyncEngine:
    """轮询扫描线程：SMTC 优先，标题回退。事件回调 on_event(kind, pos, source)。"""

    def __init__(self, on_event=None, smtc=None, title_scan=None,
                 poll_s=POLL_INTERVAL_S):
        self.clock = PlaybackClock()
        self.on_event = on_event
        self.smtc = smtc if smtc is not None else SmtcReader()
        self.title_scan = title_scan or scan_title_position
        self.poll_s = poll_s
        self.enabled = True
        self.manual_override = False
        self._stop = threading.Event()
        self._thread = None
        self.last_position = None
        self.last_source = SOURCE_NONE
        self.playing = True          # 有效播放状态（含位置不前进判定）
        self._advance_pos = None     # 上次位置前进时的位置/墙钟
        self._advance_wall = None
        self.detected_player = None  # v1.2 影音先锋/PotPlayer
        self.player_hint = ""

    def scan_once(self, wall=None):
        wall = time.time() if wall is None else wall
        got, source = None, SOURCE_NONE
        r = self.smtc.read() if self.smtc else None
        if r is not None:
            got = r[:3]
            player = r[3] if len(r) > 3 else None
            source = SOURCE_SMTC + (f"（{player}）" if player else "")
            if player:
                self.detected_player = player
        else:
            t = self.title_scan()
            if t is not None:
                got, source = (t[0], True, 1.0), SOURCE_TITLE
        if got is None:
            # v1.2 读不到进度时仍检测播放器，给明确引导而非假装同步
            try:
                pl, _t = detect_player()
            except Exception:
                pl = None
            self.detected_player = pl
            if pl == PLAYER_XFPLAY:
                self.player_hint = ("已检测到影音先锋：它不向系统报告播放进度，"
                                    "请在开始/快进后按 F8 手动校准（填播放器显示的时间）")
                self.last_source = "影音先锋（无进度接口，待手动校准）"
            elif pl == PLAYER_POTPLAYER:
                self.player_hint = ("已检测到 PotPlayer 但未读到进度：请升级到 "
                                    "240618 或更新版（原生支持系统媒体控制），或按 F8 手动校准")
                self.last_source = "PotPlayer（未读到进度，待手动校准）"
            else:
                self.player_hint = ""
            return None
        self.player_hint = ""
        position, playing, rate = got
        # v1.1 暂停判定补强：SMTC 状态 paused 直接判暂停；标题回退读不到
        # 状态（恒为播放中），靠位置不前进判定——位置停住超过
        # STALL_PAUSE_S 秒视为暂停/缓冲，恢复前进即恢复。
        if playing:
            if (self._advance_pos is None
                    or position > self._advance_pos + 0.05
                    or position < self._advance_pos - SEEK_THRESHOLD_S):
                self._advance_pos, self._advance_wall = position, wall
            elif wall - (self._advance_wall or wall) >= STALL_PAUSE_S:
                playing = False
        else:
            self._advance_pos, self._advance_wall = position, wall
        self.playing = playing
        event = self.clock.feed(wall, position, playing, rate, source)
        self.last_position, self.last_source = position, source
        if event and self.on_event and not self.manual_override:
            self.on_event(event, position, source, wall)
            if event == "first" and not playing:
                # 一开始就暂停：补发 pause 事件冻结字幕生成
                self.on_event("pause", position, source, wall)
        return event

    def _run(self):
        while not self._stop.wait(self.poll_s):
            if self.enabled:
                try:
                    self.scan_once()
                except Exception:
                    pass

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
            try:
                self.scan_once()
            except Exception:
                pass

    def stop(self):
        self._stop.set()

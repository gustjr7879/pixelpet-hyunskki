"""세션 이름 조회 + 해당 터미널 창/탭으로 이동."""
import ctypes
import glob
import json
import os
import random
import re
import subprocess
import threading
import time
from ctypes import wintypes

import proctree

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.GetConsoleWindow.restype = wintypes.HWND
_u32 = ctypes.windll.user32
_u32.GetWindow.restype = wintypes.HWND
_u32.GetWindow.argtypes = [wintypes.HWND, ctypes.c_uint]

APP_DIR = os.path.dirname(os.path.abspath(__file__))
CODEX_INDEX = os.path.join(os.path.expanduser("~"), ".codex", "session_index.jsonl")
DEFAULT_TITLES = {"claude code", "claude", "windows powershell", "powershell", "command prompt", ""}


def clean_title(t):
    """'✳ 작업 이름' / '◑ 작업 이름' 처럼 앞에 붙는 상태 기호 제거."""
    t = re.sub(r"^[^\w(\[]+", "", t or "").strip()
    return "" if t.lower() in DEFAULT_TITLES else t


_con_lock = threading.Lock()  # 한 프로세스는 한 번에 콘솔 하나에만 붙을 수 있다


def console_info(pid):
    """claude 프로세스의 콘솔에 잠깐 붙어서 (터미널 제목, 터미널 창 hwnd) 를 얻는다."""
    with _con_lock:
        return _console_info(pid)


ZERO_WIDTH = "​‌‍⁠"


def invisible_mark():
    """화면에 보이지 않는 폭 0 문자로 만든 고유 표식."""
    n = random.getrandbits(24)
    return "⁠" + "".join(ZERO_WIDTH[(n >> (2 * i)) & 3] for i in range(12))


def _swap_title(pid, make_new):
    """콘솔 제목을 make_new(현재 제목) 으로 바꾸고 이전 제목을 돌려준다 (None 이면 안 바꿈)."""
    with _con_lock:
        _k32.FreeConsole()
        if not _k32.AttachConsole(pid):
            return None
        try:
            buf = ctypes.create_unicode_buffer(1024)
            _k32.GetConsoleTitleW(buf, 1024)
            new = make_new(buf.value)
            if new is not None:
                _k32.SetConsoleTitleW(new)
            return buf.value
        finally:
            _k32.FreeConsole()


def add_title_mark(pid, mark):
    """보이는 제목은 그대로 두고 끝에 보이지 않는 표식만 붙인다."""
    return _swap_title(pid, lambda cur: cur + mark)


def remove_title_mark(pid, mark):
    """표식이 아직 붙어 있으면 떼어낸다 (그사이 Claude 가 제목을 새로 썼으면 건드리지 않음)."""
    _swap_title(pid, lambda cur: cur.replace(mark, "") if mark in cur else None)


def _console_info(pid):
    title, hwnd = "", None
    _k32.FreeConsole()
    if not _k32.AttachConsole(pid):
        return title, hwnd
    try:
        buf = ctypes.create_unicode_buffer(1024)
        _k32.GetConsoleTitleW(buf, 1024)
        title = buf.value
        con = _k32.GetConsoleWindow()
        if con:
            owner = _u32.GetWindow(con, 4)  # GW_OWNER → Windows Terminal 창
            # VS Code의 pseudoconsole에는 화면에 보이지 않는 소유자 창이 있을 수 있다.
            hwnd = next((h for h in (owner, con) if h and _u32.IsWindowVisible(h)), None)
    finally:
        _k32.FreeConsole()
    return title, hwnd


def visible_windows():
    """(pid, hwnd) 목록. VS Code는 한 프로세스가 여러 창을 소유할 수 있다."""
    out = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _l):
        if _u32.IsWindowVisible(h) and _u32.GetWindowTextLengthW(h) > 0 and not _u32.GetWindow(h, 4):
            p = wintypes.DWORD()
            _u32.GetWindowThreadProcessId(h, ctypes.byref(p))
            out.append((p.value, h))
        return True

    _u32.EnumWindows(cb, 0)
    return out


def visible_windows_by_pid():
    out = {}
    for pid, hwnd in visible_windows():
        out.setdefault(pid, hwnd)
    return out


def ancestor_window(pid, cwd=""):
    """콘솔 창이 없을 때(VS Code 터미널 등): 조상 프로세스 중 창을 가진 프로세스의 창."""
    wins = visible_windows()
    for p, name in proctree.ancestors(pid)[1:]:
        candidates = [hwnd for owner, hwnd in wins if owner == p]
        if len(candidates) == 1:
            return candidates[0]
        if candidates and name in ("code.exe", "code - insiders.exe"):
            # 터미널의 cwd가 하위 폴더여도 가장 가까운 프로젝트 이름부터 비교한다.
            for part in reversed(re.split(r"[\\/]+", cwd.rstrip("\\/"))):
                if not part or part.endswith(":"):
                    continue
                matches = [h for h in candidates if part.casefold() in
                           [t.strip().casefold() for t in re.split(r" [—-] ", window_text(h))]]
                if len(matches) == 1:
                    return matches[0]
                if matches:
                    return None   # 같은 이름의 창은 임의로 선택하지 않는다.
            return None
        if candidates:
            return candidates[0]
    return None


def codex_thread_name(thread_id):
    try:
        with open(CODEX_INDEX, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 200_000))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    for line in reversed(lines):
        if thread_id in line:
            try:
                return json.loads(line).get("thread_name") or ""
            except ValueError:
                continue
    return ""


# ── 데스크톱 앱 (Claude / Codex) ──
# Claude 데스크톱 앱은 세션마다 local_*.json 을 남기고, 그 안의 cliSessionId 가 훅의 session_id 와 같다
_LAD = os.environ.get("LOCALAPPDATA", "")
CLAUDE_DESKTOP_SESSIONS = [
    os.path.join(_LAD, "Claude-Data", "claude_*", "claude-code-sessions", "*", "*", "local_*.json"),  # Store 설치
    os.path.join(os.environ.get("APPDATA", ""), "Claude", "claude-code-sessions", "*", "*", "local_*.json"),
]
_desktop_index, _desktop_scanned = {}, 0.0


def claude_desktop_session(cli_sid):
    """훅의 Claude 세션 id → 데스크톱 앱 세션 id (local_...). 데스크톱 앱 세션이 아니면 ""."""
    global _desktop_scanned
    if not cli_sid:
        return ""
    if cli_sid not in _desktop_index and time.time() - _desktop_scanned > 3:
        _desktop_scanned = time.time()
        for pattern in CLAUDE_DESKTOP_SESSIONS:
            for path in glob.glob(pattern):
                try:
                    with open(path, encoding="utf-8") as f:
                        d = json.load(f)
                except (OSError, ValueError):
                    continue
                if not isinstance(d, dict):
                    continue
                # 이어하기 등으로 CLI 세션 id 가 바뀔 수 있어 마지막 응답의 id 도 같이 기억한다
                for cli in (d.get("cliSessionId"), d.get("lastAssistantCliSessionId")):
                    if cli:
                        _desktop_index[cli] = os.path.basename(path)[:-5]
    return _desktop_index.get(cli_sid, "")


def app_window(exe, cmd_has=""):
    """exe 프로세스(명령줄에 cmd_has 포함)가 가진 보이는 최상위 창."""
    procs = proctree.snapshot()
    for pid, hwnd in visible_windows_by_pid().items():
        if procs.get(pid, (0, ""))[1] == exe and (not cmd_has or cmd_has in proctree.process_info(pid)[0]):
            return hwnd
    return None


def open_desktop(url, hwnd=None):
    """데스크톱 앱의 딥링크로 세션을 열고 창을 앞으로 가져온다."""
    try:
        os.startfile(url)
    except OSError:
        return False
    if hwnd:
        focus(hwnd)
    return True


def window_text(hwnd):
    buf = ctypes.create_unicode_buffer(512)
    _u32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def focus(hwnd, tab_title="", pid=None):
    """창을 앞으로 가져오고, Windows Terminal 탭을 전환한다.

    pid(claude 프로세스)가 있으면 그 콘솔 제목 끝에 보이지 않는 표식을 잠깐 붙여 탭을 정확히 찾는다
    → 보이는 세션 이름은 그대로이고, 'Claude Code' 그대로이거나 같은 이름의 탭이 여럿이어도 동작.
    """
    if not hwnd or not _u32.IsWindow(hwnd):
        return False
    if _u32.IsIconic(hwnd):
        _u32.ShowWindow(hwnd, 9)  # SW_RESTORE
    _u32.SetForegroundWindow(hwnd)
    if _u32.GetForegroundWindow() != hwnd:  # 포커스 잠금 우회: Alt 키 한 번
        _u32.keybd_event(0x12, 0, 0, 0)
        _u32.keybd_event(0x12, 0, 2, 0)
        _u32.SetForegroundWindow(hwnd)
    want = clean_title(tab_title)
    if _u32.GetForegroundWindow() != hwnd:
        return False
    cls = ctypes.create_unicode_buffer(256)
    _u32.GetClassNameW(hwnd, cls, 256)
    # VS Code의 편집기 탭을 터미널 탭으로 오인하지 않도록 WT에만 적용한다.
    if (pid or want) and cls.value == "CASCADIA_HOSTING_WINDOW_CLASS":
        threading.Thread(target=_select_tab, args=(hwnd, want, pid), daemon=True).start()
    return True


def _select_tab(hwnd, want, pid):
    mark = ""
    if pid:
        mark = invisible_mark()
        orig = add_title_mark(pid, mark)
        if orig is None:
            mark = ""
        elif clean_title(orig):
            want = clean_title(orig)
    if not (mark or want):
        return
    env = dict(os.environ, PP_HWND=str(int(hwnd)), PP_MARK=mark, PP_TABS=want)
    try:
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                        "-File", os.path.join(APP_DIR, "select_tab.ps1")],
                       env=env, timeout=10, creationflags=0x08000000)
    except Exception:
        pass
    finally:
        if mark:
            remove_title_mark(pid, mark)

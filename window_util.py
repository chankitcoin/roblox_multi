"""หาหน้าต่างของโปรเซส ดึงขึ้นมาด้านหน้า และกดปุ่ม"""
import ctypes
import ctypes.wintypes as wt
import time

u32 = ctypes.WinDLL("user32", use_last_error=True)

SW_RESTORE = 9
SW_MINIMIZE = 6
VK_MENU = 0x12
KEYEVENTF_KEYUP = 0x2
KEYEVENTF_SCANCODE = 0x8
INPUT_KEYBOARD = 1

WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
u32.EnumWindows.argtypes = [WNDENUMPROC, wt.LPARAM]
u32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
u32.IsWindowVisible.argtypes = [wt.HWND]
u32.IsWindow.argtypes = [wt.HWND]
u32.IsIconic.argtypes = [wt.HWND]
u32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
u32.SetForegroundWindow.argtypes = [wt.HWND]
u32.BringWindowToTop.argtypes = [wt.HWND]
u32.GetWindowTextLengthW.argtypes = [wt.HWND]
u32.GetWindow.argtypes = [wt.HWND, wt.UINT]
u32.GetWindow.restype = wt.HWND
u32.GetForegroundWindow.restype = wt.HWND


# ---- SendInput ----
class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _U(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _U)]


u32.SendInput.argtypes = [wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int]


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]


def main_window(pid):
    """หน้าต่างหลัก (มองเห็นได้ มีชื่อ ไม่มี owner) ของ pid"""
    found = []

    def cb(hwnd, _):
        p = wt.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
        if p.value == pid and u32.IsWindowVisible(hwnd) and u32.GetWindowTextLengthW(hwnd) > 0 \
                and not u32.GetWindow(hwnd, 4):  # GW_OWNER
            found.append(hwnd)
        return True

    u32.EnumWindows(WNDENUMPROC(cb), 0)
    return found[0] if found else None


def minimize_when_ready(pid, timeout=40, settle=2.0):
    """รอจนหน้าต่างของ pid ขึ้น แล้วพับลง (คืน True ถ้าพับได้)"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        hwnd = main_window(pid)
        if hwnd:
            time.sleep(settle)  # ให้ Roblox สร้างหน้าต่างเสร็จก่อน
            hwnd = main_window(pid) or hwnd
            if not u32.IsIconic(hwnd):
                u32.ShowWindow(hwnd, SW_MINIMIZE)
            return True
        time.sleep(0.5)
    return False


def main_windows(pids):
    """{pid: หน้าต่างหลัก} ของหลายโปรเซสใน EnumWindows รอบเดียว (pid ที่ไม่มีหน้าต่างจะไม่อยู่ในผล)"""
    want, found = set(pids), {}

    def cb(hwnd, _):
        p = wt.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
        if p.value in want and p.value not in found and u32.IsWindowVisible(hwnd) \
                and u32.GetWindowTextLengthW(hwnd) > 0 and not u32.GetWindow(hwnd, 4):  # GW_OWNER
            found[p.value] = hwnd
        return True

    u32.EnumWindows(WNDENUMPROC(cb), 0)
    return found


def _bring_front(hwnd):
    # Windows ไม่ยอมให้โปรแกรมเบื้องหลังแย่งโฟกัส ถ้าโปรแกรมเราเป็นคนส่ง input ล่าสุดจะยอม
    # ใช้การขยับเมาส์ 0 พิกเซล (ไม่ใช้ Alt เพราะปล่อย Alt แล้วหน้าต่างเข้าโหมดเมนู กินปุ่มถัดไป)
    move = INPUT(0, _U(mi=MOUSEINPUT(0, 0, 0, 0x0001, 0, 0)))  # INPUT_MOUSE, MOUSEEVENTF_MOVE
    u32.SendInput(1, ctypes.byref(move), ctypes.sizeof(INPUT))
    u32.BringWindowToTop(hwnd)
    return bool(u32.SetForegroundWindow(hwnd))


def focus(pid):
    hwnd = main_window(pid)
    if not hwnd:
        raise LookupError(f"ไม่พบหน้าต่างของ PID {pid}")
    if u32.IsIconic(hwnd):
        u32.ShowWindow(hwnd, SW_RESTORE)
    return _bring_front(hwnd)


def show_many(pids, show=True):
    """แสดง (คืนจอที่พับไว้และดึงขึ้นหน้า) หรือพับหลายจอพร้อมกัน — คืนจำนวนจอที่ทำได้"""
    wins = main_windows(pids)
    for pid in pids:
        hwnd = wins.get(pid)
        if not hwnd:
            continue
        if show:
            if u32.IsIconic(hwnd):
                u32.ShowWindow(hwnd, SW_RESTORE)
            _bring_front(hwnd)
        elif not u32.IsIconic(hwnd):
            u32.ShowWindow(hwnd, SW_MINIMIZE)
    return len(wins)


u32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
u32.SendMessageTimeoutW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPCWSTR, wt.UINT, wt.UINT, ctypes.POINTER(ctypes.c_size_t)]
WM_SETTEXT = 0x000C
SMTO_ABORTIFHUNG = 0x0002


def set_title(pid, title):
    """ตั้งชื่อหน้าต่างของ pid (ถ้ายังไม่ตรง) ใช้ timeout กันจอที่ค้างทำให้โปรแกรมค้างตาม"""
    hwnd = main_window(pid)
    if not hwnd:
        return False
    buf = ctypes.create_unicode_buffer(256)
    u32.GetWindowTextW(hwnd, buf, 256)
    if buf.value == title:
        return True
    res = ctypes.c_size_t()
    return bool(u32.SendMessageTimeoutW(hwnd, WM_SETTEXT, 0, title, SMTO_ABORTIFHUNG, 500, ctypes.byref(res)))


def press_scancode(scan, hold=0.06):
    """กดปุ่มด้วย scan code (Roblox อ่านปุ่มแบบ scan code)"""
    down = INPUT(INPUT_KEYBOARD, _U(ki=KEYBDINPUT(0, scan, KEYEVENTF_SCANCODE, 0, 0)))
    up = INPUT(INPUT_KEYBOARD, _U(ki=KEYBDINPUT(0, scan, KEYEVENTF_SCANCODE | KEYEVENTF_KEYUP, 0, 0)))
    u32.SendInput(1, ctypes.byref(down), ctypes.sizeof(INPUT))
    time.sleep(hold)
    u32.SendInput(1, ctypes.byref(up), ctypes.sizeof(INPUT))


def user_idle_seconds():
    """ผู้ใช้ไม่ได้แตะเมาส์/คีย์บอร์ดมากี่วินาที"""
    info = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
    u32.GetLastInputInfo(ctypes.byref(info))
    return (ctypes.windll.kernel32.GetTickCount() - info.dwTime) / 1000.0


def nudge_windows(pids, scans, on_each=None):
    """สลับไปทีละจอ กดปุ่ม แล้วกลับไปหน้าต่างเดิม (จอที่ย่ออยู่จะถูกย่อกลับ)"""
    prev = u32.GetForegroundWindow()
    done = []
    try:
        for pid in pids:
            hwnd = main_window(pid)
            if not hwnd:
                continue
            was_min = bool(u32.IsIconic(hwnd))
            if was_min:
                u32.ShowWindow(hwnd, SW_RESTORE)
                time.sleep(0.25)
            _bring_front(hwnd)
            time.sleep(0.3)
            if u32.GetForegroundWindow() == hwnd:
                for sc in scans:
                    press_scancode(sc)
                    time.sleep(0.12)
                done.append(pid)
            if was_min:
                u32.ShowWindow(hwnd, SW_MINIMIZE)
            if on_each:
                on_each(pid)
    finally:
        if prev and u32.IsWindow(prev):
            _bring_front(prev)
    return done

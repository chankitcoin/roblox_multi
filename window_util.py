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


class WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [("length", wt.UINT), ("flags", wt.UINT), ("showCmd", wt.UINT),
                ("ptMinPosition", wt.POINT), ("ptMaxPosition", wt.POINT), ("rcNormalPosition", wt.RECT)]


u32.GetWindowPlacement.argtypes = [wt.HWND, ctypes.POINTER(WINDOWPLACEMENT)]
u32.SetWindowPlacement.argtypes = [wt.HWND, ctypes.POINTER(WINDOWPLACEMENT)]
u32.SystemParametersInfoW.argtypes = [wt.UINT, wt.UINT, ctypes.c_void_p, wt.UINT]
SW_SHOWNORMAL, SW_SHOWMINNOACTIVE = 1, 7


def work_area():
    """พื้นที่จอหลักที่ไม่รวม taskbar (left, top, right, bottom)"""
    r = wt.RECT()
    u32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)  # SPI_GETWORKAREA
    return r.left, r.top, r.right, r.bottom


def cell_rect(index, w, h, cols=2, rows=2):
    """ช่องที่ index (0, 1, 2, ...) ในตาราง cols x rows ที่มุมซ้ายบนของจอ เช่น 2x2:
    0 = ซ้ายบน, 1 = ขวาบน, 2 = ซ้ายล่าง, 3 = ขวาล่าง (เกินจำนวนช่องวนกลับมาที่ช่องแรก)"""
    left, top, _, _ = work_area()
    i = max(0, index) % (cols * rows)
    return left + (i % cols) * w, top + (i // cols) * h, w, h


def place_window(pid, rect, minimize=False):
    """ตั้งหน้าต่างเป็นขนาดปกติ (ไม่ขยายเต็มจอ) ตาม rect=(x, y, w, h) แล้วพับลงถ้า minimize
    ใช้ SetWindowPlacement จึงจำขนาดไว้ แม้จอพับอยู่ พอกดแสดงจอจะขึ้นมาเป็นขนาดนี้"""
    hwnd = main_window(pid)
    if not hwnd:
        return False
    wp = WINDOWPLACEMENT()
    wp.length = ctypes.sizeof(WINDOWPLACEMENT)
    u32.GetWindowPlacement(hwnd, ctypes.byref(wp))
    x, y, w, h = rect
    wp.rcNormalPosition = wt.RECT(x, y, x + w, y + h)
    wp.flags = 0
    wp.showCmd = SW_SHOWMINNOACTIVE if minimize else SW_SHOWNORMAL
    return bool(u32.SetWindowPlacement(hwnd, ctypes.byref(wp)))


def prepare_when_ready(pid, rect=None, minimize=True, timeout=40, settle=2.0):
    """รอจนหน้าต่างของ pid ขึ้น แล้วย่อเป็นจอเล็กตาม rect (ถ้ามี) และ/หรือพับลง — คืน True ถ้าเจอหน้าต่าง"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if main_window(pid):
            time.sleep(settle)  # ให้ Roblox สร้างหน้าต่างเสร็จ (และขยายเต็มจอเองตามค่า StartMaximized) ก่อน
            if rect:
                place_window(pid, rect, minimize)
            elif minimize:
                hwnd = main_window(pid)
                if hwnd and not u32.IsIconic(hwnd):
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


WM_SYSCOMMAND, SC_CLOSE = 0x0112, 0xF060
u32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]


def request_close(pids):
    """สั่งปิดหน้าต่างหลักแบบกดปุ่ม X (SC_CLOSE) ให้ Roblox ปิดตัวเองแบบปกติ คืน pid ที่ส่งได้
    Roblox มักเมินคำสั่งครั้งแรก ผู้เรียกต้องส่งซ้ำจนกว่าโปรเซสจะจบ"""
    sent = []
    for pid, hwnd in main_windows(pids).items():
        if u32.PostMessageW(hwnd, WM_SYSCOMMAND, SC_CLOSE, 0):
            sent.append(pid)
    return sent


WM_QUIT = 0x0012
u32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]
u32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]


def quit_tray(pids):
    """สั่งโปรเซสเบื้องหลัง (tray) ของ Roblox ให้ออกแบบปกติ: ส่ง WM_QUIT ไปที่เธรดของไอคอนในถาด
    (ทดสอบ 13/12: ออกเองใน 1-2 วินาที และเปิดจอใหม่ต่อได้ไม่ค้าง ต่างจาก taskkill /F ที่ทำให้ Roblox ค้าง)
    คืน pid ที่ส่งได้ — โปรเซสที่เพิ่งเริ่มอาจยังไม่มีไอคอน (~1-5 วินาที) ให้ลองใหม่ทีหลัง"""
    want, tids = set(pids), {}
    buf = ctypes.create_unicode_buffer(64)

    def cb(hwnd, _):
        p = wt.DWORD()
        tid = u32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
        if p.value in want and u32.GetClassNameW(hwnd, buf, 64) and buf.value == "SystrayIcon":
            tids[p.value] = tid
        return True

    u32.EnumWindows(WNDENUMPROC(cb), 0)
    return [pid for pid, tid in tids.items() if u32.PostThreadMessageW(tid, WM_QUIT, 0, 0)]

"""หาหน้าต่างของโปรเซส แล้วดึงขึ้นมาด้านหน้า"""
import ctypes
import ctypes.wintypes as wt

u32 = ctypes.WinDLL("user32", use_last_error=True)

SW_RESTORE = 9
VK_MENU = 0x12
KEYEVENTF_KEYUP = 0x2

WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
u32.EnumWindows.argtypes = [WNDENUMPROC, wt.LPARAM]
u32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
u32.IsWindowVisible.argtypes = [wt.HWND]
u32.IsIconic.argtypes = [wt.HWND]
u32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
u32.SetForegroundWindow.argtypes = [wt.HWND]
u32.BringWindowToTop.argtypes = [wt.HWND]
u32.GetWindowTextLengthW.argtypes = [wt.HWND]
u32.GetWindow.argtypes = [wt.HWND, wt.UINT]
u32.GetWindow.restype = wt.HWND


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


def focus(pid):
    hwnd = main_window(pid)
    if not hwnd:
        raise LookupError(f"ไม่พบหน้าต่างของ PID {pid}")
    if u32.IsIconic(hwnd):
        u32.ShowWindow(hwnd, SW_RESTORE)
    # Windows ไม่ยอมให้โปรแกรมเบื้องหลังแย่งโฟกัส การกด Alt หนึ่งครั้งก่อนจะทำให้ยอม
    u32.keybd_event(VK_MENU, 0, 0, 0)
    u32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
    u32.BringWindowToTop(hwnd)
    return bool(u32.SetForegroundWindow(hwnd))

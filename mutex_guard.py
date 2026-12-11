"""ถือ ROBLOX_singletonMutex ไว้เองตลอดเวลาที่เซิร์ฟเวอร์ทำงาน

เหตุผล (จาก log ของ Roblox):
  - Roblox จอที่ได้ Mutex จะเป็น "จอหลัก" และคอยรอ ROBLOX_singletonEvent
  - เมื่อจอหลักปิด (ออกจากเกม/หลุด/ถูกเตะ) Mutex จะถูกส่งต่อ (WAIT_ABANDONED) ให้จออื่น
  - จอที่ได้ Mutex ต่อจะพยายามรอ Event แล้วเจอ "Access is denied" -> ปิดตัวเอง -> ส่งต่อเป็นทอดๆ
ถ้าโปรแกรมนี้ถือ Mutex เอง จะไม่มีจอ Roblox ไหนเป็นจอหลัก จึงไม่มีการปิดต่อกันเป็นทอดๆ
"""
import ctypes
import ctypes.wintypes as wt
import threading
import time

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateMutexW.restype = wt.HANDLE
k32.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
k32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
k32.WaitForSingleObject.restype = wt.DWORD

MUTEX_NAME = "ROBLOX_singletonMutex"
WAIT_OBJECT_0, WAIT_ABANDONED, WAIT_TIMEOUT = 0x0, 0x80, 0x102

state = {"held": False, "since": None, "error": None}
_handle = {"h": None}

ntdll = ctypes.WinDLL("ntdll")


class _CLIENT_ID(ctypes.Structure):
    _fields_ = [("pid", ctypes.c_size_t), ("tid", ctypes.c_size_t)]


def owner_pid():
    """PID ของโปรเซสที่ถือ Mutex อยู่ (None ถ้าไม่มีใครถือ/ถามไม่ได้)
    ใช้บอกผู้ใช้ว่าจอไหนแย่ง Mutex ไป: ปิดแค่จอนั้นจอเดียว เราก็ได้ Mutex คืน"""
    h = _handle["h"]
    if not h:
        return None
    cid, ret = _CLIENT_ID(), ctypes.c_ulong()
    # MutantOwnerInformation = 1 (มีตั้งแต่ Windows 10)
    if ntdll.NtQueryMutant(wt.HANDLE(h), 1, ctypes.byref(cid), ctypes.sizeof(cid), ctypes.byref(ret)) != 0:
        return None
    return cid.pid or None


def _worker():
    h = _handle["h"] = k32.CreateMutexW(None, False, MUTEX_NAME)
    if not h:
        state["error"] = f"CreateMutex ล้มเหลว (error {ctypes.get_last_error()})"
        return
    while True:
        # รอแบบไม่มีกำหนด: ถ้ามีจอ Roblox ถืออยู่ จะได้ทันทีที่จอนั้นปิด
        # (Roblox รอทีละ 250ms แล้ววนใหม่ ส่วนเรารอค้างไว้ในคิวตลอด จึงมักได้ก่อน)
        state["error"] = None
        r = k32.WaitForSingleObject(h, 0xFFFFFFFF)
        if r in (WAIT_OBJECT_0, WAIT_ABANDONED):
            state.update(held=True, since=time.strftime("%H:%M:%S"), error=None)
            # ถือไว้ตลอด: Mutex เป็นของเธรดนี้ ถ้าเธรดจบ Mutex จะถูกปล่อย จึงต้องไม่จบ
            while True:
                time.sleep(3600)
        elif r != WAIT_TIMEOUT:
            state["error"] = f"WaitForSingleObject ล้มเหลว (0x{r:X}, error {ctypes.get_last_error()})"
            time.sleep(5)


def start():
    threading.Thread(target=_worker, name="roblox-mutex-guard", daemon=True).start()

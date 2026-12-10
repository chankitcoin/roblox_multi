"""ปิด handle ROBLOX_singletonEvent ในโปรเซส Roblox (ทำแบบเดียวกับ Close Handle ใน procexp.exe)

หลักการ: ไล่ดู handle ทั้งระบบด้วย NtQuerySystemInformation -> เลือกของ PID ที่ต้องการ
-> ดึงชื่อ object -> ถ้าตรงกับ singleton ให้ DuplicateHandle(..., DUPLICATE_CLOSE_SOURCE)
ซึ่งเป็นการปิด handle ฝั่งโปรเซสปลายทาง
"""
import ctypes
import ctypes.wintypes as wt
import subprocess
import csv
import io

ntdll = ctypes.WinDLL("ntdll")
k32 = ctypes.WinDLL("kernel32", use_last_error=True)

TARGET_NAMES = ("ROBLOX_singletonEvent", "ROBLOX_singletonMutex")
PROCESS_NAME = "RobloxPlayerBeta.exe"

SystemExtendedHandleInformation = 64
ObjectNameInformation = 1
ObjectTypeInformation = 2
STATUS_INFO_LENGTH_MISMATCH = 0xC0000004
PROCESS_DUP_HANDLE = 0x0040
DUPLICATE_CLOSE_SOURCE = 0x1
DUPLICATE_SAME_ACCESS = 0x2


class HANDLE_ENTRY(ctypes.Structure):
    _fields_ = [
        ("Object", ctypes.c_void_p),
        ("UniqueProcessId", ctypes.c_size_t),
        ("HandleValue", ctypes.c_size_t),
        ("GrantedAccess", wt.ULONG),
        ("CreatorBackTraceIndex", wt.USHORT),
        ("ObjectTypeIndex", wt.USHORT),
        ("HandleAttributes", wt.ULONG),
        ("Reserved", wt.ULONG),
    ]


class UNICODE_STRING(ctypes.Structure):
    _fields_ = [("Length", wt.USHORT), ("MaximumLength", wt.USHORT), ("Buffer", ctypes.c_void_p)]


ntdll.NtQuerySystemInformation.restype = ctypes.c_ulong
ntdll.NtQueryObject.restype = ctypes.c_ulong
k32.OpenProcess.restype = wt.HANDLE
k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
k32.GetCurrentProcess.restype = wt.HANDLE
k32.DuplicateHandle.argtypes = [wt.HANDLE, wt.HANDLE, wt.HANDLE, ctypes.POINTER(wt.HANDLE), wt.DWORD, wt.BOOL, wt.DWORD]
k32.CloseHandle.argtypes = [wt.HANDLE]


def _system_handles():
    size = 0x100000
    while True:
        buf = ctypes.create_string_buffer(size)
        ret = ctypes.c_ulong(0)
        status = ntdll.NtQuerySystemInformation(SystemExtendedHandleInformation, buf, size, ctypes.byref(ret))
        if status == STATUS_INFO_LENGTH_MISMATCH:
            size = max(size * 2, ret.value + 0x10000)
            continue
        if status != 0:
            raise OSError(f"NtQuerySystemInformation failed: 0x{status:08X}")
        break
    count = ctypes.c_size_t.from_buffer(buf, 0).value
    offset = ctypes.sizeof(ctypes.c_size_t) * 2
    arr = (HANDLE_ENTRY * count).from_buffer(buf, offset)
    return buf, arr  # คืน buf ไว้ด้วยเพื่อไม่ให้หน่วยความจำถูกเก็บกวาด


def _query_unicode(handle, info_class):
    size = 0x1000
    buf = ctypes.create_string_buffer(size)
    ret = ctypes.c_ulong(0)
    status = ntdll.NtQueryObject(handle, info_class, buf, size, ctypes.byref(ret))
    if status != 0:
        return None
    us = UNICODE_STRING.from_buffer(buf, 0)
    if not us.Buffer or not us.Length:
        return ""
    return ctypes.wstring_at(us.Buffer, us.Length // 2)


def find_singleton_handles(pid):
    """คืน list ของ (handle_value, ชนิด, ชื่อ object) ที่ตรงกับ singleton ในโปรเซส pid"""
    res = find_singleton_handles_many([pid])[pid]
    if isinstance(res, Exception):
        raise res
    return res


def find_singleton_handles_many(pids):
    """เหมือน find_singleton_handles แต่หลายโปรเซสพร้อมกัน: อ่านตาราง handle ของทั้งเครื่องแค่รอบเดียว
    (ตารางมีเป็นแสน handle การไล่อ่านใหม่ทุกจอทำให้หน้าเว็บช้า)
    คืน {pid: list หรือ Exception ถ้าเปิดโปรเซสนั้นไม่ได้}"""
    _buf, entries = _system_handles()
    by_pid = {pid: [] for pid in pids}
    for e in entries:
        lst = by_pid.get(e.UniqueProcessId)
        if lst is not None:
            lst.append((e.HandleValue, e.ObjectTypeIndex))
    type_cache = {}  # {ObjectTypeIndex: ชื่อชนิด} เป็นค่าเดียวกันทั้งระบบ ใช้ร่วมกันได้ทุกโปรเซส
    return {pid: _singletons_in(pid, values, type_cache) for pid, values in by_pid.items()}


def _singletons_in(pid, handles, type_cache):
    hproc = k32.OpenProcess(PROCESS_DUP_HANDLE, False, pid)
    if not hproc:
        return PermissionError(f"OpenProcess({pid}) ล้มเหลว (error {ctypes.get_last_error()}) — ลองรันแบบ Administrator")
    found = []
    me = k32.GetCurrentProcess()
    try:
        for hv, tidx in handles:
            if type_cache.get(tidx, "Event") not in ("Event", "Mutant"):
                continue  # รู้ชนิดแล้วว่าไม่ใช่ ไม่ต้องดึง handle มาดู
            dup = wt.HANDLE()
            if not k32.DuplicateHandle(hproc, wt.HANDLE(hv), me, ctypes.byref(dup), 0, False, DUPLICATE_SAME_ACCESS):
                continue
            try:
                tname = type_cache.get(tidx)
                if tname is None:
                    tname = type_cache[tidx] = _query_unicode(dup, ObjectTypeInformation) or ""
                # ดึงชื่อเฉพาะ Event/Mutant (ดึงชื่อของ File/Pipe อาจค้างได้)
                if tname not in ("Event", "Mutant"):
                    continue
                name = _query_unicode(dup, ObjectNameInformation)
                if name and name.endswith(TARGET_NAMES):
                    found.append((hv, tname, name))
            finally:
                k32.CloseHandle(dup)
    finally:
        k32.CloseHandle(hproc)
    return found


def close_singleton(pid, names=("ROBLOX_singletonEvent",)):
    """ปิด handle singleton ของ pid (ค่าเริ่มต้นปิดเฉพาะ Event แบบเดียวกับที่ทำใน procexp)"""
    handles = [h for h in find_singleton_handles(pid) if h[2].endswith(tuple(names))]
    hproc = k32.OpenProcess(PROCESS_DUP_HANDLE, False, pid)
    if not hproc:
        raise PermissionError(f"OpenProcess({pid}) ล้มเหลว (error {ctypes.get_last_error()})")
    closed = []
    try:
        for hv, tname, name in handles:
            ok = k32.DuplicateHandle(hproc, wt.HANDLE(hv), None, None, 0, False, DUPLICATE_CLOSE_SOURCE)
            if ok:
                closed.append({"handle": hex(hv), "type": tname, "name": name})
    finally:
        k32.CloseHandle(hproc)
    return closed


PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
ProcessCommandLineInformation = 60
_cmdline_cache = {}


def get_cmdline(pid):
    """อ่าน command line ของโปรเซส (cache ตาม pid เพราะไม่เปลี่ยน)"""
    if pid in _cmdline_cache:
        return _cmdline_cache[pid]
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return None
    try:
        size = 0x4000
        buf = ctypes.create_string_buffer(size)
        ret = ctypes.c_ulong(0)
        status = ntdll.NtQueryInformationProcess(wt.HANDLE(h), ProcessCommandLineInformation, buf, size, ctypes.byref(ret))
        if status != 0:
            return None
        us = UNICODE_STRING.from_buffer(buf, 0)
        cmd = ctypes.wstring_at(us.Buffer, us.Length // 2) if us.Buffer else ""
    finally:
        k32.CloseHandle(h)
    _cmdline_cache[pid] = cmd
    return cmd


k32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]


def get_exe_path(pid):
    """path เต็มของไฟล์ exe ของโปรเซส (ใช้ดูว่าจอนั้นเป็น Roblox เวอร์ชันไหน)"""
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return None
    try:
        size = wt.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        return buf.value if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)) else None
    finally:
        k32.CloseHandle(h)


k32.GetProcessTimes.argtypes = [wt.HANDLE] + [ctypes.POINTER(wt.FILETIME)] * 4


def get_proc_info(pid):
    """(parent pid, เวลาเริ่มโปรเซสแบบ FILETIME) — ใช้ตามว่าจอที่ Roblox รีสตาร์ทเองมาจากจอไหน"""
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return None, None
    try:
        pbi = (ctypes.c_size_t * 6)()  # PROCESS_BASIC_INFORMATION, ช่องที่ 5 = InheritedFromUniqueProcessId
        ret = ctypes.c_ulong(0)
        ppid = pbi[5] if ntdll.NtQueryInformationProcess(wt.HANDLE(h), 0, pbi, ctypes.sizeof(pbi), ctypes.byref(ret)) == 0 else None
        t = [wt.FILETIME() for _ in range(4)]
        ct = (t[0].dwHighDateTime << 32 | t[0].dwLowDateTime) if k32.GetProcessTimes(h, *map(ctypes.byref, t)) else None
        return ppid, ct
    finally:
        k32.CloseHandle(h)


def list_roblox():
    out = subprocess.run(
        ["tasklist", "/FI", f"IMAGENAME eq {PROCESS_NAME}", "/FO", "CSV", "/NH"],
        capture_output=True, text=True, creationflags=0x08000000,
    ).stdout
    procs = []
    for row in csv.reader(io.StringIO(out)):
        if len(row) >= 5 and row[0].lower() == PROCESS_NAME.lower():
            procs.append({"pid": int(row[1]), "memory": row[4]})
    alive = {p["pid"] for p in procs}
    for pid in list(_cmdline_cache):
        if pid not in alive:
            del _cmdline_cache[pid]
    return procs


if __name__ == "__main__":
    for p in list_roblox():
        try:
            print(p["pid"], find_singleton_handles(p["pid"]))
        except Exception as ex:
            print(p["pid"], "ERROR", ex)

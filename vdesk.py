"""ย้ายหน้าต่างไป Virtual Desktop ของ Windows (Win+Tab)

Windows ไม่มีช่องทางมาตรฐานให้ย้ายหน้าต่างของโปรแกรมอื่นข้าม Desktop จึงใช้ pyvda
ซึ่งเรียกช่องทางภายในของ Windows (รองรับ Windows 10 และ 11)
ถ้าไม่ได้ติดตั้ง pyvda ส่วนอื่นของโปรแกรมยังทำงานได้ตามปกติ แค่ใช้ฟีเจอร์นี้ไม่ได้
"""
import threading

try:
    import comtypes
    from pyvda import AppView, VirtualDesktop, get_virtual_desktops
    ERROR = None
except Exception as ex:  # ไม่ได้ติดตั้ง หรือ Windows รุ่นนี้ไม่รองรับ
    ERROR = f"ใช้ Virtual Desktop ไม่ได้: {ex} (ติดตั้งด้วย pip install pyvda)"

# ถือไว้ตอนยืมหน้าต่างมา Desktop ปัจจุบันชั่วคราว (กัน AFK) ระบบจัดจออัตโนมัติจะได้ไม่ย้ายกลับระหว่างนั้น
lock = threading.RLock()
_tls = threading.local()


def _com():
    """COM ต้องเริ่มในทุก thread ที่เรียกใช้"""
    if ERROR:
        raise RuntimeError(ERROR)
    if not getattr(_tls, "ready", False):
        comtypes.CoInitialize()
        _tls.ready = True


def info():
    """{"count": จำนวน Desktop, "current": Desktop ที่เปิดดูอยู่} หรือ {"error": ...}"""
    try:
        _com()
        return {"count": len(get_virtual_desktops()), "current": VirtualDesktop.current().number}
    except Exception as ex:
        return {"error": str(ex)}


def desktop_of(hwnd):
    """เลข Desktop (เริ่มที่ 1) ของหน้าต่าง หรือ None ถ้าหาไม่ได้"""
    try:
        _com()
        return AppView(hwnd).desktop.number
    except Exception:
        return None


def desktops_of(hwnds):
    """{hwnd: เลข Desktop} ของหลายหน้าต่างในครั้งเดียว (เร็วกว่าเรียก desktop_of ทีละอัน)"""
    try:
        _com()
        ids = {d.id: d.number for d in get_virtual_desktops()}
    except Exception:
        return {}
    out = {}
    for h in hwnds:
        try:
            out[h] = ids.get(AppView(h).desktop_id)
        except Exception:
            out[h] = None
    return out


def ensure_count(n):
    """สร้าง Desktop เพิ่มจนมีอย่างน้อย n อัน"""
    _com()
    while len(get_virtual_desktops()) < n:
        VirtualDesktop.create()


def move(hwnd, n):
    _com()
    ensure_count(n)
    AppView(hwnd).move(VirtualDesktop(n))


def go(n):
    _com()
    VirtualDesktop(n).go()


def borrow(hwnd):
    """ย้ายหน้าต่างมา Desktop ปัจจุบันชั่วคราว คืนเลข Desktop เดิม (None ถ้าอยู่ Desktop นี้อยู่แล้ว หรือใช้ไม่ได้)"""
    try:
        _com()
        view = AppView(hwnd)
        if view.is_on_current_desktop() or view.is_pinned():
            return None
        home = view.desktop.number
        view.move(VirtualDesktop.current())
        return home
    except Exception:
        return None


def give_back(hwnd, home):
    if home:
        try:
            move(hwnd, home)
        except Exception:
            pass

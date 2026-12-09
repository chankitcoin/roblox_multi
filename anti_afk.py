"""กัน AFK 20 นาทีของ Roblox

Roblox เตะผู้เล่นที่ไม่มีการกดปุ่ม/ขยับเมาส์ 20 นาที จอที่ผู้ใช้ไม่ได้แตะจึงโดนเตะ
ระบบนี้สลับไปทีละจอทุก N นาที กดปุ่มที่ไม่กระทบเกม แล้วกลับไปหน้าต่างเดิม
และจะรอให้ผู้ใช้ว่าง (ไม่แตะเมาส์/คีย์บอร์ด) ก่อน เพื่อไม่ให้หน้าต่างกระโดดตอนกำลังพิมพ์
"""
import random
import threading
import time

import window_util as wu

# scan code ของปุ่ม
KEYS = {
    "zoom": {"label": "ซูมเข้า-ออก (I แล้ว O)", "scans": [0x17, 0x18]},   # ตัวละครไม่ขยับ
    "space": {"label": "กระโดด (Space)", "scans": [0x39]},
}
IDLE_NEEDED = 5        # วินาทีที่ผู้ใช้ต้องว่างก่อนเริ่มสลับจอ
FORCE_AFTER = 120      # ถ้าเลยกำหนดไปเกินนี้ จะทำเลยแม้ผู้ใช้ไม่ว่าง (กันโดนเตะ)

state = {"enabled": True, "interval": 15, "key": "zoom", "lastRun": None, "nextDue": None,
         "running": False, "lastCount": 0}
_lock = threading.Lock()
_run_now = threading.Event()


def configure(enabled=None, interval=None, key=None):
    with _lock:
        if enabled is not None:
            state["enabled"] = bool(enabled)
        if interval is not None:
            state["interval"] = max(3, min(18, int(interval)))  # ต้องน้อยกว่า 20 นาที
        if key in KEYS:
            state["key"] = key
        _schedule()


def _schedule():
    jitter = random.uniform(-30, 30)
    state["nextDue"] = time.time() + state["interval"] * 60 + jitter


def run_now():
    _run_now.set()


def public_state():
    s = dict(state)
    s["nextIn"] = max(0, int(s["nextDue"] - time.time())) if s["nextDue"] and s["enabled"] else None
    s["keys"] = {k: v["label"] for k, v in KEYS.items()}
    return s


def _loop(get_pids, is_busy, log):
    with _lock:
        _schedule()
    while True:
        forced = _run_now.wait(3)
        _run_now.clear()
        due = state["enabled"] and time.time() >= state["nextDue"]
        if not (forced or due) or is_busy():
            continue
        overdue = time.time() - state["nextDue"]
        if not forced and wu.user_idle_seconds() < IDLE_NEEDED and overdue < FORCE_AFTER:
            continue  # รอผู้ใช้ว่างก่อน
        pids = get_pids()
        if not pids:
            with _lock:
                _schedule()
            continue
        state["running"] = True
        try:
            done = wu.nudge_windows(pids, KEYS[state["key"]]["scans"])
            state["lastRun"] = time.strftime("%H:%M:%S")
            state["lastCount"] = len(done)
            log(f"กัน AFK: กดปุ่มแล้ว {len(done)}/{len(pids)} จอ")
        except Exception as ex:
            log(f"กัน AFK ผิดพลาด: {ex}")
        finally:
            state["running"] = False
            with _lock:
                _schedule()


def start(get_pids, is_busy, log, settings=None):
    if settings:
        configure(settings.get("enabled"), settings.get("interval"), settings.get("key"))
    threading.Thread(target=_loop, args=(get_pids, is_busy, log), name="anti-afk", daemon=True).start()

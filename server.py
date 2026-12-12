"""Roblox Multi — หน้าควบคุมผ่านเว็บ  http://127.0.0.1:8787"""
import glob
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import accounts
import anti_afk
import handle_closer as hc
import mutex_guard
import window_util

HOST, PORT = "127.0.0.1", 8787
HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS = os.path.join(HERE, "settings.json")

state = {"auto": True, "log": [], "queue": None, "waitVerify": None}
# เพิ่มทุกครั้งที่กด ปิดทุกจอ: คิวที่เริ่มก่อนหน้านั้นต้องหยุด ไม่เปิดจอใหม่ขึ้นมาอีก
queue_gen = [0]


class QueueCancelled(Exception):
    pass
done_pids = set()
lock = threading.Lock()


def log(msg):
    with lock:
        state["log"].insert(0, time.strftime("%H:%M:%S ") + msg)
        del state["log"][100:]
    print(msg)


close_lock = threading.Lock()


def close_pid(pid):
    # ทีละเธรด: ถ้าสองเธรดปิด handle เดียวกัน handle นั้นอาจถูก Roblox เอาไปใช้ใหม่แล้วโดนปิดผิดตัว
    with close_lock:
        closed = hc.close_singleton(pid)
    if closed:
        done_pids.add(pid)
        log(f"PID {pid}: ปิด {closed[0]['name'].split(chr(92))[-1]} แล้ว")
    return closed


def account_slots():
    """ลำดับจอ = ลำดับของบัญชีในรายการ (1, 2, 3, ...) ตามที่ลากเรียงในหน้าเว็บ"""
    return {a["userId"]: i + 1 for i, a in enumerate(accounts.list_accounts())}


PIDS = os.path.join(HERE, "pids.json")  # {pid: [เวลาเริ่มโปรเซส, userId]}
pid_lock = threading.Lock()


def account_for_pid(pid):
    """หาบัญชีของจอ: จาก browsertrackerid ก่อน ถ้าไม่มี (Roblox รีสตาร์ทจอเองเป็น --launch-to-tray)
    ให้ตามไปดูโปรเซสแม่ที่เคยรู้บัญชีไว้แล้ว"""
    with pid_lock:
        try:
            with open(PIDS, encoding="utf-8") as f:
                known = json.load(f)
        except Exception:
            known = {}
        ppid, ct = hc.get_proc_info(pid)
        acc = accounts.account_for_cmdline(hc.get_cmdline(pid))
        uid = acc["userId"] if acc else None
        if uid is None:
            rec = known.get(str(pid))
            if rec and ct and rec[0] == ct:
                uid = rec[1]
            elif ppid and ct:
                prec = known.get(str(ppid))
                if prec and prec[0] and prec[0] <= ct:  # แม่ต้องเริ่มก่อนลูก (กัน PID ถูกใช้ซ้ำ)
                    uid = prec[1]
        if uid is not None and ct and known.get(str(pid)) != [ct, uid]:
            known[str(pid)] = [ct, uid]
            known = dict(list(known.items())[-300:])
            with open(PIDS, "w", encoding="utf-8") as f:
                json.dump(known, f)
    if acc or uid is None:
        return acc
    return next((a for a in accounts.list_accounts() if a["userId"] == uid), None)


def remember_pid(pid, uid):
    """จดว่าจอ pid เป็นของบัญชี uid (ใช้กับจอที่ command line ไม่มีข้อมูลบัญชี)"""
    _, ct = hc.get_proc_info(pid)
    if not ct:
        return
    with pid_lock:
        try:
            with open(PIDS, encoding="utf-8") as f:
                known = json.load(f)
        except Exception:
            known = {}
        known[str(pid)] = [ct, uid]
        known = dict(list(known.items())[-300:])
        with open(PIDS, "w", encoding="utf-8") as f:
            json.dump(known, f)


def label_windows():
    """ใส่เลขลำดับจอในชื่อหน้าต่าง Roblox เช่น "Roblox #3 · username" (เห็นใน taskbar / Alt+Tab)"""
    slots = account_slots()
    for p in hc.list_roblox():
        acc = account_for_pid(p["pid"])
        if acc and acc["userId"] in slots:
            try:
                window_util.set_title(p["pid"], f"Roblox #{slots[acc['userId']]} · {acc['username']}")
            except Exception:
                pass


_tray_seen = {}


def _sweep_tray():
    """ปิดโปรเซสเบื้องหลังที่ค้างอยู่เกิน 10 วินาที (เช่น Roblox เปิดเองตอนเปิดเครื่อง หรือปิดจอจากปุ่ม X ของ Roblox)
    ไม่ทำระหว่างกำลังเปิดจอ: Roblox อาจกำลังส่งเกมเข้าโปรเซสนั้นอยู่"""
    now = time.time()
    pids = tray_pids()
    for pid in list(_tray_seen):
        if pid not in pids:
            del _tray_seen[pid]
    for pid in pids:
        _tray_seen.setdefault(pid, now)
    if state["queue"] or accounts.login_state.get("running") or now - _last_launch[0] < 30:
        return
    old = [pid for pid in pids if now - _tray_seen[pid] >= 10]
    if not old or not tray_lock.acquire(blocking=False):
        return
    try:
        old = [pid for pid in tray_pids() if pid in old]  # เช็คใหม่ในล็อก: อาจถูกส่งเกมเข้าไปแล้ว
        if old and time.time() - _last_launch[0] >= HANDOFF_GAP and window_util.quit_tray(old):
            log(f"ปิดโปรเซสเบื้องหลังของ Roblox {len(old)} ตัว")
    finally:
        tray_lock.release()


def auto_loop():
    while True:
        try:
            label_windows()
        except Exception:
            pass
        if state["auto"]:
            try:
                alive = {p["pid"] for p in hc.list_roblox()}
                done_pids.intersection_update(alive)
                for pid in alive - done_pids:
                    try:
                        close_pid(pid)
                    except Exception as ex:
                        log(f"PID {pid}: {ex}")
                        done_pids.add(pid)  # กันวนแจ้ง error ซ้ำ
            except Exception as ex:
                log(f"auto: {ex}")
        time.sleep(2)


def load_settings():
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"target": ""}


def save_settings(s):
    with open(SETTINGS, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=2)


def list_groups():
    """กลุ่มบัญชี [{id, name, userIds}] — ตัดบัญชีที่ถูกลบไปแล้วออก เรียงสมาชิกตามลำดับจอ"""
    slots = account_slots()
    return [{"id": g["id"], "name": g["name"],
             "userIds": sorted((u for u in g.get("userIds", []) if u in slots), key=slots.get)}
            for g in load_settings().get("groups", [])]


def edit_groups(fn):
    s = load_settings()
    groups = s.get("groups", [])
    result = fn(groups)
    save_settings({**s, "groups": groups})
    return result


def find_group(groups, gid):
    g = next((g for g in groups if g["id"] == gid), None)
    if not g:
        raise ValueError("ไม่พบกลุ่มนี้")
    return g


class UpdatePending(Exception):
    pass


_ver_cache = {"t": 0, "v": None}


def latest_version():
    """เวอร์ชัน Roblox ล่าสุดที่ Roblox ปล่อย (cache 60 วินาที) — None ถ้าเช็คไม่ได้"""
    if time.time() - _ver_cache["t"] > 60:
        try:
            with urllib.request.urlopen("https://clientsettings.roblox.com/v2/client-version/WindowsPlayer", timeout=5) as r:
                _ver_cache["v"] = (json.loads(r.read()).get("clientVersionUpload") or "").lower() or None
        except Exception:
            pass  # เช็คไม่ได้ ใช้ค่าเดิม
        _ver_cache["t"] = time.time()
    return _ver_cache["v"]


def launcher_version():
    """เวอร์ชันที่ลิงก์ roblox-player: จะเปิด (อ่านจาก registry) — None ถ้าอ่านไม่ได้"""
    import winreg
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(root, r"Software\Classes\roblox-player\shell\open\command") as k:
                m = re.search(r"\\(version-[0-9a-f]+)\\", winreg.QueryValue(k, None) or "", re.I)
                if m:
                    return m.group(1).lower()
        except OSError:
            pass
    return None


def _installed_newer(launcher, latest):
    """ตัวที่ลิงก์เปิดติดตั้งทีหลังเวอร์ชันที่เว็บ Roblox บอก = Roblox อัปเดตเสร็จแล้ว แต่เว็บยังบอกเวอร์ชันเก่า
    (เคยเจอ: อัปเดตลงเครื่องระหว่างเปิดจอ แล้วโปรแกรมหยุดคิวเพราะคิดว่าต้องอัปเดต) เปิดได้เลยไม่มีจอถูกปิด"""
    if not launcher:
        return False
    roots = [os.path.expandvars(r"%LOCALAPPDATA%\Roblox\Versions"), r"C:\Program Files (x86)\Roblox\Versions",
             r"C:\Program Files\Roblox\Versions"]

    def created(v):
        for r in roots:
            exe = os.path.join(r, v, "RobloxPlayerBeta.exe")
            if os.path.exists(exe):
                return os.path.getctime(exe)
        return None
    a, b = created(launcher), created(latest)
    return a is not None and (b is None or a > b)


def update_blocker():
    """ถ้าเปิดจอใหม่แล้ว Roblox จะต้องอัปเดตก่อน (ตัวที่ลิงก์เปิดไม่ใช่เวอร์ชันล่าสุด) และมีจอเปิดอยู่ คืนข้อความเตือน
    — ตัวอัปเดตของ Roblox จะปิดจอที่เปิดอยู่ทั้งหมด
    ถ้าตัวที่ลิงก์เปิดเป็นเวอร์ชันล่าสุดแล้ว เปิดได้เลย แม้บางจอจะยังเป็นเวอร์ชันเก่า (ไม่มีการอัปเดต จึงไม่มีจอถูกปิด)"""
    latest = latest_version()
    if not latest:
        return None
    launcher = launcher_version()
    if launcher is None:
        # อ่าน registry ไม่ได้: ใช้วิธีเดิม ดูว่ามีจอที่ไม่ใช่เวอร์ชันล่าสุดไหม
        vers = {(re.search(r"\\(version-[0-9a-f]+)\\", hc.get_exe_path(p["pid"]) or "", re.I) or [None, None])[1]
                for p in hc.list_roblox()}
        launcher = latest if not vers - {latest, None} else None
    n = len(hc.list_roblox())
    if launcher != latest and n and not _installed_newer(launcher, latest):
        return (f"Roblox มีอัปเดตใหม่ ({latest}) — ถ้าเปิดจอใหม่ตอนนี้ ตัวอัปเดตของ Roblox จะปิดจอที่เปิดอยู่ทั้ง {n} จอ "
                f"ให้ปิดทุกจอแล้วเปิดใหม่ หรือกดเปิดต่อถ้ายอมให้จอเดิมปิด")
    return None


# Roblox ไม่ยอมให้หน้าต่างเล็กกว่า 816x638 (สั่งเล็กกว่านี้จะถูกขยายเป็นขนาดนี้ แล้วจอที่เรียงไว้จะซ้อนกัน)
WINDOW_SIZES = ("816x638", "1024x768", "1280x720")


def small_window_setting():
    """{"enabled": bool, "size": "800x600"} — ย่อจอที่เปิดใหม่เป็นหน้าต่างเล็ก (Roblox ตั้งค่าเริ่มเป็นเต็มจอ)"""
    sw = load_settings().get("smallWindow") or {}
    size = sw.get("size") if sw.get("size") in WINDOW_SIZES else WINDOW_SIZES[0]
    return {"enabled": sw.get("enabled", True), "size": size}


def window_size():
    return tuple(map(int, small_window_setting()["size"].split("x")))


def layout_rect(user_id):
    """ตำแหน่งจอของบัญชี: เรียง 2x2 ที่มุมซ้ายบนตามลำดับในกลุ่ม (กลุ่มแรกที่บัญชีอยู่)
    ถ้าไม่อยู่กลุ่มไหน ใช้ลำดับจอแทน (จอ 1-4, 5-8, ... ใช้ช่องเดียวกัน)"""
    w, h = window_size()
    g = next((g for g in list_groups() if user_id in g["userIds"]), None)
    index = g["userIds"].index(user_id) if g else (account_slots().get(user_id) or 1) - 1
    return window_util.cell_rect(index, w, h)


ROBLOX_SETTINGS = os.path.expandvars(r"%LOCALAPPDATA%\Roblox\GlobalBasicSettings_13.xml")


def set_start_window(rect):
    """ตั้งค่าใน Roblox ให้จอถัดไปเปิดเป็นหน้าต่างขนาด rect=(x, y, w, h) ตั้งแต่แรก (ไม่ขยายเต็มจอ)
    rect=None = คืนค่าเดิมของ Roblox (เปิดเต็มจอ) — Roblox อ่านไฟล์นี้ตอนเริ่มจอใหม่"""
    try:
        with open(ROBLOX_SETTINGS, encoding="utf-8", newline="") as f:
            xml = f.read()
    except OSError:
        return False
    new = re.sub(r'(<bool name="StartMaximized">)\w+(</bool>)', rf"\g<1>{'false' if rect else 'true'}\g<2>", xml)
    if rect:
        x, y, w, h = rect
        # StartScreenSize คือขนาดพื้นที่ในหน้าต่าง: ขอบ+แถบชื่อของ Windows กินไป 16x38 (816x638 -> 800x600)
        for name, (a, b) in (("StartScreenPosition", (x, y)), ("StartScreenSize", (max(1, w - 16), max(1, h - 38)))):
            new = re.sub(rf'(<Vector2 name="{name}">\s*<X>)-?\d+(</X>\s*<Y>)-?\d+(</Y>)', rf"\g<1>{a}\g<2>{b}\g<3>", new)
    if new == xml:
        return True
    tmp = ROBLOX_SETTINGS + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(new)
    os.replace(tmp, ROBLOX_SETTINGS)
    return True


def minimize_launched(name, pids, user_id=None):
    """จอที่เพิ่งเปิดสำเร็จ: ย่อเป็นจอเล็กเรียง 2x2 ตามกลุ่ม และ/หรือพับลง (ตามตัวเลือก) ก่อนไปเปิดจอถัดไป"""
    minimize = load_settings().get("minimizeOnLaunch", True)
    sw = small_window_setting()
    rect = None
    if sw["enabled"]:
        rect = layout_rect(user_id)
    if not minimize and not rect:
        return
    what = " และ".join(filter(None, [f"ย่อเป็น {sw['size']}" if rect else "", "พับจอ" if minimize else ""]))
    for pid in pids:
        try:
            if window_util.prepare_when_ready(pid, rect, minimize):
                log(f"{name}: {what}แล้ว (PID {pid})")
            else:
                log(f"{name}: ไม่เห็นหน้าต่างของ PID {pid} จึงไม่ได้{what}")
        except Exception as ex:
            log(f"{name}: {what}ไม่ได้ ({ex})")


PARALLEL = 4  # เปิดพร้อมกันได้สูงสุดกี่จอ (จอที่ยังโหลดอยู่)
# Roblox เช็คว่ามีจออื่นไหมตอนโปรเซสเพิ่งเริ่ม (~0.3 วินาที) แต่สร้าง ROBLOX_singletonEvent ราว 6 วินาทีหลังเริ่ม
# จึงปล่อยจอถัดไปได้ ถ้าทุกจอที่ยังไม่ถูกปิด Event อายุยังน้อยกว่า SAFE_AGE (ยังไม่สร้าง Event = ไม่มีที่ให้จอใหม่ไปรวม)
SAFE_AGE = 4.0
LAUNCH_GAP = 1.2  # เว้นระยะระหว่างจอ ไม่ให้ Roblox เริ่มพร้อมกันเป๊ะ
_first_seen = {}
_last_launch = [0.0]

# Roblox ทุกจอใช้ที่เก็บคุกกี้ล็อกอินร่วมกัน: จอที่ยังไม่เข้าเกม ถ้าจออื่นล็อกอินทับ จะเข้าเกมเป็นไอดีของจอนั้น
# (log: "Security cookie value changed" แล้ว userid เป็นของอีกจอ) จึงต้องรอจอก่อนหน้าเข้าเกมก่อนเปิดจอถัดไป
ROBLOX_LOGS = os.path.expandvars(r"%LOCALAPPDATA%\Roblox\logs")
JOIN_TIMEOUT = 30  # รอจอก่อนหน้าเข้าเกมนานสุดกี่วินาที
_claimed_logs = set()
_last_job = [None]
_recent_jobs = []  # จอที่เปิดล่าสุด (ใช้หาจอที่รอยืนยันตัวตนเพื่อปิดก่อนบัญชีถัดไปล็อกอิน)


def _player_logs():
    return {p for p in glob.glob(os.path.join(ROBLOX_LOGS, "*_Player_*_last.log"))
            if "Crash" not in os.path.basename(p)}


_log_lock = threading.Lock()


def _job_log(job, timeout):
    """log ไฟล์ของจอนี้ (Roblox สร้าง log ราว 5 วินาทีหลังโปรเซสเริ่ม จึงต้องรอได้)"""
    end = time.time() + timeout
    while True:
        with _log_lock:
            if job.get("log"):
                return job["log"]
            new = sorted(_player_logs() - job["logs_before"] - _claimed_logs, key=os.path.getctime)
            if new:
                _claimed_logs.add(new[0])
                job["log"] = new[0]
                return new[0]
        if time.time() > end:
            return None
        time.sleep(0.3)


def _join_result(path):
    """("ok", userId) ถ้าเข้าเกมแล้ว, ("challenge", None) ถ้า Roblox ขอยืนยันตัวตนก่อนเข้าเกม, (None, None) ถ้ายังไม่รู้"""
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            text = f.read()
    except OSError:
        return None, None
    m = re.search(r"userid:(\d+)", text)
    if m:
        return "ok", int(m.group(1))
    if re.search(r"status:403[^\n]*gamejoin\.roblox\.com", text):
        return "challenge", None
    return None, None


def _alive_for(uid):
    return any(_pid_owner(p["pid"]) == uid for p in hc.list_roblox())


class RobloxStuck(Exception):
    pass


# Roblox ค้าง: จำหน้าต่างของจอที่ถูกบังคับปิดไว้เป็นตัวหลัก จอใหม่ทุกจอแครชทันทีหลังเริ่ม ~0.3 วินาที
# หายเมื่อปิด Roblox ทุกจอแล้วรีสตาร์ท start.bat เท่านั้น จึงจำไว้จนโปรแกรมนี้รีสตาร์ท
stuck = {"since": None, "name": None}


def _log_says_stuck(path):
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            text = f.read(20000)  # ข้อความแครชอยู่ต้นไฟล์
    except (OSError, TypeError):
        return False
    return "NoReload with Tray only" in text and "SingleInstanceGuard" in text


def _new_logs_stuck(job):
    """มี log ใหม่ตั้งแต่เปิดจอนี้ ที่บอกว่าแครชเพราะ Roblox ค้างไหม — ดูทุกไฟล์โดยไม่จับจองเป็นของจอนี้
    (ถ้าจองเร็วเกินไป อาจได้ log ของจออื่นที่เปิดพร้อมกัน แล้วเช็คไอดีผิดจอ) จอไหนแครชแบบนี้ก็แปลว่าค้างทั้งหมด"""
    return any(_log_says_stuck(p) for p in _player_logs() - job["logs_before"])


def _mark_stuck(name):
    if stuck["since"]:
        return
    stuck.update(since=time.strftime("%H:%M:%S"), name=name)
    log(f"{name}: เปิดไม่ขึ้นเพราะ Roblox ค้าง (จำหน้าต่างของโปรเซสที่ปิดไปแล้วไว้) — "
        f"เปิดจอใหม่จะแครชทุกจอ ต้องกด ปิดทุกจอ แล้วรีสตาร์ท start.bat ก่อน")


def stuck_blocker():
    if not stuck["since"]:
        return None
    return (f"Roblox ค้างตั้งแต่ {stuck['since']} (จอ {stuck['name']} แครชตอนเปิด) — เปิดจอใหม่จะแครชทุกจอ "
            f"ต้องกด ปิดทุกจอ แล้วปิด start.bat เปิดใหม่ก่อน")


def _wait_prev_joined():
    """รอจนจอที่เปิดก่อนหน้าเข้าเกมแล้ว (ไอดีล็อกแล้ว) ก่อนให้จอใหม่ล็อกอินทับคุกกี้"""
    job = _last_job[0]
    if not job or job.get("joined") or time.time() - job["start"] >= JOIN_TIMEOUT:
        return
    path = _job_log(job, max(0, job["start"] + 12 - time.time()))
    if not path:
        return
    while time.time() - job["start"] < JOIN_TIMEOUT:
        if _join_result(path)[0] or not _alive_for(job["uid"]):
            job["joined"] = True
            if _log_says_stuck(path):  # จอก่อนหน้าแครชเพราะ Roblox ค้าง: ไม่ต้องเปิดจอถัดไปให้แครชซ้ำ
                job["stale"] = True
                _mark_stuck(job["name"])
            return
        time.sleep(0.3)
    log(f"{job['name']}: ยังไม่เข้าเกมภายใน {JOIN_TIMEOUT} วินาที — เปิดจอถัดไปต่อ")


def window_pids(owners):
    """PID ของจอ Roblox (มีหน้าต่าง) ของบัญชีใน owners — ไม่รวมโปรเซสเบื้องหลัง (tray)
    ห้ามปิดโปรเซสเบื้องหลังของ Roblox: ปิดแล้ว Roblox ค้าง จอใหม่ทุกจอแครชทันที
    (log: "NoReload with Tray only" ... SingleInstanceGuard) จนกว่าจะปิด Roblox ทุกจอแล้วรีสตาร์ท"""
    pids = [p["pid"] for p in hc.list_roblox()]
    return [pid for pid in window_util.main_windows(pids) if _pid_owner(pid) in owners]


CLOSE_WAIT = 8  # รอจอปิดตัวเองแบบปกติกี่วินาที ก่อนบังคับปิด


def tray_pids():
    """โปรเซสเบื้องหลังของ Roblox (--launch-to-tray, ไม่มีหน้าต่าง) — Roblox สร้างเองทุกครั้งที่ปิดจอแบบปกติ
    และตอนเปิดเครื่อง ถ้าปล่อยไว้ จอถัดไปที่เปิดจะถูกส่งเข้าโปรเซสนี้ ซึ่งยังผูกกับบัญชีของจอที่ปิดไป"""
    pids = [p["pid"] for p in hc.list_roblox()]
    wins = window_util.main_windows(pids)
    return [pid for pid in pids if pid not in wins and "--launch-to-tray" in (hc.get_cmdline(pid) or "")]


# ห้ามปิดโปรเซสเบื้องหลังตอนที่เพิ่งสั่งเปิดจอ: Roblox อาจกำลังส่งเกมเข้าโปรเซสนั้น ถ้าปิดตอนนั้น Roblox ค้าง
# (เกิดจริง 13/12 00:34: สั่งเปิดจอขณะปิดโปรเซสเบื้องหลัง จอถัดไปแครช SingleInstanceGuard)
# จึงให้การเปิดจอกับการปิดโปรเซสเบื้องหลังผลัดกันทำ และเว้น HANDOFF_GAP วินาทีหลังสั่งเปิดจอล่าสุด
tray_lock = threading.Lock()
HANDOFF_GAP = 10


def quit_tray(timeout=12, settle=2.5):
    """ปิดโปรเซสเบื้องหลังทุกตัวด้วย WM_QUIT — ยังไม่ใช้: ปลอดภัยเฉพาะตอนไม่มีจอ Roblox อื่นเปิดอยู่
    (มีจออื่นเปิดอยู่ Roblox จะค้าง ดูหมายเหตุใน _kill)
    รอจนไม่มีตัวไหนเหลือ และไม่มีตัวใหม่โผล่มาอีก settle วินาที (Roblox สร้างตัวใหม่หลังจอปิดไม่นาน) คืนจำนวนที่ปิด"""
    with tray_lock:
        return _quit_tray_locked(timeout, settle)


def _quit_tray_locked(timeout, settle):
    end = time.time() + timeout
    quiet_since, quit = time.time(), set()
    while time.time() < end:
        pids = tray_pids()
        if pids and time.time() - _last_launch[0] < HANDOFF_GAP:
            time.sleep(0.5)  # เพิ่งสั่งเปิดจอ: รอให้ Roblox ส่งเกมเสร็จก่อน
            continue
        if pids:
            quiet_since = time.time()
            quit.update(window_util.quit_tray(pids))
        elif time.time() - quiet_since >= settle:
            break
        time.sleep(0.5)
    if quit:
        log(f"ปิดโปรเซสเบื้องหลังของ Roblox {len(quit)} ตัว")
    return len(quit)


def _kill(pids, wait=CLOSE_WAIT):
    """ปิดจอ Roblox: สั่งปิดแบบกดปุ่ม X (SC_CLOSE) ก่อน ให้ Roblox ปิดตัวเองแบบปกติ แล้วค่อย taskkill /F จอที่ยังไม่ปิด
    ถ้า taskkill /F จอที่ Roblox ใช้เป็นตัวหลัก Roblox จะจำหน้าต่างที่ไม่มีแล้วไว้ จอใหม่ทุกจอแครชทันที
    (log 12/12 21:59: ปิดกลุ่ม 5 ด้วย /F แล้วเปิดจอใหม่แครช 11 ครั้งติด "NoReload with Tray only" ... error 1400)
    คืนจำนวนที่ต้องบังคับปิด"""
    pids = list(pids)
    if not pids:
        return 0
    # Roblox มักเมินคำสั่งปิดครั้งแรก จึงส่งซ้ำทุก 1 วินาที (ทดสอบ 12/12: ส่ง 3 ครั้ง ปิดเองใน ~3.6 วินาที)
    end = time.time() + wait
    left = set(pids)
    next_send = 0
    while left and time.time() < end:
        if time.time() >= next_send:
            window_util.request_close(list(left))
            next_send = time.time() + 1
        time.sleep(0.3)
        left &= {p["pid"] for p in hc.list_roblox()}
    for pid in left:
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, creationflags=0x08000000)
    if left:
        log(f"จอไม่ปิดเองภายใน {wait} วินาที บังคับปิด {len(left)} จอ (PID {', '.join(map(str, sorted(left)))})")
    # ไม่ปิดโปรเซสเบื้องหลังที่ Roblox ทิ้งไว้: ปิดด้วย WM_QUIT แล้ว Roblox ไม่ลบหน้าต่างของมันออกจาก
    # หน่วยความจำร่วม (RobloxPlayerBeta.exe.shm) ถ้ายังมีจออื่นเปิดอยู่ จอใหม่จะส่งข้อความหาหน้าต่างที่ไม่มีแล้ว
    # แล้วแครช "NoReload with Tray only" (เกิดจริง 13/12 01:42) ต้องปิดทุกจอถึงจะหาย
    return len(left)


class _Challenged(set):
    """userId ที่ Roblox ขอยืนยันตัวตน (หายไปเมื่อเข้าเกมได้ด้วยไอดีตัวเอง) — จำไว้ใน settings.json ข้ามการรีสตาร์ท"""
    def _save(self):
        try:
            save_settings({**load_settings(), "challenged": sorted(self)})
        except Exception:
            pass

    def add(self, x):
        if x not in self:
            super().add(x)
            self._save()

    def discard(self, x):
        if x in self:
            super().discard(x)
            self._save()


challenged = _Challenged()
verifying = {"uid": None, "name": ""}  # บัญชีที่กำลังเปิดจอเดียวให้ผู้ใช้ยืนยันตัวตน


def verify_blocker():
    """ระหว่างผู้ใช้ยืนยันตัวตนในจอที่เปิดไว้ ห้ามเปิดบัญชีอื่น (ล็อกอินใหม่จะทับคุกกี้ จอนั้นจะกลายเป็นไอดีอื่น)"""
    uid = verifying["uid"]
    if uid is None:
        return None
    if not _alive_for(uid):
        verifying["uid"] = None
        return None
    return (f"กำลังรอยืนยันตัวตน {verifying['name']} — ยืนยันในจอที่เปิดขึ้นมาแล้วกดเข้าเกมให้เสร็จก่อน "
            f"(หรือปิดจอนั้น) ถ้าเปิดบัญชีอื่นตอนนี้ จอนั้นจะกลายเป็นไอดีอื่น")


def _watch_challenged(job, path, hours=3):
    """จอที่ค้างรอยืนยันตัวตน: ถ้าภายหลังเข้าเกมได้ด้วยไอดีตัวเอง = ยืนยันแล้ว
    ถ้าเข้าเกมเป็นไอดีอื่น (คุกกี้ของจอที่เปิดทีหลังทับ) ปิดจอนั้นทันที ไม่ให้มีสองจอใช้ไอดีเดียวกัน"""
    end = time.time() + hours * 3600
    seen = None
    while time.time() < end:
        time.sleep(3)
        if not _alive_for(job["uid"]):
            break
        try:
            with open(path, encoding="utf-8", errors="ignore") as f:
                ids = [int(x) for x in re.findall(r"userid:(\d+)", f.read())]
        except OSError:
            break
        if ids and ids[-1] != seen:
            seen = ids[-1]
            if seen == job["uid"]:
                log(f"{job['name']}: ยืนยันตัวตนแล้ว เข้าเกมสำเร็จ")
                challenged.discard(job["uid"])
                break
            other = next((a["username"] for a in accounts.list_accounts() if a["userId"] == seen), seen)
            log(f"{job['name']}: จอที่รอยืนยันตัวตนเข้าเกมเป็นไอดี {other} — ปิดจอนี้แล้ว กดปุ่ม ยืนยันตัวตน ของบัญชีนี้")
            _kill(job.get("shown", []))
            break
    if verifying["uid"] == job["uid"]:
        verifying["uid"] = None


ROBLOX_COOKIES = os.path.expandvars(r"%LOCALAPPDATA%\Roblox\LocalStorage\RobloxCookies.dat")


def _clear_cookie_file():
    """ลบไฟล์คุกกี้ที่ Roblox ทุกจอใช้ร่วมกัน ก่อนเปิดจอให้ยืนยันตัวตน
    จอที่ติดยืนยันตัวตนจะโหลดคุกกี้จากไฟล์นี้ (บัญชีที่ล็อกอินล่าสุด) มาทับไอดีตัวเองราว 4 วินาทีหลังเปิด
    ลบทิ้งแล้วจอจะใช้แค่บัญชีที่เพิ่งล็อกอิน Roblox สร้างไฟล์ใหม่เอง (ทดสอบแล้ว 12/12)"""
    try:
        os.remove(ROBLOX_COOKIES)
    except OSError:
        pass


def _close_stale_challenged(next_uid):
    """ก่อนบัญชีอื่นล็อกอิน: ปิดจอที่ยังรอยืนยันตัวตน (ยังไม่เข้าเกม)
    จอพวกนี้ใช้คุกกี้ร่วมกับ Roblox ทุกจอ พอบัญชีใหม่ล็อกอิน จอจะกลายเป็นไอดีของบัญชีใหม่
    แล้วจะเห็นไอดีเดียวกันหลายจอ — บัญชียังขึ้นปุ่ม ยืนยันตัวตน ไว้ให้เปิดมายืนยันทีละจอ"""
    # ดูเฉพาะจอที่เปิดในรอบนี้แล้ว log บอกว่า Roblox ขอยืนยันจริง (ไม่ใช่แค่เคยติดไว้รอบก่อน)
    for job in list(_recent_jobs):
        if job["uid"] == next_uid or job.get("closed") or not job.get("log"):
            continue
        if _join_result(job["log"])[0] != "challenge":
            continue
        job["challenge"] = job["closed"] = True
        challenged.add(job["uid"])
        pids = window_pids({job["uid"]})
        if pids:
            _kill(pids)
            log(f"{job['name']}: ปิดจอที่รอยืนยันตัวตน ก่อนเปิดบัญชีถัดไป (ไม่งั้นจะกลายเป็นไอดีของบัญชีถัดไป)")


def verify_identity(job, timeout=90):
    """เช็คว่าจอเข้าเกมด้วยไอดีที่ถูกต้อง คืน False ถ้าผิดแล้วปิดจอนั้นไป
    - Roblox ขอยืนยันตัวตน: จอจะค้างหน้าแรก แล้วพอจออื่นล็อกอิน จะกลายเป็นไอดีของจอนั้น จึงต้องปิดทิ้ง
    - เข้าเกมผิดไอดี (คุกกี้ของจออื่นทับ): ปิดแล้วเปิดใหม่"""
    path = _job_log(job, 15)
    if not path:
        return True
    end = job["start"] + timeout
    while time.time() < end:
        st, got = _join_result(path)
        if st == "challenge":
            job["challenge"] = True
            challenged.add(job["uid"])
            if job.get("closed"):
                return False  # ถูกปิดไปแล้วก่อนบัญชีถัดไปล็อกอิน
            if job.get("verify"):
                verifying.update(uid=job["uid"], name=job["name"])
                log(f"{job['name']}: เปิดจอให้ยืนยันตัวตนแล้ว — ทำตามที่ Roblox ขอในจอนั้น แล้วกดเข้าเกม")
                for pid in job.get("shown", []):
                    window_util.focus(pid)
            else:
                # คิวหยุดรอจอนี้ (_wait_challenge_verified): ดึงจอขึ้นมาให้ยืนยัน
                verifying.update(uid=job["uid"], name=job["name"])
                log(f"{job['name']}: Roblox ขอยืนยันตัวตน (Challenge) ก่อนเข้าเกม — ยืนยันในจอนี้แล้วกดเข้าเกม")
                for pid in job.get("shown", []):
                    try:
                        window_util.focus(pid)
                    except Exception:
                        pass
            threading.Thread(target=_watch_challenged, args=(job, path), daemon=True).start()
            return False
        if st == "ok":
            if got == job["uid"]:
                challenged.discard(job["uid"])
                return True
            other = next((a["username"] for a in accounts.list_accounts() if a["userId"] == got), got)
            log(f"{job['name']}: เข้าเกมผิดไอดี (ได้ {other}) — ปิดจอนี้แล้วเปิดใหม่")
            _kill(job.get("shown", []))
            return False
        if not _alive_for(job["uid"]):
            return True
        time.sleep(1)
    return True


def _pid_owner(pid):
    acc = account_for_pid(pid)
    return acc["userId"] if acc else None


def _wait_safe_to_launch(timeout=30):
    """รอจนเปิดจอใหม่ได้อย่างปลอดภัย: ทุกจอที่เพิ่งเปิดถูกปิด Event แล้ว หรือยังเด็กเกินกว่าจะมี Event"""
    end = time.time() + timeout
    while True:
        now = time.time()
        alive = {p["pid"] for p in hc.list_roblox()}
        for pid in list(_first_seen):
            if pid not in alive:
                del _first_seen[pid]
        for pid in alive:
            _first_seen.setdefault(pid, now)
        for pid in alive - done_pids:
            try:
                close_pid(pid)
            except Exception:
                pass
        # โปรเซสเก่าที่ไม่มี Event เลย (เช่นโหมด tray) ไม่ต้องรอ: ไม่มีที่ให้จอใหม่ไปรวม
        risky = [pid for pid in alive - done_pids if SAFE_AGE <= now - _first_seen[pid] < 30]
        if not risky and now - _last_launch[0] >= LAUNCH_GAP:
            return alive
        if now > end:
            return alive
        time.sleep(0.2)


def _wait_challenge_verified(qid, gen):
    """จอในคิวเดียวกันที่ Roblox ขอยืนยันตัวตน: หยุดคิวรอจนผู้ใช้ยืนยันผ่าน (log มีไอดีแล้ว) หรือปิดจอนั้นไป
    ห้ามเปิดบัญชีถัดไประหว่างรอ: ทุกจอใช้คุกกี้ร่วมกัน จอที่รอยืนยันจะกลายเป็นไอดีของบัญชีถัดไป"""
    told = set()
    while True:
        waiting = [j for j in list(_recent_jobs) if j.get("qid") is qid and j.get("log") and not j.get("closed")
                   and _join_result(j["log"])[0] == "challenge" and _alive_for(j["uid"])]
        if not waiting:
            state["waitVerify"] = None
            return
        if gen is not None and gen != queue_gen[0]:
            state["waitVerify"] = None
            raise QueueCancelled()
        j = waiting[0]
        state["waitVerify"] = j["name"]
        if j["uid"] not in told:
            told.add(j["uid"])
            log(f"{j['name']}: หยุดคิวรอยืนยันตัวตน — ยืนยันในจอนั้นแล้วกดเข้าเกม จะเปิดบัญชีถัดไปต่อให้เอง "
                f"(ถ้าไม่ยืนยัน ปิดจอนั้นแล้วคิวจะเปิดต่อ)")
        time.sleep(1)


def launch_one(user_id, target, force=False, verify=False, gen=None, qid=None):
    """ขั้นที่ 1 (ทำทีละบัญชี): รอจนปลอดภัย ส่งคำสั่งเปิดเกม แล้วรอจนเห็นโปรเซสใหม่
    คืน dict สำหรับขั้นที่ 2 (wait_window) หรือ None ถ้าไม่มีโปรเซสใหม่เลย"""
    if stuck["since"]:
        raise RobloxStuck(stuck_blocker())
    if not force:
        msg = update_blocker()
        if msg:
            raise UpdatePending(msg)
    # อย่าปิดโปรเซสเบื้องหลัง (โหมด tray) ของ Roblox เอง: ถ้าปิดทิ้ง Roblox จะยังคิดว่ามีอยู่
    # แล้วจอใหม่ crash ทันที (log: "NoReload with Tray only" ... error 1400) จนกว่าจะปิด Roblox ทุกจอ
    _wait_prev_joined()
    if stuck["since"]:
        raise RobloxStuck(stuck_blocker())
    before = _wait_safe_to_launch()
    # โปรเซสเดิมที่ยังไม่มีหน้าต่าง (โหมด tray / Roblox ที่ Windows เปิดเองตอนเข้าเครื่อง)
    # Roblox อาจส่งเกมเข้าโปรเซสนี้แทนการเปิดจอใหม่
    # โปรเซสเบื้องหลัง (--launch-to-tray) ยังผูกกับบัญชีของจอที่ปิดไป จึงนับด้วยแม้จะรู้บัญชี
    windowless = {pid for pid in before - set(window_util.main_windows(list(before)))
                  if _pid_owner(pid) is None or "--launch-to-tray" in (hc.get_cmdline(pid) or "")}
    # ให้จอใหม่เปิดเป็นจอเล็กในช่องของมันตั้งแต่แรก (ไม่ขึ้นเต็มจอก่อนแล้วค่อยย่อ)
    try:
        set_start_window(layout_rect(user_id) if small_window_setting()["enabled"] else None)
    except Exception as ex:
        log(f"ตั้งค่าขนาดจอของ Roblox ไม่ได้ ({ex})")
    if qid is not None:
        _wait_challenge_verified(qid, gen)
        if stuck["since"]:
            raise RobloxStuck(stuck_blocker())
    _close_stale_challenged(user_id)
    # ลบไฟล์คุกกี้ที่ทุกจอใช้ร่วมกันก่อนเปิดทุกจอ: ไม่งั้นราว 4 วินาทีหลังเปิด จอใหม่จะโหลดคุกกี้ของจอก่อนหน้า
    # จากไฟล์นี้มาทับไอดีตัวเอง แล้วโดน 403 / ขอยืนยันตัวตน และกลายเป็นไอดีเดียวกับจออื่น
    # (log 12/12 14:24: จอ dkajop324 เปลี่ยนเป็น rbxuid ของ oppeoo782, จอ fcjdaihuhu เปลี่ยนเป็นของ dkajop324)
    _clear_cookie_file()
    logs_before = _player_logs()
    if gen is not None and gen != queue_gen[0]:  # กด ปิดทุกจอ ระหว่างรอ
        raise QueueCancelled()
    with tray_lock:  # ไม่สั่งเปิดจอระหว่างกำลังปิดโปรเซสเบื้องหลัง
        _last_launch[0] = time.time()
        name = accounts.launch(user_id, target)
        start = _last_launch[0] = time.time()
    log(f"{name}: กำลังเปิดเกม")
    job = {"uid": user_id, "name": name, "before": before, "windowless": windowless, "start": start,
           "logs_before": logs_before, "verify": verify, "qid": qid}
    while time.time() - start < 20:
        time.sleep(0.2)
        new = {p["pid"] for p in hc.list_roblox()} - before
        if new:
            now = time.time()
            for pid in new:
                _first_seen.setdefault(pid, now)
            job["logs_before"] = logs_before
            _last_job[0] = job
            _recent_jobs.append(job)
            del _recent_jobs[:-50]
            return job
        # Roblox ส่งเกมเข้าโปรเซสที่ค้างอยู่โดยไม่สร้างโปรเซสใหม่
        if windowless and window_util.main_windows(list(windowless)):
            return job
    log(f"{name}: ไม่เห็นโปรเซสใหม่ภายใน 20 วินาที")
    return None


def wait_window(job):
    """ขั้นที่ 2 (ทำพร้อมกันได้หลายจอ): รอหน้าต่างของบัญชีนี้ขึ้น แล้วย่อ/พับจอ คืน True ถ้าขึ้น"""
    uid, name, start = job["uid"], job["name"], job["start"]
    last_alive = time.time()
    while True:
        time.sleep(0.5)
        now = time.time()
        new = {p["pid"] for p in hc.list_roblox()} - job["before"]
        mine = [pid for pid in new if _pid_owner(pid) == uid]
        if mine:
            last_alive = now
        for pid in mine:
            if pid not in done_pids:
                try:
                    close_pid(pid)
                except Exception:
                    pass
        wins = window_util.main_windows(mine + list(job["windowless"]))
        shown = sorted(pid for pid in wins if pid in mine)
        if not shown:
            handed = sorted(pid for pid in wins if pid in job["windowless"] and _pid_owner(pid) in (None, uid)
                            or pid in job["windowless"] and "--launch-to-tray" in (hc.get_cmdline(pid) or ""))
            if handed:
                remember_pid(handed[0], uid)
                log(f"{name}: เกมเปิดในโปรเซส Roblox ที่ค้างอยู่ (PID {handed[0]}) — ผูกจอนี้กับบัญชีแล้ว")
                shown = handed[:1]
        if shown:
            job["shown"] = shown
            log(f"{name}: เปิดแล้วใน {now - start:.0f} วินาที (PID {', '.join(map(str, shown))})")
            minimize_launched(name, shown, uid)
            return True
        # โปรเซสของบัญชีนี้หายไปหมด 15 วินาที = แครช / เครื่องหนักหน้าต่างขึ้นช้า รอได้ถึง 90 วินาที
        if job.get("closed"):
            return False  # ปิดไปเพราะรอยืนยันตัวตน
        # โปรเซสหายไปแล้ว: ดู log ทันทีว่าแครชเพราะ Roblox ค้างไหม (ไม่ต้องรอ 15 วินาที)
        if (not mine or now - last_alive > 15) and _new_logs_stuck(job):
            job["stale"] = True
            _mark_stuck(name)
            return False
        if now - last_alive > 15 or now - start > 90:
            log(f"{name}: ไม่เห็นจอใหม่ภายใน {now - start:.0f} วินาที")
            return False


def _has_window(uid):
    pids = [p["pid"] for p in hc.list_roblox()]
    return any(_pid_owner(pid) == uid for pid in window_util.main_windows(pids))


def run_queue(user_ids, target, force=False, verify=False):
    """เปิดทีละบัญชีต่อเนื่อง: ปล่อยจอถัดไปทันทีที่จอก่อนหน้าปิด Event แล้ว
    ให้มีจอที่กำลังโหลดพร้อมกันไม่เกิน PARALLEL จอ จอไหนไม่ขึ้นลองใหม่ให้อีก 1 ครั้ง"""
    gen = queue_gen[0]
    qid = object()  # ใช้แยกจอของคิวนี้ ออกจากจอที่เปิดในคิวก่อนๆ
    slots = threading.Semaphore(PARALLEL)
    pending = [(uid, 0) for uid in user_ids]
    retry = []  # บัญชีที่ไม่ขึ้น รอลองใหม่ (เติมจากเธรดขั้นที่ 2)
    workers = []
    stale = [False]  # Roblox ค้าง: เปิดต่อก็แครชหมด หยุดคิว
    done = 0
    total = len(user_ids)

    def finish(job, tries):
        try:
            ok = wait_window(job) and verify_identity(job)
            if job.get("stale"):
                stale[0] = True
            if not ok and tries == 0 and not job.get("challenge") and not job.get("stale") and not _has_window(job["uid"]):
                if gen == queue_gen[0]:
                    retry.append(job["uid"])
        finally:
            slots.release()

    try:
        while pending or retry or any(t.is_alive() for t in workers):
            if gen != queue_gen[0]:
                log("หยุดเปิดต่อ: คิวถูกยกเลิกแล้ว")
                return
            if not pending and retry:
                pending.append((retry.pop(0), 1))
            if not pending:
                time.sleep(0.3)
                continue
            if stale[0] or stuck["since"]:
                log("หยุดเปิดต่อ: Roblox ค้าง — กด ปิดทุกจอ แล้วรีสตาร์ท start.bat")
                break
            uid, tries = pending.pop(0)
            slots.acquire()  # รอให้มีช่องว่าง (จอที่กำลังโหลดไม่เกิน PARALLEL)
            msg = mutex_blocker()
            if msg:
                slots.release()
                log(f"หยุดเปิดต่อ: {msg}")
                break
            if tries:
                log(f"บัญชี {uid}: ลองเปิดใหม่อีกครั้ง")
            else:
                done += 1
                state["queue"] = f"{done}/{total}"
            if pending:  # ขอตั๋วของจอถัดไปไว้ระหว่างรอจอนี้ (ประหยัด ~1 วินาทีต่อจอ)
                threading.Thread(target=accounts.prefetch, args=(pending[0][0], target), daemon=True).start()
            try:
                job = launch_one(uid, target, force=force, verify=verify, gen=gen, qid=qid)
            except QueueCancelled:
                log("หยุดเปิดต่อ: คิวถูกยกเลิกแล้ว")
                return
            except (UpdatePending, RobloxStuck) as ex:
                slots.release()
                log(f"หยุดเปิดต่อ: {ex}")
                break
            except Exception as ex:
                slots.release()
                log(f"บัญชี {uid}: {ex}")
                continue
            if job is None:
                slots.release()
                if tries == 0 and not _has_window(uid):
                    retry.append(uid)
                continue
            t = threading.Thread(target=finish, args=(job, tries), daemon=True)
            t.start()
            workers.append(t)
        for t in workers:
            t.join()
    finally:
        if gen == queue_gen[0]:  # ถ้าถูกยกเลิก ปิดทุกจอ ล้างสถานะไปแล้ว (อาจมีคิวใหม่เริ่มแล้ว)
            state["queue"] = None


def roblox_exe():
    paths = glob.glob(os.path.expandvars(r"%LOCALAPPDATA%\Roblox\Versions\*\RobloxPlayerBeta.exe"))
    paths += glob.glob(r"C:\Program Files (x86)\Roblox\Versions\*\RobloxPlayerBeta.exe")
    paths += glob.glob(r"C:\Program Files\Roblox\Versions\*\RobloxPlayerBeta.exe")
    latest = _ver_cache["v"]  # ใช้ค่าที่ cache ไว้ ไม่ยิงเน็ตทุกครั้งที่หน้าเว็บ refresh
    cur = [p for p in paths if latest and f"\\{latest}\\" in p.lower()]
    return cur[0] if cur else (max(paths, key=os.path.getmtime) if paths else None)


def status():
    procs = []
    slots = account_slots()
    listed = hc.list_roblox()
    # Roblox ทิ้งโปรเซสไว้เบื้องหลัง (--launch-to-tray) หลังปิดจอ: ไม่มีหน้าต่าง จึงไม่นับว่าจอเปิดอยู่
    wins = window_util.main_windows([p["pid"] for p in listed])
    try:
        handles = hc.find_singleton_handles_many([p["pid"] for p in listed])
    except Exception as ex:
        handles = {p["pid"]: ex for p in listed}
    for p in listed:
        p["window"] = p["pid"] in wins
        try:
            hs = handles[p["pid"]]
            if isinstance(hs, Exception):
                raise hs
            p["event"] = any(h[2].endswith("ROBLOX_singletonEvent") for h in hs)
            p["mutex"] = any(h[2].endswith("ROBLOX_singletonMutex") for h in hs)
            p["error"] = None
        except Exception as ex:
            p["error"] = str(ex)
            p["event"] = p["mutex"] = None
        acc = account_for_pid(p["pid"])
        p["account"] = {"userId": acc["userId"], "username": acc["username"], "displayName": acc["displayName"], "note": acc["note"]} if acc else None
        p["slot"] = slots.get(acc["userId"]) if acc else None
        procs.append(p)
    # เรียงตามลำดับจอ จอที่ไม่รู้บัญชีไปท้าย โปรเซสเบื้องหลังที่ไม่มีหน้าต่างไว้ท้ายสุด
    procs.sort(key=lambda p: (not p["window"], p["slot"] is None, p["slot"] or 0))
    with lock:
        return {"auto": state["auto"], "procs": procs, "log": list(state["log"][:30]), "exe": roblox_exe(),
                "accounts": accounts.list_accounts(), "login": dict(accounts.login_state),
                "queue": state["queue"], "target": load_settings().get("target", ""),
                "games": load_settings().get("games", []), "mutex": mutex_status(procs),
                "afk": anti_afk.public_state(), "minimize": load_settings().get("minimizeOnLaunch", True),
                "groups": list_groups(), "smallWindow": small_window_setting(), "windowSizes": WINDOW_SIZES,
                "challenged": sorted(challenged), "verifying": verifying["uid"], "waitVerify": state.get("waitVerify"),
                "stuck": stuck_blocker()}


def mutex_owner(procs=None):
    """จอ Roblox ที่แย่ง Mutex ไปถือ (เกิดเมื่อรีสตาร์ทโปรแกรมนี้ตอนที่ยังมีจอเปิดค้าง)
    ระหว่างนั้น Roblox จะส่งการเปิดจอใหม่ไปให้จอนั้นแทน จอใหม่จึงไม่ขึ้นหรือแครช"""
    if mutex_guard.state["held"]:
        return None
    pid = mutex_guard.owner_pid()
    if not pid:
        return None
    acc = account_for_pid(pid)
    slot = next((p["slot"] for p in procs or [] if p["pid"] == pid), None)
    if slot is None and acc:
        slot = account_slots().get(acc["userId"])
    return {"pid": pid, "slot": slot, "username": acc["username"] if acc else None,
            "window": pid in window_util.main_windows([pid])}


def mutex_status(procs=None):
    return {**mutex_guard.state, "owner": mutex_owner(procs)}


def mutex_blocker():
    o = mutex_owner()
    if not o:
        return None
    who = f"จอ #{o['slot']} " if o["slot"] else ""
    who += o["username"] or f"PID {o['pid']}"
    return (f"เปิดจอใหม่ไม่ได้: {who} ถือ Mutex ของ Roblox อยู่ (เกิดจากรีสตาร์ทโปรแกรมตอนยังมีจอเปิด) "
            f"ปิดจอนั้นจอเดียวก่อน — กดปุ่ม \"ปิดจอที่ถือ Mutex\" ด้านบน")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/api/status":
            self._json(status())
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        # กันเว็บอื่นยิงคำสั่งเข้ามา: ต้องเป็น JSON และ Host เป็นเครื่องนี้เท่านั้น
        if not self.headers.get("Content-Type", "").startswith("application/json") or \
                self.headers.get("Host") not in (f"{HOST}:{PORT}", f"localhost:{PORT}"):
            return self._json({"error": "forbidden"}, 403)
        data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0) or b"{}")
        try:
            if self.path == "/api/close":
                pids = [data["pid"]] if "pid" in data else [p["pid"] for p in hc.list_roblox()]
                result = {pid: close_pid(pid) for pid in pids}
                return self._json({"ok": True, "result": result})
            if self.path == "/api/auto":
                state["auto"] = True  # ปิด Event อัตโนมัติตลอด ไม่ให้ปิดโหมดนี้แล้ว
                return self._json({"ok": True})
            if self.path == "/api/launch":
                exe = roblox_exe()
                if not exe:
                    return self._json({"error": "ไม่พบ RobloxPlayerBeta.exe"}, 404)
                with tray_lock:
                    _last_launch[0] = time.time()
                    subprocess.Popen([exe], cwd=os.path.dirname(exe))
                log("เปิด Roblox ใหม่")
                return self._json({"ok": True})
            if self.path == "/api/account/add":
                accounts.start_login(log)
                return self._json({"ok": True})
            if self.path == "/api/account/relogin":
                # บัญชีที่ต้องล็อกอินใหม่: เปิดหน้าล็อกอิน พอสำเร็จแล้วเปิดเกมให้เลย (ถ้าส่งลิงก์เกมมา)
                uid = int(data["userId"])
                target = (data.get("target") or "").strip()

                def after(_uid):
                    if target and not state["queue"]:
                        state["queue"] = "0/1"
                        run_queue([uid], target)
                accounts.start_login(log, uid, after)
                return self._json({"ok": True})
            if self.path == "/api/account/cancel":
                accounts.cancel_login()
                return self._json({"ok": True})
            if self.path == "/api/account/remove":
                accounts.remove_account(int(data["userId"]))
                log(f"ลบบัญชี {data['userId']}")
                return self._json({"ok": True})
            if self.path == "/api/account/reorder":
                accounts.reorder_accounts(data.get("userIds", []))
                return self._json({"ok": True})
            if self.path == "/api/account/note":
                accounts.update_account(int(data["userId"]), note=str(data.get("note", ""))[:60])
                return self._json({"ok": True})
            if self.path == "/api/account/check":
                st = accounts.check_account(int(data["userId"]))
                return self._json({"ok": True, "valid": st == "ok", "status": st})
            if self.path == "/api/target":
                accounts.parse_target(data.get("target"))  # ตรวจรูปแบบ
                save_settings({**load_settings(), "target": data["target"].strip()})
                return self._json({"ok": True})
            if self.path == "/api/game/save":
                target = (data.get("target") or "").strip()
                place_id, link_code = accounts.parse_target(target)
                info = accounts.game_info(place_id)
                s = load_settings()
                games = [g for g in s.get("games", []) if g["target"] != target]
                games.insert(0, {"target": target, "placeId": place_id, "private": bool(link_code),
                                 "name": (data.get("name") or "").strip()[:60] or info["name"], "icon": info["icon"]})
                save_settings({**s, "games": games, "target": target})
                log(f"บันทึกเกม {games[0]['name']}")
                return self._json({"ok": True})
            if self.path == "/api/game/remove":
                s = load_settings()
                save_settings({**s, "games": [g for g in s.get("games", []) if g["target"] != data.get("target")]})
                return self._json({"ok": True})
            if self.path == "/api/game/rename":
                s = load_settings()
                for g in s.get("games", []):
                    if g["target"] == data.get("target"):
                        g["name"] = str(data.get("name", "")).strip()[:60] or g["name"]
                save_settings(s)
                return self._json({"ok": True})
            if self.path == "/api/group/create":
                name = str(data.get("name", "")).strip()[:40]
                if not name:
                    return self._json({"error": "ตั้งชื่อกลุ่มก่อน"}, 400)
                ids = [int(u) for u in data.get("userIds", [])]

                def create(groups):
                    gid = max((g["id"] for g in groups), default=0) + 1
                    groups.append({"id": gid, "name": name, "userIds": ids})
                    return gid
                gid = edit_groups(create)
                log(f"สร้างกลุ่ม {name}")
                return self._json({"ok": True, "id": gid})
            if self.path == "/api/group/rename":
                name = str(data.get("name", "")).strip()[:40]
                if not name:
                    return self._json({"error": "ตั้งชื่อกลุ่มก่อน"}, 400)
                edit_groups(lambda gs: find_group(gs, int(data["id"])).update(name=name))
                return self._json({"ok": True})
            if self.path == "/api/group/remove":
                gid = int(data["id"])
                edit_groups(lambda gs: gs.remove(find_group(gs, gid)))
                log(f"ลบกลุ่ม {gid}")
                return self._json({"ok": True})
            if self.path == "/api/group/member":
                # เพิ่ม/ถอนบัญชี (จอ) เข้า-ออกจากกลุ่ม
                gid, uids, add = int(data["id"]), [int(u) for u in data.get("userIds", [])], bool(data.get("add"))

                def member(groups):
                    g = find_group(groups, gid)
                    cur = [u for u in g.get("userIds", []) if u not in uids]
                    g["userIds"] = cur + uids if add else cur
                    return g["name"]
                name = edit_groups(member)
                log(f"{'เพิ่ม' if add else 'ถอน'} {len(uids)} บัญชี {'เข้า' if add else 'ออกจาก'}กลุ่ม {name}")
                return self._json({"ok": True})
            if self.path == "/api/group/windows":
                # แสดงจอทั้งกลุ่ม (show=true) หรือพับจอทั้งกลุ่ม (show=false)
                g = find_group(list_groups(), int(data["id"]))
                show = bool(data.get("show"))
                order = {uid: i for i, uid in enumerate(g["userIds"])}  # เรียงตามลำดับจอแล้ว
                pids = []
                for p in hc.list_roblox():
                    acc = account_for_pid(p["pid"])
                    if acc and acc["userId"] in order:
                        pids.append((order[acc["userId"]], p["pid"]))
                pids.sort()
                if show:
                    # จัดจอของกลุ่มเป็นตาราง 2x2 ที่มุมซ้ายบน ตามลำดับในกลุ่ม แล้วดึงขึ้นมาด้านหน้า
                    w, h = window_size()
                    for i, pid in pids:
                        window_util.place_window(pid, window_util.cell_rect(i, w, h))
                n = window_util.show_many([pid for _, pid in pids], show)
                if not n:
                    return self._json({"error": f"กลุ่ม {g['name']} ยังไม่มีจอที่เปิดอยู่"}, 400)
                log(f"{'แสดง' if show else 'พับ'}จอกลุ่ม {g['name']} {n} จอ")
                return self._json({"ok": True, "count": n})
            if self.path == "/api/group/kill":
                # ปิดจอ Roblox ทุกจอของบัญชีในกลุ่มนี้
                g = find_group(list_groups(), int(data["id"]))
                members = set(g["userIds"])
                pids = window_pids(members)  # ไม่ปิดโปรเซสเบื้องหลัง (tray) ของ Roblox
                if not pids:
                    return self._json({"error": f"กลุ่ม {g['name']} ยังไม่มีจอที่เปิดอยู่"}, 400)
                _kill(pids)
                log(f"ปิดจอกลุ่ม {g['name']} {len(pids)} จอ")
                return self._json({"ok": True, "count": len(pids)})
            if self.path == "/api/verify":
                # เปิดบัญชีที่ Roblox ขอยืนยันตัวตนใหม่ จอเดียว ให้คุกกี้เป็นของบัญชีนี้ตอนผู้ใช้ยืนยัน
                if state["queue"]:
                    return self._json({"error": "กำลังเปิดบัญชีอื่นอยู่ รอสักครู่"}, 409)
                uid = int(data["userId"])
                msg = stuck_blocker() or mutex_blocker() or (verify_blocker() if verifying["uid"] != uid else None)
                if msg:
                    return self._json({"error": msg}, 409)
                verifying["uid"] = None
                target = (data.get("target") or load_settings().get("target", "")).strip()
                accounts.parse_target(target)
                _kill(window_pids({uid}))  # ไม่ปิดโปรเซสเบื้องหลัง (tray) ของ Roblox
                state["queue"] = "0/1"
                threading.Thread(target=run_queue, args=([uid], target, False, True), daemon=True).start()
                return self._json({"ok": True})
            if self.path == "/api/play":
                if state["queue"]:
                    return self._json({"error": "กำลังเปิดบัญชีอื่นอยู่ รอสักครู่"}, 409)
                msg = stuck_blocker()
                if msg:
                    return self._json({"error": msg}, 409)
                msg = mutex_blocker()
                if msg:
                    return self._json({"error": msg, "mutexBlocked": True}, 409)
                msg = verify_blocker()
                if msg:
                    return self._json({"error": msg}, 409)
                target = (data.get("target") or load_settings().get("target", "")).strip()
                accounts.parse_target(target)
                save_settings({**load_settings(), "target": target})
                ids = [int(x) for x in data.get("userIds", [])] or [a["userId"] for a in accounts.list_accounts()]
                force = bool(data.get("force"))
                if not force:
                    msg = update_blocker()
                    if msg:
                        return self._json({"error": msg, "updatePending": True}, 409)
                state["queue"] = f"0/{len(ids)}"
                threading.Thread(target=run_queue, args=(ids, target, force), daemon=True).start()
                return self._json({"ok": True})
            if self.path == "/api/smallwindow":
                sw = small_window_setting()
                if "enabled" in data:
                    sw["enabled"] = bool(data["enabled"])
                if data.get("size") in WINDOW_SIZES:
                    sw["size"] = data["size"]
                save_settings({**load_settings(), "smallWindow": sw})
                log(f"จอเล็กตอนเปิด: {'เปิด ' + sw['size'] if sw['enabled'] else 'ปิด (ใช้ขนาดของ Roblox)'}")
                return self._json({"ok": True})
            if self.path == "/api/minimize":
                save_settings({**load_settings(), "minimizeOnLaunch": bool(data.get("enabled"))})
                log("พับจอหลังเปิดเกม: " + ("เปิด" if data.get("enabled") else "ปิด"))
                return self._json({"ok": True})
            if self.path == "/api/afk":
                anti_afk.configure(data.get("enabled"), data.get("interval"), data.get("key"))
                s = anti_afk.state
                save_settings({**load_settings(), "antiAfk": {"enabled": s["enabled"], "interval": s["interval"], "key": s["key"]}})
                return self._json({"ok": True})
            if self.path == "/api/afk/run":
                anti_afk.run_now()
                return self._json({"ok": True})
            if self.path == "/api/focus":
                pid = int(data["pid"])
                # เช็คชื่อ exe ของ pid ตรงๆ เร็วกว่าเรียก tasklist ทั้งเครื่อง
                if not (hc.get_exe_path(pid) or "").lower().endswith("\\" + hc.PROCESS_NAME.lower()):
                    return self._json({"error": "ไม่ใช่โปรเซส Roblox"}, 400)
                window_util.focus(pid)
                return self._json({"ok": True})
            if self.path == "/api/kill":
                pid = int(data["pid"])
                if pid not in {p["pid"] for p in hc.list_roblox()}:
                    return self._json({"error": "ไม่ใช่โปรเซส Roblox"}, 400)
                if pid in window_util.main_windows([pid]):
                    _kill([pid])
                elif pid == mutex_guard.owner_pid():  # จอที่แย่ง Mutex ไปถือ: ต้องปิดถึงจะเปิดจอใหม่ได้
                    subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, creationflags=0x08000000)
                else:
                    # โปรเซสเบื้องหลัง (tray): บังคับปิดแล้ว Roblox ค้าง จอใหม่ทุกจอแครช — ใช้ ปิดทุกจอ แทน
                    return self._json({"error": "ไม่ปิดโปรเซสเบื้องหลังของ Roblox ทีละตัว (ปิดแล้ว Roblox จะค้าง "
                                                "เปิดจอใหม่ไม่ได้) ถ้าต้องการปิดจริง กด ปิดทุกจอ"}, 409)
                log(f"PID {pid}: ปิดโปรแกรมแล้ว")
                return self._json({"ok": True})
            if self.path == "/api/queue/stop":
                # หยุดฉุกเฉิน: เลิกเปิดบัญชีที่เหลือในคิว (รวมที่หยุดรอยืนยันตัวตน) แต่ไม่ปิดจอที่เปิดอยู่
                had = bool(state["queue"])
                queue_gen[0] += 1
                state["queue"] = None
                state["waitVerify"] = None
                log("หยุดคิวฉุกเฉิน: เลิกเปิดบัญชีที่เหลือ (จอที่เปิดอยู่ยังอยู่)" if had else "หยุดคิว: ไม่มีคิวที่กำลังเปิด")
                return self._json({"ok": True, "stopped": had})
            if self.path == "/api/killall":
                # ปิดทุกจอ: ไม่เหลือจอให้ Roblox จำผิด จึงบังคับปิดได้ทันที (รวมโปรเซสเบื้องหลัง) และล้างสถานะค้าง
                queue_gen[0] += 1  # หยุดคิวที่กำลังเปิดอยู่ก่อน ไม่งั้นจอจะเด้งขึ้นมาใหม่หลังปิด
                state["queue"] = None
                pids = [p["pid"] for p in hc.list_roblox()]
                for pid in pids:
                    subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, creationflags=0x08000000)
                log(f"ปิดโปรแกรม Roblox ทั้งหมดแล้ว ({len(pids)} โปรเซส)")
                return self._json({"ok": True, "count": len(pids)})
        except Exception as ex:
            return self._json({"error": str(ex)}, 500)
        self._json({"error": "not found"}, 404)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    mutex_guard.start()
    set.update(challenged, load_settings().get("challenged", []))
    anti_afk.start(get_pids=lambda: [p["pid"] for p in hc.list_roblox()],
                   is_busy=lambda: bool(state["queue"]) or accounts.login_state.get("running"),
                   log=log, settings=load_settings().get("antiAfk"))
    threading.Thread(target=auto_loop, daemon=True).start()
    threading.Thread(target=latest_version, daemon=True).start()
    url = f"http://{HOST}:{PORT}"
    print(f"Roblox Multi กำลังทำงานที่ {url}  (Ctrl+C เพื่อหยุด)")
    threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()

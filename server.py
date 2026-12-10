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
import vdesk
import window_util

HOST, PORT = "127.0.0.1", 8787
HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS = os.path.join(HERE, "settings.json")

state = {"auto": True, "log": [], "queue": None}
done_pids = set()
lock = threading.Lock()


def log(msg):
    with lock:
        state["log"].insert(0, time.strftime("%H:%M:%S ") + msg)
        del state["log"][100:]
    print(msg)


def close_pid(pid):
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


def desk_settings():
    """{"enabled": จัดอัตโนมัติไหม, "map": {userId: เลข Desktop}}"""
    d = load_settings().get("desktops") or {}
    return {"enabled": bool(d.get("enabled", True)), "map": {int(k): int(v) for k, v in (d.get("map") or {}).items() if int(v) > 0}}


def save_desk(enabled=None, assign=None):
    """assign = {userId: เลข Desktop (0 = ไม่กำหนด)}"""
    s = load_settings()
    d = desk_settings()
    if enabled is not None:
        d["enabled"] = bool(enabled)
    for uid, n in (assign or {}).items():
        if n:
            d["map"][int(uid)] = int(n)
        else:
            d["map"].pop(int(uid), None)
    save_settings({**s, "desktops": {"enabled": d["enabled"], "map": {str(k): v for k, v in d["map"].items()}}})


_desk_warned = set()
desk_cache = {}  # {pid: เลข Desktop ที่จออยู่} อัปเดตทุกรอบของ auto_loop ให้หน้าเว็บอ่าน


def scan_desktops(pids):
    """{pid: (hwnd, เลข Desktop)} ของจอที่หน้าต่างขึ้นแล้ว"""
    wins = window_util.main_windows(pids)
    desks = vdesk.desktops_of(wins.values()) if not vdesk.ERROR else {}
    global desk_cache
    found = {pid: (h, desks.get(h)) for pid, h in wins.items()}
    desk_cache = {pid: d for pid, (_, d) in found.items()}  # แทนทั้งก้อน หน้าเว็บจะไม่เห็นค่าว่างระหว่างอัปเดต
    return found


def arrange_desktops(force=False):
    """ย้ายจอที่อยู่ผิด Desktop ไป Desktop ที่กำหนดไว้ให้บัญชีนั้น คืนจำนวนจอที่ย้าย"""
    d = desk_settings()
    if vdesk.ERROR:
        return 0
    if not vdesk.lock.acquire(blocking=False):
        return 0  # กัน AFK กำลังยืมจอไปกดปุ่ม รอรอบหน้า
    moved = 0
    try:
        pids = [p["pid"] for p in hc.list_roblox()]
        found = scan_desktops(pids)
        if not (d["enabled"] or force) or not d["map"]:
            return 0
        slots = account_slots()
        for pid, (hwnd, cur) in found.items():
            acc = account_for_pid(pid)
            want = d["map"].get(acc["userId"]) if acc else None
            if not want or cur is None or cur == want:
                continue
            try:
                vdesk.move(hwnd, want)
                desk_cache[pid] = want
                moved += 1
                _desk_warned.discard(pid)
                log(f"จอ #{slots.get(acc['userId'], '?')} {acc['username']}: ย้ายไป Desktop {want}")
            except Exception as ex:
                if pid not in _desk_warned:
                    _desk_warned.add(pid)
                    log(f"จอ #{slots.get(acc['userId'], '?')} {acc['username']}: ย้ายไป Desktop {want} ไม่ได้ ({ex})")
    finally:
        vdesk.lock.release()
    return moved


def capture_desktops():
    """จำ Desktop ที่แต่ละจอ (ที่รู้บัญชี) อยู่ตอนนี้ เป็นค่าที่กำหนดของบัญชีนั้น"""
    assign = {}
    for pid, (_, n) in scan_desktops([p["pid"] for p in hc.list_roblox()]).items():
        acc = account_for_pid(pid)
        if acc and n:
            assign[acc["userId"]] = n
    save_desk(assign=assign)
    return len(assign)


def auto_loop():
    while True:
        try:
            label_windows()
        except Exception:
            pass
        try:
            arrange_desktops()
        except Exception as ex:
            log(f"จัด Desktop: {ex}")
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
    if launcher != latest and n:
        return (f"Roblox มีอัปเดตใหม่ ({latest}) — ถ้าเปิดจอใหม่ตอนนี้ ตัวอัปเดตของ Roblox จะปิดจอที่เปิดอยู่ทั้ง {n} จอ "
                f"ให้ปิดทุกจอแล้วเปิดใหม่ หรือกดเปิดต่อถ้ายอมให้จอเดิมปิด")
    return None


def launch_one(user_id, target, wait=True, force=False):
    """เปิดบัญชีเดียว แล้วรอจนจอใหม่ขึ้นและปิด Event ได้ ก่อนเปิดจอถัดไป"""
    if not force:
        msg = update_blocker()
        if msg:
            raise UpdatePending(msg)
    before = {p["pid"] for p in hc.list_roblox()}
    # ให้จอเดิมทุกจอถูกปิด Event ก่อน ไม่งั้นจอใหม่จะไปรวมกับจอเก่า
    for pid in before - done_pids:
        try:
            close_pid(pid)
        except Exception:
            pass
    # จอที่ไม่รู้บัญชี เช่น Roblox ที่ Windows เปิดเองตอนเข้าเครื่อง (--launch-to-tray)
    # ลิงก์เปิดเกมอาจถูกส่งเข้าโปรเซสนี้แทนการเปิดจอใหม่
    unknown = [pid for pid in before if account_for_pid(pid) is None]
    name = accounts.launch(user_id, target)
    log(f"{name}: กำลังเปิดเกม")
    if not wait:
        return
    start = time.time()
    deadline = start + 60
    while time.time() < deadline:
        time.sleep(1.5)
        alive = {p["pid"] for p in hc.list_roblox()}
        new = alive - before
        still_unknown = [pid for pid in unknown if pid in alive]
        if not new and len(still_unknown) == 1 and time.time() - start > 15:
            remember_pid(still_unknown[0], user_id)
            log(f"{name}: เกมเปิดในจอ Roblox ที่เปิดค้างไว้ (PID {still_unknown[0]}) — ผูกจอนี้กับบัญชีแล้ว")
            return
        for pid in new:
            if pid not in done_pids:
                try:
                    close_pid(pid)
                except Exception:
                    pass
        if new and new <= done_pids:
            log(f"{name}: เปิดแล้ว (PID {', '.join(map(str, new))})")
            return
    log(f"{name}: ไม่เห็นจอใหม่ภายใน 60 วินาที")


def run_queue(user_ids, target, force=False):
    try:
        for i, uid in enumerate(user_ids):
            state["queue"] = f"{i + 1}/{len(user_ids)}"
            try:
                launch_one(uid, target, force=force)
            except UpdatePending as ex:
                log(f"หยุดเปิดต่อ: {ex}")
                break
            except Exception as ex:
                log(f"บัญชี {uid}: {ex}")
    finally:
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
    for p in hc.list_roblox():
        try:
            hs = hc.find_singleton_handles(p["pid"])
            p["event"] = any(h[2].endswith("ROBLOX_singletonEvent") for h in hs)
            p["mutex"] = any(h[2].endswith("ROBLOX_singletonMutex") for h in hs)
            p["error"] = None
        except Exception as ex:
            p["error"] = str(ex)
            p["event"] = p["mutex"] = None
        acc = account_for_pid(p["pid"])
        p["account"] = {"userId": acc["userId"], "username": acc["username"], "displayName": acc["displayName"], "note": acc["note"]} if acc else None
        p["slot"] = slots.get(acc["userId"]) if acc else None
        p["desktop"] = desk_cache.get(p["pid"])
        procs.append(p)
    procs.sort(key=lambda p: (p["slot"] is None, p["slot"] or 0))  # เรียงตามลำดับจอ จอที่ไม่รู้บัญชีไปท้าย
    with lock:
        return {"auto": state["auto"], "procs": procs, "log": list(state["log"][:30]), "exe": roblox_exe(),
                "accounts": accounts.list_accounts(), "login": dict(accounts.login_state),
                "queue": state["queue"], "target": load_settings().get("target", ""),
                "games": load_settings().get("games", []), "mutex": dict(mutex_guard.state),
                "afk": anti_afk.public_state(),
                "desktops": {**desk_settings(), **vdesk.info()}}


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
                state["auto"] = bool(data.get("enabled"))
                log("โหมดอัตโนมัติ: " + ("เปิด" if state["auto"] else "ปิด"))
                return self._json({"ok": True})
            if self.path == "/api/launch":
                exe = roblox_exe()
                if not exe:
                    return self._json({"error": "ไม่พบ RobloxPlayerBeta.exe"}, 404)
                subprocess.Popen([exe], cwd=os.path.dirname(exe))
                log("เปิด Roblox ใหม่")
                return self._json({"ok": True})
            if self.path == "/api/account/add":
                accounts.start_login(log)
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
                ok = accounts.check_account(int(data["userId"]))
                return self._json({"ok": True, "valid": ok})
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
            if self.path == "/api/play":
                if state["queue"]:
                    return self._json({"error": "กำลังเปิดบัญชีอื่นอยู่ รอสักครู่"}, 409)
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
            if self.path == "/api/afk":
                anti_afk.configure(data.get("enabled"), data.get("interval"), data.get("key"))
                s = anti_afk.state
                save_settings({**load_settings(), "antiAfk": {"enabled": s["enabled"], "interval": s["interval"], "key": s["key"]}})
                return self._json({"ok": True})
            if self.path == "/api/afk/run":
                anti_afk.run_now()
                return self._json({"ok": True})
            if self.path == "/api/desktop/set":
                n = int(data.get("desktop") or 0)
                if not 0 <= n <= 20:
                    return self._json({"error": "เลข Desktop ต้องอยู่ระหว่าง 1-20"}, 400)
                ids = [int(x) for x in data.get("userIds", [])]
                save_desk(assign={uid: n for uid in ids})
                return self._json({"ok": True, "moved": arrange_desktops()})
            if self.path == "/api/desktop/auto":
                save_desk(enabled=bool(data.get("enabled")))
                log("จัดจอเข้า Desktop อัตโนมัติ: " + ("เปิด" if data.get("enabled") else "ปิด"))
                return self._json({"ok": True, "moved": arrange_desktops()})
            if self.path == "/api/desktop/apply":
                moved = arrange_desktops(force=True)
                log(f"จัดจอเข้า Desktop: ย้าย {moved} จอ")
                return self._json({"ok": True, "moved": moved})
            if self.path == "/api/desktop/capture":
                n = capture_desktops()
                log(f"จำ Desktop ปัจจุบันของ {n} บัญชีแล้ว")
                return self._json({"ok": True, "count": n})
            if self.path == "/api/desktop/go":
                vdesk.go(int(data["desktop"]))
                return self._json({"ok": True})
            if self.path == "/api/focus":
                pid = int(data["pid"])
                if pid not in {p["pid"] for p in hc.list_roblox()}:
                    return self._json({"error": "ไม่ใช่โปรเซส Roblox"}, 400)
                window_util.focus(pid)
                return self._json({"ok": True})
            if self.path == "/api/kill":
                pid = int(data["pid"])
                if pid not in {p["pid"] for p in hc.list_roblox()}:
                    return self._json({"error": "ไม่ใช่โปรเซส Roblox"}, 400)
                subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, creationflags=0x08000000)
                log(f"PID {pid}: ปิดโปรแกรมแล้ว")
                return self._json({"ok": True})
        except Exception as ex:
            return self._json({"error": str(ex)}, 500)
        self._json({"error": "not found"}, 404)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    mutex_guard.start()
    anti_afk.start(get_pids=lambda: [p["pid"] for p in hc.list_roblox()],
                   is_busy=lambda: bool(state["queue"]) or accounts.login_state.get("running"),
                   log=log, settings=load_settings().get("antiAfk"))
    threading.Thread(target=auto_loop, daemon=True).start()
    threading.Thread(target=latest_version, daemon=True).start()
    url = f"http://{HOST}:{PORT}"
    print(f"Roblox Multi กำลังทำงานที่ {url}  (Ctrl+C เพื่อหยุด)")
    threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()

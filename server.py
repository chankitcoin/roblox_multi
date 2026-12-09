"""Roblox Multi — หน้าควบคุมผ่านเว็บ  http://127.0.0.1:8787"""
import glob
import json
import os
import subprocess
import sys
import threading
import time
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


def auto_loop():
    while True:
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


def launch_one(user_id, target, wait=True):
    """เปิดบัญชีเดียว แล้วรอจนจอใหม่ขึ้นและปิด Event ได้ ก่อนเปิดจอถัดไป"""
    before = {p["pid"] for p in hc.list_roblox()}
    # ให้จอเดิมทุกจอถูกปิด Event ก่อน ไม่งั้นจอใหม่จะไปรวมกับจอเก่า
    for pid in before - done_pids:
        try:
            close_pid(pid)
        except Exception:
            pass
    name = accounts.launch(user_id, target)
    log(f"{name}: กำลังเปิดเกม")
    if not wait:
        return
    deadline = time.time() + 60
    while time.time() < deadline:
        time.sleep(1.5)
        new = {p["pid"] for p in hc.list_roblox()} - before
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


def run_queue(user_ids, target):
    try:
        for i, uid in enumerate(user_ids):
            state["queue"] = f"{i + 1}/{len(user_ids)}"
            try:
                launch_one(uid, target)
            except Exception as ex:
                log(f"บัญชี {uid}: {ex}")
    finally:
        state["queue"] = None


def roblox_exe():
    paths = glob.glob(os.path.expandvars(r"%LOCALAPPDATA%\Roblox\Versions\*\RobloxPlayerBeta.exe"))
    paths += glob.glob(r"C:\Program Files (x86)\Roblox\Versions\*\RobloxPlayerBeta.exe")
    return max(paths, key=os.path.getmtime) if paths else None


def status():
    procs = []
    for p in hc.list_roblox():
        try:
            hs = hc.find_singleton_handles(p["pid"])
            p["event"] = any(h[2].endswith("ROBLOX_singletonEvent") for h in hs)
            p["mutex"] = any(h[2].endswith("ROBLOX_singletonMutex") for h in hs)
            p["error"] = None
        except Exception as ex:
            p["error"] = str(ex)
            p["event"] = p["mutex"] = None
        acc = accounts.account_for_cmdline(hc.get_cmdline(p["pid"]))
        p["account"] = {"userId": acc["userId"], "username": acc["username"], "displayName": acc["displayName"], "note": acc["note"]} if acc else None
        procs.append(p)
    with lock:
        return {"auto": state["auto"], "procs": procs, "log": list(state["log"][:30]), "exe": roblox_exe(),
                "accounts": accounts.list_accounts(), "login": dict(accounts.login_state),
                "queue": state["queue"], "target": load_settings().get("target", ""),
                "games": load_settings().get("games", []), "mutex": dict(mutex_guard.state),
                "afk": anti_afk.public_state()}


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
                state["queue"] = f"0/{len(ids)}"
                threading.Thread(target=run_queue, args=(ids, target), daemon=True).start()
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
    url = f"http://{HOST}:{PORT}"
    print(f"Roblox Multi กำลังทำงานที่ {url}  (Ctrl+C เพื่อหยุด)")
    threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()

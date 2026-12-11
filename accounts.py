"""จัดการบัญชี Roblox หลายบัญชี

- เก็บ .ROBLOSECURITY ของแต่ละบัญชีใน accounts.json โดยเข้ารหัสด้วย Windows DPAPI
  (ถอดได้เฉพาะ Windows user คนนี้บนเครื่องนี้)
- เพิ่มบัญชี: เปิดหน้าต่าง Chrome แยก (โปรไฟล์ชั่วคราว) ให้ผู้ใช้ล็อกอินเอง แล้วอ่าน cookie หลังล็อกอินสำเร็จ
- เปิดเกม: ขอ authentication ticket ครั้งเดียวจาก Roblox แล้วเปิด roblox-player: URI
"""
import base64
import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
STORE = os.path.join(HERE, "accounts.json")
COOKIE = ".ROBLOSECURITY"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"

_lock = threading.Lock()


# ---------------- DPAPI ----------------
class _BLOB(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


_crypt32 = ctypes.WinDLL("crypt32")
_k32 = ctypes.WinDLL("kernel32")
_ENTROPY = b"RobloxMulti-v1"


def _blob(data):
    buf = ctypes.create_string_buffer(data, len(data))
    return _BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _dpapi(data, protect):
    src, _k1 = _blob(data)
    ent, _k2 = _blob(_ENTROPY)
    out = _BLOB()
    fn = _crypt32.CryptProtectData if protect else _crypt32.CryptUnprotectData
    if not fn(ctypes.byref(src), None, ctypes.byref(ent), None, None, 0x1, ctypes.byref(out)):
        raise OSError("DPAPI ล้มเหลว")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        _k32.LocalFree(out.pbData)


def _enc(s):
    return base64.b64encode(_dpapi(s.encode(), True)).decode()


def _dec(s):
    return _dpapi(base64.b64decode(s), False).decode()


# ---------------- storage ----------------
def _load():
    if not os.path.exists(STORE):
        return []
    with open(STORE, encoding="utf-8") as f:
        return json.load(f)


def _save(accs):
    tmp = STORE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(accs, f, ensure_ascii=False, indent=2)
    os.replace(tmp, STORE)


def list_accounts():
    """ข้อมูลบัญชีสำหรับหน้าเว็บ (ไม่มี cookie)"""
    with _lock:
        return [{k: v for k, v in a.items() if k != "cookie"} for a in _load()]


def _get(user_id):
    for a in _load():
        if a["userId"] == user_id:
            return a
    raise KeyError("ไม่พบบัญชีนี้")


def remove_account(user_id):
    with _lock:
        _save([a for a in _load() if a["userId"] != user_id])


def reorder_accounts(user_ids):
    """เรียงบัญชีตามลำดับที่ลากในหน้าเว็บ (บัญชีที่ไม่อยู่ในรายการไปต่อท้าย)"""
    order = {int(u): i for i, u in enumerate(user_ids)}
    with _lock:
        accs = _load()
        accs.sort(key=lambda a: order.get(a["userId"], len(order)))
        _save(accs)


def update_account(user_id, **fields):
    with _lock:
        accs = _load()
        for a in accs:
            if a["userId"] == user_id:
                a.update({k: v for k, v in fields.items() if k in ("note", "lastLaunch", "valid", "moderated")})
        _save(accs)


def _upsert(cookie, user):
    """บันทึกบัญชี — ถ้ามีอยู่แล้ว (ล็อกอินใหม่) อัปเดตที่เดิม ลำดับจอ โน้ต และกลุ่มไม่เปลี่ยน"""
    with _lock:
        accs = _load()
        fresh = {"username": user["name"], "displayName": user.get("displayName") or user["name"],
                 "valid": True, "moderated": False, "cookie": _enc(cookie)}
        old = next((a for a in accs if a["userId"] == user["id"]), None)
        if old:
            old.update(fresh)
        else:
            accs.append({"userId": user["id"], "note": "", "added": time.strftime("%Y-%m-%d %H:%M"),
                         "lastLaunch": None, **fresh})
        _save(accs)


# ---------------- Roblox web API ----------------
def _req(url, cookie, method="GET", headers=None, body=None):
    h = {"User-Agent": UA, "Cookie": f"{COOKIE}={cookie}", "Referer": "https://www.roblox.com/",
         "Origin": "https://www.roblox.com", "Accept": "application/json"}
    h.update(headers or {})
    data = None if body is None else json.dumps(body).encode()
    if data is not None:
        h["Content-Type"] = "application/json"
    r = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def session_status(cookie):
    """("ok", user) | ("moderated", None) = Roblox ลงโทษบัญชี (แบน/คำเตือนที่ยังไม่กดยอมรับ)
    | ("expired", None) = ต้องล็อกอินใหม่ | ("error", HTTP code)"""
    code, _, body = _req("https://users.roblox.com/v1/users/authenticated", cookie)
    if code == 200:
        return "ok", json.loads(body)
    if code == 403 and b"moderated" in body.lower():
        return "moderated", None
    if code == 401:
        return "expired", None
    return "error", code


def whoami(cookie):
    st, user = session_status(cookie)
    return user if st == "ok" else None


MODERATED_MSG = "บัญชีโดน Roblox ลงโทษ (แบนหรือคำเตือน) — กด \"ดูบัญชี\" เพื่อดูรายละเอียด ถ้าเป็นคำเตือนให้กดยอมรับในหน้านั้น"


def _auth_ticket(cookie):
    url = "https://auth.roblox.com/v1/authentication-ticket"
    extra = {"RBXAuthenticationNegotiation": "1"}
    code, hdr, _ = _req(url, cookie, "POST", extra, {})
    token = {k.lower(): v for k, v in hdr.items()}.get("x-csrf-token")
    if token:
        extra["X-CSRF-TOKEN"] = token
        code, hdr, _ = _req(url, cookie, "POST", extra, {})
    ticket = {k.lower(): v for k, v in hdr.items()}.get("rbx-authentication-ticket")
    if not ticket:
        if code == 401:
            raise PermissionError("เซสชันหมดอายุ — ต้องเพิ่มบัญชีใหม่")
        raise RuntimeError(f"ขอ ticket ไม่สำเร็จ (HTTP {code})")
    return ticket


def _post_csrf(url, cookie, body):
    """POST ไปยัง API ของ Roblox ที่ต้องใช้ X-CSRF-TOKEN (ยิงครั้งแรกเพื่อรับ token แล้วยิงซ้ำ)"""
    code, hdr, data = _req(url, cookie, "POST", {}, body)
    token = {k.lower(): v for k, v in hdr.items()}.get("x-csrf-token")
    if code == 403 and token:
        code, hdr, data = _req(url, cookie, "POST", {"X-CSRF-TOKEN": token}, body)
    return code, data


_share_cache = {}


def resolve_share(share_code, cookie=None):
    """ลิงก์ roblox.com/share?code=...&type=Server -> (placeId, linkCode)
    API นี้ต้องล็อกอิน: ใช้ cookie ที่ให้มา หรือบัญชีที่บันทึกไว้บัญชีแรกที่ใช้ได้"""
    if share_code in _share_cache:
        return _share_cache[share_code]
    cookies = [cookie] if cookie else []
    with _lock:
        cookies += [_dec(a["cookie"]) for a in _load() if a.get("valid", True)]
    if not cookies:
        raise ValueError("ลิงก์ share ต้องมีบัญชีที่บันทึกไว้อย่างน้อย 1 บัญชีเพื่ออ่านลิงก์")
    last = None
    for ck in cookies[:3]:
        code, data = _post_csrf("https://apis.roblox.com/sharelinks/v1/resolve-link", ck,
                                {"linkId": share_code, "linkType": "Server"})
        if code == 401:
            last = "บัญชีหมดอายุ"
            continue
        if code != 200:
            last = f"HTTP {code}"
            continue
        inv = (json.loads(data) or {}).get("privateServerInviteData") or {}
        if inv.get("status") != "Valid" or not inv.get("placeId") or not inv.get("linkCode"):
            raise ValueError(f"ลิงก์เซิร์ฟ VIP ใช้ไม่ได้ (สถานะ: {inv.get('status') or 'ไม่ทราบ'}) — อาจหมดอายุหรือถูกรีเซ็ต")
        result = (int(inv["placeId"]), str(inv["linkCode"]))
        _share_cache[share_code] = result
        return result
    raise ValueError(f"อ่านลิงก์เซิร์ฟ VIP ไม่สำเร็จ ({last})")


def parse_target(text, cookie=None):
    """รับลิงก์เกม / Place ID / ลิงก์เซิร์ฟ VIP (ทั้งแบบเก่าและแบบ share?code=) คืน (placeId, linkCode)"""
    text = (text or "").strip()
    if text.isdigit():
        return int(text), None
    share = re.search(r"roblox\.com/share\?[^ ]*\bcode=([0-9a-f]+)", text, re.I)
    if share:
        t = re.search(r"[?&]type=(\w+)", text)
        if t and t.group(1).lower() != "server":
            raise ValueError(f"ลิงก์ share ประเภท {t.group(1)} ยังไม่รองรับ — รองรับเฉพาะ type=Server (เซิร์ฟ VIP)")
        return resolve_share(share.group(1), cookie)
    m = re.search(r"/games/(\d+)", text) or re.search(r"[?&]placeId=(\d+)", text, re.I)
    if not m:
        raise ValueError("ไม่เข้าใจลิงก์ — ใส่ Place ID, ลิงก์ roblox.com/games/... หรือลิงก์เซิร์ฟ VIP roblox.com/share?code=...")
    link = re.search(r"privateServerLinkCode=([\w-]+)", text)
    return int(m.group(1)), (link.group(1) if link else None)


def game_info(place_id):
    """ดึงชื่อเกมและไอคอนจาก API สาธารณะของ Roblox (ไม่ใช้ cookie)"""
    def get(url):
        r = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
        with urllib.request.urlopen(r, timeout=10) as resp:
            return json.loads(resp.read())
    info = {"name": f"Place {place_id}", "icon": None}
    try:
        uni = get(f"https://apis.roblox.com/universes/v1/places/{place_id}/universe")["universeId"]
        g = get(f"https://games.roblox.com/v1/games?universeIds={uni}")["data"]
        if g:
            info["name"] = g[0]["name"]
        ic = get(f"https://thumbnails.roblox.com/v1/games/icons?universeIds={uni}&size=150x150&format=Png")["data"]
        if ic and ic[0].get("imageUrl"):
            info["icon"] = ic[0]["imageUrl"]
    except Exception:
        pass
    return info


def _player_command():
    """คำสั่งที่ Windows ใช้เปิดลิงก์ roblox-player: (เช่น "...\\RobloxPlayerBeta.exe" %1) — None ถ้าอ่านไม่ได้"""
    import winreg
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(root, r"Software\Classes\roblox-player\shell\open\command") as k:
                cmd = winreg.QueryValue(k, None)
        except OSError:
            continue
        m = re.match(r'\s*"([^"]+)"\s*(.*)$', cmd or "")
        if m and os.path.exists(m.group(1)) and "%1" in m.group(2):
            return m.group(1), m.group(2)
    return None


def _open_uri(uri):
    """เปิดลิงก์ roblox-player: โดยเรียก exe ตรงๆ ตามคำสั่งใน registry
    เร็วกว่า os.startfile ราว 5 วินาทีต่อจอ (ผ่าน shell ของ Windows ช้ากว่ากว่าโปรเซสจะเริ่ม)"""
    cmd = _player_command()
    if not cmd:
        return os.startfile(uri)
    exe, args = cmd
    import subprocess
    # DETACHED + NEW_PROCESS_GROUP: ปิดหน้าต่าง start.bat แล้วจอ Roblox ไม่ปิดตาม
    subprocess.Popen(f'"{exe}" {args.replace("%1", uri)}', cwd=os.path.dirname(exe), close_fds=True,
                     creationflags=0x00000008 | 0x00000200)


_prefetched = {}  # {user_id: (เวลา, target, ticket)} ตั๋วที่ขอไว้ล่วงหน้าระหว่างรอจอก่อนหน้า
PREFETCH_MAX_AGE = 30  # ตั๋วเข้าเกมมีอายุสั้น ใช้เฉพาะที่เพิ่งขอมา


def prefetch(user_id, target):
    """ขอตั๋วเข้าเกม (และแปลงลิงก์เกม) ไว้ก่อน ระหว่างที่จอก่อนหน้ายังโหลดอยู่ พอถึงคิวจะเปิดได้ทันที
    ขอไม่ได้ก็ไม่เป็นไร ตอนเปิดจริงจะขอใหม่ตามปกติ"""
    try:
        with _lock:
            cookie = _dec(_get(user_id)["cookie"])
        parse_target(target, cookie)
        _prefetched[user_id] = (time.time(), target, _auth_ticket(cookie))
    except Exception:
        pass


def launch(user_id, target):
    with _lock:
        acc = _get(user_id)
        cookie = _dec(acc["cookie"])
    place_id, link_code = parse_target(target, cookie)
    pre = _prefetched.pop(user_id, None)
    try:
        if pre and pre[1] == target and time.time() - pre[0] < PREFETCH_MAX_AGE:
            ticket = pre[2]
        else:
            ticket = _auth_ticket(cookie)
    except Exception:
        st, _ = session_status(cookie)
        if st == "moderated":
            update_account(user_id, valid=False, moderated=True)
            raise PermissionError(MODERATED_MSG)
        if st == "expired":
            update_account(user_id, valid=False, moderated=False)
        raise
    btid = str(int(time.time() * 1000)) + str(user_id)[-4:]
    if link_code:
        pl = (f"https://assetgame.roblox.com/game/PlaceLauncher.ashx?request=RequestPrivateGame"
              f"&browserTrackerId={btid}&placeId={place_id}&linkCode={link_code}")
    else:
        pl = (f"https://assetgame.roblox.com/game/PlaceLauncher.ashx?request=RequestGame"
              f"&browserTrackerId={btid}&placeId={place_id}&isPlayTogetherGame=false")
    uri = ("roblox-player:1+launchmode:play"
           f"+gameinfo:{ticket}"
           f"+launchtime:{int(time.time() * 1000)}"
           f"+placelauncherurl:{urllib.parse.quote(pl, safe='')}"
           f"+browsertrackerid:{btid}"
           "+robloxLocale:th_th+gameLocale:th_th+channel:+LaunchExp:InApp")
    _remember_tracker(btid, user_id)
    _open_uri(uri)
    update_account(user_id, lastLaunch=time.strftime("%Y-%m-%d %H:%M"), valid=True, moderated=False)
    return acc["username"]


# ---------------- จอไหนเป็นบัญชีไหน ----------------
TRACKERS = os.path.join(HERE, "trackers.json")


def _remember_tracker(btid, user_id):
    with _lock:
        try:
            with open(TRACKERS, encoding="utf-8") as f:
                m = json.load(f)
        except Exception:
            m = {}
        m[btid] = user_id
        m = dict(list(m.items())[-300:])
        with open(TRACKERS, "w", encoding="utf-8") as f:
            json.dump(m, f)


def account_for_cmdline(cmd):
    """หาบัญชีจาก browsertrackerid ใน command line ของ RobloxPlayerBeta.exe"""
    m = re.search(r"browsertrackerid:(\d+)", cmd or "")
    if not m:
        return None
    btid = m.group(1)
    try:
        with open(TRACKERS, encoding="utf-8") as f:
            uid = json.load(f).get(btid)
    except Exception:
        uid = None
    accs = list_accounts()
    if uid is None and len(btid) == 17:
        # จอที่เปิดก่อนมีระบบบันทึก: btid = เวลา(13 หลัก) + 4 หลักท้ายของ userId
        cands = [a for a in accs if str(a["userId"]).endswith(btid[13:])]
        uid = cands[0]["userId"] if len(cands) == 1 else None
    return next((a for a in accs if a["userId"] == uid), None)


def check_account(user_id):
    with _lock:
        cookie = _dec(_get(user_id)["cookie"])
    st, _ = session_status(cookie)
    if st == "error":
        raise RuntimeError("ตรวจไม่ได้ตอนนี้ ลองใหม่ภายหลัง")
    update_account(user_id, valid=st == "ok", moderated=st == "moderated")
    return st


# ---------------- login capture ----------------
login_state = {"running": False, "message": ""}


def _find_browser():
    cands = [
        os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
    ]
    return next((c for c in cands if os.path.exists(c)), None)


def _free_port():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _tabs(port):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=3) as r:
        return [t for t in json.loads(r.read()) if t.get("type") == "page"]


def _logged_in_url(url):
    """อยู่บน roblox.com แต่พ้นหน้าล็อกอิน/สมัคร/หน้ายืนยันแล้ว"""
    m = re.match(r"https://(?:www\.)?roblox\.com(/[^?#]*)?", url or "", re.I)
    if not m:
        return False
    path = (m.group(1) or "/").lower().strip("/")
    path = re.sub(r"^[a-z]{2}(-[a-z]{2})?(/|$)", "", path)  # ตัด /th/ /en-us/ ออก
    if path == "":
        return False  # หน้าแรกก่อนล็อกอิน
    return not re.match(r"(login|newlogin|signup|account/signupredir|challenge)", path)


def _read_cookie(port):
    """ต่อเข้า Chrome ชั่วคราวเพื่ออ่าน cookie (หลังล็อกอินเสร็จแล้วเท่านั้น)"""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
        try:
            for ctx in b.contexts:
                for c in ctx.cookies("https://www.roblox.com"):
                    if c["name"] == COOKIE and c["value"]:
                        return c["value"]
        finally:
            b.close()
    return None


def _login_worker(on_log, expect=None, on_done=None):
    """เปิด Chrome แบบปกติ (ไม่ถูกควบคุมอัตโนมัติ) ให้ผู้ใช้ล็อกอินเอง
    ระหว่างล็อกอินโปรแกรมแค่ดู URL ของแท็บผ่าน /json/list โดยไม่เกาะหน้าเว็บ
    พอหน้าเว็บพ้นหน้าล็อกอินแล้ว จึงต่อเข้าไปอ่าน cookie ครั้งเดียว แล้วปิดหน้าต่าง"""
    import shutil
    import subprocess
    import tempfile
    exe = _find_browser()
    if not exe:
        login_state.update(running=False, message="ไม่พบ Chrome หรือ Edge")
        return
    profile = tempfile.mkdtemp(prefix="roblox-login-")  # โปรไฟล์ใหม่เปล่าทุกครั้ง
    port = _free_port()
    proc = subprocess.Popen([exe, f"--remote-debugging-port={port}", f"--user-data-dir={profile}",
                             "--no-first-run", "--no-default-browser-check", "--new-window",
                             "https://www.roblox.com/login"])
    cookie, closed = None, False
    try:
        login_state["message"] = (f"รอล็อกอินด้วยบัญชี @{expect['username']} ในหน้าต่างที่เปิดขึ้น…" if expect
                                  else "รอล็อกอินในหน้าต่างที่เปิดขึ้น…")
        deadline = time.time() + 600
        seen_tab = False
        last_tried = None
        user = None
        moderated = False
        while time.time() < deadline:
            time.sleep(1.5)
            if login_state.get("cancel") or proc.poll() is not None:
                closed = True
                break
            try:
                tabs = _tabs(port)
            except Exception:
                if seen_tab:  # เคยเห็นแท็บแล้วแต่ต่อไม่ได้ = ปิดหน้าต่างไปแล้ว
                    closed = True
                    break
                continue
            if not tabs:
                if seen_tab:
                    closed = True
                    break
                continue
            seen_tab = True
            urls = tuple(sorted(t.get("url", "") for t in tabs))
            # บัญชีที่โดนลงโทษ: เปิดหน้าต่างค้างไว้ให้อ่าน/กดยอมรับ แล้วเช็คซ้ำเรื่อยๆ จนผ่าน
            if moderated or (urls != last_tried and any(_logged_in_url(u) for u in urls)):
                last_tried = urls
                if not moderated:
                    login_state["message"] = "ล็อกอินแล้ว กำลังบันทึก…"
                cookie = _read_cookie(port)
                if not cookie:
                    continue
                st, user = session_status(cookie)
                if st == "ok":
                    break
                if st == "moderated":
                    if not moderated:
                        on_log(f"{expect['username'] if expect else 'บัญชีนี้'}: โดน Roblox ลงโทษ — รอให้กดยอมรับในหน้าต่าง")
                    moderated = True
                    login_state["message"] = ("บัญชีนี้โดน Roblox ลงโทษ — อ่านรายละเอียดในหน้าต่างที่เปิดอยู่ "
                                              "ถ้าเป็นคำเตือนให้ติ๊กยอมรับแล้วกด Reactivate (โปรแกรมจะบันทึกให้เอง) "
                                              "ถ้าโดนแบนหลายวัน ปิดหน้าต่างได้เลย")
                    time.sleep(1.5)
                    continue
                login_state["message"] = "ล็อกอินแล้วแต่ตรวจสอบบัญชีไม่ผ่าน — ลองล็อกอินอีกครั้งในหน้าต่างเดิม"
    except Exception as ex:
        login_state["message"] = f"ผิดพลาด: {ex}"
        return
    finally:
        try:
            proc.terminate()
            proc.wait(5)
        except Exception:
            pass
        time.sleep(0.5)
        shutil.rmtree(profile, ignore_errors=True)
        if not user:
            login_state["running"] = False
    try:
        if not user:
            if moderated:
                if expect:
                    update_account(expect["userId"], valid=False, moderated=True)
                login_state["message"] = "บัญชีโดน Roblox ลงโทษอยู่ — ยังใช้เปิดเกมไม่ได้ ไม่ได้บันทึก"
            else:
                login_state["message"] = "ยกเลิกการล็อกอินแล้ว" if closed else "หมดเวลา 10 นาที — ไม่ได้บันทึกบัญชี"
            return
        if expect and user["id"] != expect["userId"]:
            login_state["message"] = (f"ล็อกอินเป็น @{user['name']} ไม่ใช่ @{expect['username']} — ไม่ได้บันทึก "
                                      f"ลองใหม่แล้วล็อกอินด้วยบัญชี @{expect['username']}")
            return
        _upsert(cookie, user)
        login_state["message"] = f"{'ล็อกอินใหม่' if expect else 'บันทึกบัญชี'} {user['name']} แล้ว"
        on_log(f"{'ล็อกอินใหม่' if expect else 'เพิ่มบัญชี'} {user['name']}")
        if on_done:
            login_state["running"] = False
            on_done(user["id"])
    except Exception as ex:
        login_state["message"] = f"ผิดพลาด: {ex}"
    finally:
        login_state["running"] = False


def cancel_login():
    login_state["cancel"] = True


def start_login(on_log=print, user_id=None, on_done=None):
    """เปิดหน้าต่างล็อกอิน — ถ้าให้ user_id มา เป็นการล็อกอินใหม่ให้บัญชีเดิม (ต้องล็อกอินเป็นบัญชีนั้นเท่านั้น)"""
    if login_state["running"]:
        raise RuntimeError("มีหน้าต่างล็อกอินเปิดอยู่แล้ว")
    expect = None
    if user_id is not None:
        with _lock:
            a = _get(user_id)
        expect = {"userId": a["userId"], "username": a["username"]}
    login_state.update(running=True, cancel=False, message=(
        f"ล็อกอินด้วยบัญชี @{expect['username']} ในหน้าต่างที่เปิดขึ้น…" if expect else "กำลังเปิดหน้าต่างล็อกอิน…"))
    threading.Thread(target=_login_worker, args=(on_log, expect, on_done), daemon=True).start()

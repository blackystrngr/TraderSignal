"""Records who logs in and when they check the site. Admin-only view via app.py."""
import hashlib, json, os, re, threading, time

FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "activity.json")
lock = threading.RLock()
data = {"sessions": [], "fails": []}  # newest first
by_sid = {}  # live session id -> record
dirty = False
ONLINE_MS = 180_000  # background tabs poll slowly, so allow 3 minutes


def ms():
    return int(time.time() * 1000)


def rid(sid):
    return hashlib.sha256(sid.encode()).hexdigest()[:12] if sid else ""


def parse_ua(ua):
    ua = ua or ""
    browser = "Unknown"
    for mark, name in (("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"), ("FxiOS/", "Firefox"),
                       ("Chrome/", "Chrome"), ("CriOS/", "Chrome"), ("Version/", "Safari")):
        m = re.search(re.escape(mark) + r"(\d+)", ua)
        if m:
            browser = f"{name} {m.group(1)}"
            break
    system = next((n for k, n in (("Windows", "Windows"), ("Android", "Android"), ("iPhone", "iOS"), ("iPad", "iPadOS"),
                                  ("Mac OS X", "macOS"), ("CrOS", "ChromeOS"), ("Linux", "Linux")) if k in ua), "Unknown")
    if "iPad" in ua or ("Android" in ua and "Mobile" not in ua):
        device = "Tablet"
    else:
        device = "Phone" if "Mobile" in ua or "iPhone" in ua else "Desktop"
    return browser, system, device


def flush():
    global dirty
    with lock:
        fd = os.open(FILE + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        os.replace(FILE + ".tmp", FILE)
        dirty = False


def start():
    global dirty
    if os.path.exists(FILE):
        with open(FILE) as f:
            data.update(json.load(f))
    for r in data["sessions"]:  # sessions live in memory, so a restart ends them all
        if not r["ended"]:
            r["ended"], r["endedAt"] = "server restarted", ms()
            dirty = True

    def loop():
        while True:
            time.sleep(30)
            if dirty:
                flush()
    threading.Thread(target=loop, daemon=True).start()


def login(sid, role, ip, ua, fp, expires):
    global dirty
    browser, system, device = parse_ua(ua)
    rec = {"id": rid(sid), "role": role, "ip": ip, "ipChanges": 0, "browser": browser, "os": system,
           "device": device, "fp": fp, "loginAt": ms(), "lastSeen": ms(), "checks": 0,
           "expiresAt": int(expires * 1000), "ended": None}
    with lock:
        data["sessions"].insert(0, rec)
        del data["sessions"][500:]
        by_sid[sid] = rec
        dirty = True
        flush()


def fail(ip, ua):
    global dirty
    browser, system, device = parse_ua(ua)
    with lock:
        data["fails"].insert(0, {"at": ms(), "ip": ip, "browser": browser, "os": system, "device": device})
        del data["fails"][200:]
        dirty = True
        flush()


def touch(sid, ip):
    global dirty
    with lock:
        r = by_sid.get(sid)
        if r:
            r["lastSeen"], r["checks"] = ms(), r["checks"] + 1
            if ip != r["ip"]:
                r["ip"], r["ipChanges"] = ip, r["ipChanges"] + 1
            dirty = True


def end(sid, why):
    global dirty
    with lock:
        r = by_sid.pop(sid, None)
        if r and not r["ended"]:
            r["ended"], r["endedAt"] = why, ms()
            dirty = True
            flush()


def state(r, now):
    if r["ended"]:
        return "ended"
    if r["expiresAt"] < now:
        return "expired"
    return "online" if r["lastSeen"] > now - ONLINE_MS else "idle"


def snapshot(own_sid=""):
    now, me = ms(), rid(own_sid)
    key = lambda r: r["fp"] or r["ip"] + r["browser"] + r["os"]
    with lock:
        rows = [{**r, "state": state(r, now), "you": r["id"] == me} for r in data["sessions"]]
        friends = [r for r in rows if r["role"] == "user"]
        live = [r for r in friends if r["state"] == "online"]
        return {"online_users": len(live),
                "online_admin": sum(1 for r in rows if r["role"] == "admin" and r["state"] == "online"),
                "devices_online": len({key(r) for r in live}),
                "logins_24h": sum(1 for r in friends if r["loginAt"] > now - 86_400_000),
                "devices_7d": len({key(r) for r in friends if r["loginAt"] > now - 604_800_000}),
                "sessions": rows[:100], "fails": data["fails"][:50]}

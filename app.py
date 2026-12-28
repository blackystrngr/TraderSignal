#!/usr/bin/env python3
import hashlib, hmac, json, os, re, secrets, ssl, threading, time, uuid
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
from urllib.request import urlopen

import activity
import bot
import trader
import futures
import prices
import telegram

BASE = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("PORT", 4455))
PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
USER_PASSWORD = os.environ.get("USER_PASSWORD", "")
CRED = os.environ.get("CREDENTIALS_DIRECTORY", "/root/cert/kisal.blackstrngr.qzz.io")
CERT = os.path.join(CRED, "fullchain.pem")
KEY = os.path.join(CRED, "privkey.pem")
DB = os.path.join(BASE, "data.json")
BINANCE = "https://fapi.binance.com/fapi/v1/"

if len(PASSWORD) < 8:
    raise SystemExit("Set ADMIN_PASSWORD (8+ characters).")

if len(USER_PASSWORD) < 8 or USER_PASSWORD == PASSWORD:
    raise SystemExit("Set USER_PASSWORD (8+ characters, different from admin).")

db = {"trades": [], "favorites": ["BTCUSDT", "ETHUSDT"]}
if os.path.exists(DB):
    with open(DB) as f:
        db = json.load(f)
lock = threading.Lock()

SETTINGS = os.path.join(BASE, "settings.json")
settings = json.load(open(SETTINGS)) if os.path.exists(SETTINGS) else {}
if "telegram" in settings:  # saved settings win over /etc/signals.env
    telegram.configure(settings["telegram"]["token"], settings["telegram"]["chat"])


def save_settings():
    fd = os.open(SETTINGS + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(settings, f)
    os.replace(SETTINGS + ".tmp", SETTINGS)


def hash_pw(pw):
    salt = secrets.token_bytes(16)
    return salt.hex() + ":" + hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1).hex()


def verify_pw(pw, kind):
    pw = str(pw)
    stored = settings.get(kind + "_pw")
    if stored:
        salt, digest = stored.split(":")
        return hmac.compare_digest(hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex(), digest)
    env = PASSWORD if kind == "admin" else USER_PASSWORD
    return hmac.compare_digest(hashlib.sha256(pw.encode()).digest(), hashlib.sha256(env.encode()).digest())


def revoke(role, keep=None):
    for sid in [k for k, v in sessions.items() if v[0] == role and k != keep]:
        del sessions[sid]
        activity.end(sid, "ended by admin")


def tg_guard(fn):
    try:
        return fn()
    except RuntimeError as e:
        raise ValueError(f"Telegram says: {e}")
    except ValueError:
        raise
    except Exception:
        raise ValueError("Could not reach Telegram")
sessions, fails = {}, {}
cache = {"at": 0, "symbols": []}


def save():
    with open(DB + ".tmp", "w") as f:
        json.dump(db, f, indent=2)
    os.replace(DB + ".tmp", DB)


def binance(path):
    with urlopen(BINANCE + path, timeout=8) as r:
        return json.load(r)


def get_symbols():
    if time.time() - cache["at"] > 3600:
        try:
            info = binance("exchangeInfo")
            cache["symbols"] = [s["symbol"] for s in info["symbols"] if s["status"] == "TRADING"]
        except Exception as e:
            print("Binance symbol list failed:", e)
        cache["at"] = time.time()
    return cache["symbols"]


def number(v):
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if 0 < n < float("inf") else None


def check_symbol(value):
    symbol = str(value or "").upper().strip()
    known = get_symbols()
    if not re.fullmatch(r"[A-Z0-9_]{5,30}", symbol) or (known and symbol not in known):
        raise ValueError("Unknown futures symbol")
    return symbol


def clean_trade(b, old):
    symbol = check_symbol(b.get("symbol"))
    side = "SHORT" if b.get("side") == "SHORT" else "LONG"
    kind = "LIMIT" if b.get("type") == "LIMIT" else "MARKET"
    tps = [t.strip() for t in str(b.get("tps", "")).split(",") if t.strip()]
    sl = str(b.get("sl", "")).strip()
    if not all(map(number, tps)) or (sl and not number(sl)):
        raise ValueError("Enter valid TP and SL prices")
    entry = str(b.get("entry", "")).strip()
    # a price left over from another coin doesn't count
    if old and old["symbol"] != symbol and entry == old["entry"]:
        entry = ""
    if entry:
        if not number(entry):
            raise ValueError("Enter a valid entry price")
    elif kind == "LIMIT":
        raise ValueError("Enter a valid limit price")
    else:  # market with no price typed: use the live price
        try:
            entry = binance("ticker/price?symbol=" + symbol)["price"]
        except Exception:
            entry = None
    ref = number(entry)
    if ref:
        d = 1 if side == "LONG" else -1
        if any((number(t) - ref) * d <= 0 for t in tps):
            raise ValueError(f"TP is on the wrong side of entry for a {side}")
        # on edit, allow SL at break-even or in profit
        if sl and not old and (ref - number(sl)) * d <= 0:
            raise ValueError(f"SL is on the wrong side of entry for a {side}")
    status = b.get("status") if b.get("status") in ("OPEN", "CLOSED", "CANCELLED") else "OPEN"
    try:
        leverage = int(b.get("leverage") or 1)
    except (TypeError, ValueError):
        leverage = 0
    if not 1 <= leverage <= 150:
        raise ValueError("Leverage must be a whole number from 1 to 150")
    same = old and all(old.get(k) == v for k, v in
                       (("symbol", symbol), ("side", side), ("type", kind), ("entry", entry)))
    filled = kind == "MARKET" or bool(same and old.get("filled"))
    exit_price = None
    if status == "CLOSED":
        exit_price = str(b.get("exit") or "").strip()
        if exit_price and not number(exit_price):
            raise ValueError("Enter a valid exit price")
        if not exit_price and same and old["status"] == "CLOSED":
            exit_price = old.get("exit")
        if not exit_price and filled:
            exit_price = prices.current(symbol)
            if not exit_price:
                raise ValueError("No live price right now. Enter the exit price.")
    if old and b.get("was") != old["status"]:
        raise ValueError("This trade changed while you were editing. Open it again.")
    closed_at = None
    if status == "CLOSED":
        closed_at = (old.get("closedAt") if old and old["status"] == "CLOSED" else None) or int(time.time() * 1000)
    test = bool(old.get("test")) if old else bool(b.get("test"))  # fixed once created
    return {"test": test, "send": bool(b.get("send")), "closedAt": closed_at, "sl0": (old.get("sl0") or old["sl"]) if same else sl,
            "hit": [x for x in old.get("hit", []) if x in tps] if same else [],
            "leverage": leverage, "filled": filled, "exit": exit_price or None, "symbol": symbol, "side": side, "type": kind, "entry": entry, "tps": tps,
            "sl": sl, "status": status, "note": str(b.get("note", ""))[:300]}


def clean_checklist(b):
    """Keep only known answers. An empty string means not answered yet."""
    yn = lambda k: b.get(k) if b.get(k) in ("yes", "no") else ""
    c = {"order": b.get("order") if b.get("order") in ("bullish", "bearish") else ""}
    c.update({k: yn(k) for k in ("scale", "active", "occurred", "before", "choch", "gap", "happened", "exceptions")})
    c["taken"] = yn("taken") if c["active"] == "yes" else ""  # follow-up questions
    c["model"] = str(b.get("model") or "").strip()[:60] if c["occurred"] == "yes" else ""
    if c["model"] == "OB":  # the OB model needs no CHoCH
        c["choch"] = c["happened"] = ""
    return c


REQUIRED = ("scale", "occurred", "choch", "happened")  # must be "yes"; OB skips the CHoCH two


def visible(admin):
    """Test trades are for the admin only. Bot users' chat IDs never leave the server."""
    hidden = {"dm"} if admin else {"dm", "checklist", "real"}  # the checklist is the admin's private notes
    return [{**{k: v for k, v in t.items() if k not in hidden}, "pushed": bool(t.get("dm"))}
            for t in list(db["trades"]) if admin or not t.get("test")]


def real_order(b):
    """Validate the new trade like any other, then place it on Binance. Returns the fields to save."""
    sent = b.get("checklist")
    checks = clean_checklist(sent if isinstance(sent, dict) else {})
    need = REQUIRED[:2] if checks["model"] == "OB" else REQUIRED
    if any(checks[k] != "yes" for k in need):
        raise ValueError("Checklist not passed: a required question is not Yes")
    t = clean_trade({**b, "entry": "", "status": "OPEN"}, None)
    if t["test"] or t["type"] != "MARKET" or len(t["tps"]) > 1:
        raise ValueError("Execute needs Market entry, at most one take profit and no test tick. Untick Execute to post only")
    futures.act({"action": "order", "symbol": t["symbol"], "side": t["side"], "margin": b.get("margin"),
                 "tp": t["tps"][0] if t["tps"] else "", "sl": t["sl"]})
    linked = {"link": {"live": trader.LIVE}}  # keep its TP/SL in step with the position
    try:  # record the real fill price
        return {"entry": futures.find(t["symbol"], t["side"] if futures.hedge() else "BOTH")["entryPrice"], **linked}
    except ValueError:
        return linked


class Handler(BaseHTTPRequestHandler):
    timeout = 20

    def send(self, code, data, ctype="application/json", cookie=None, extra=None):
        out = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(out)))
        self.send_header("X-Frame-Options", "DENY")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(out)

    def sid(self):
        c = SimpleCookie(self.headers.get("Cookie", ""))
        return c["sid"].value if "sid" in c else ""

    def role(self):
        role, until = sessions.get(self.sid(), (None, 0))
        return role if until > time.time() else None

    def admin(self):
        return self.role() == "admin"

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not 0 <= n <= 10000:
            raise ValueError("Bad request size")
        return json.loads(self.rfile.read(n) or b"{}")

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/":
            with open(os.path.join(BASE, "public", "index.html"), "rb") as f:
                self.send(200, f.read(), "text/html; charset=utf-8")
        elif path == "/api/account" and self.admin():
            try:
                self.send(200, trader.account())
            except ValueError as e:
                self.send(400, {"error": str(e)})
        elif path == "/api/fx" and self.admin():
            try:
                symbol = self.path.partition("symbol=")[2].upper()
                self.send(200, futures.ticket(symbol) if symbol else futures.state())
            except (ValueError, IndexError, KeyError) as e:
                self.send(400, {"error": str(e) or "Unknown coin"})
        elif not self.role():
            self.send(401, {"error": "Login required"})
        elif path == "/api/state":
            activity.touch(self.sid(), self.client_address[0])
            self.send(200, {"admin": self.admin(), "trades": [{**t, "price": prices.current(t["symbol"]), "pnl": prices.pnl(t), "rr": prices.rr(t), "stats": prices.stats(t)}
                                       for t in visible(self.admin())],
                            "favorites": db["favorites"] if self.admin() else []})
        elif path == "/api/symbols":
            self.send(200, get_symbols())
        elif path in ("/api/settings", "/api/backup", "/api/activity") and not self.admin():
            self.send(401, {"error": "Admin login required"})
        elif path == "/api/activity":
            self.send(200, activity.snapshot(self.sid()))
        elif path == "/api/settings":
            self.send(200, {"telegram": {"chat": telegram.CHAT, "token_hint": telegram.TOKEN[-4:]}, "trades": len(db["trades"])})
        elif path == "/api/backup":
            with lock:
                data = json.dumps(db, indent=2).encode()
            self.send(200, data, extra={"Content-Disposition": 'attachment; filename="signal-desk-backup.json"'})
        else:
            self.send(404, {"error": "Not found"})

    def settings(self, path):
        b = self.body()
        if path == "/api/settings/telegram":
            if b.get("off"):
                settings["telegram"] = {"token": "", "chat": ""}
                telegram.configure("", "")
                save_settings()
                return self.send(200, {})
            chat = str(b.get("chat", "")).strip()
            token = str(b.get("token", "")).strip() or telegram.TOKEN
            if not re.fullmatch(r"@[A-Za-z0-9_]{4,}|-?\d{5,20}", chat):
                raise ValueError("Channel ID looks like @yourchannel or -1001234567890")
            if not re.fullmatch(r"\d{5,}:[A-Za-z0-9_-]{20,}", token):
                raise ValueError("That doesn't look like a bot token")
            title = tg_guard(lambda: telegram.check(token, chat))
            settings["telegram"] = {"token": token, "chat": chat}
            telegram.configure(token, chat)
            save_settings()
            return self.send(200, {"title": title})
        if path == "/api/settings/telegram-test":
            if not (telegram.TOKEN and telegram.CHAT):
                raise ValueError("Set up Telegram first")
            tg_guard(lambda: telegram.call("sendMessage", {"chat_id": telegram.CHAT, "text": "✅ Signal desk is connected."}))
            return self.send(200, {})
        if path == "/api/settings/password":
            who = "admin" if b.get("who") == "admin" else "user"
            new = str(b.get("new", ""))
            if not verify_pw(b.get("current"), "admin"):
                raise ValueError("Your admin password is wrong")
            if len(new) < 8:
                raise ValueError("Use at least 8 characters")
            if verify_pw(new, "user" if who == "admin" else "admin"):
                raise ValueError("Admin and friends need different passwords")
            settings[who + "_pw"] = hash_pw(new)
            save_settings()
            revoke(who, keep=self.sid())
            return self.send(200, {})
        if path == "/api/settings/logout-users":
            revoke("user")
            return self.send(200, {})
        if path == "/api/settings/reset":
            if not verify_pw(b.get("password"), "admin"):
                raise ValueError("Your admin password is wrong")
            if b.get("confirm") != "RESET":
                raise ValueError("Type RESET to confirm")
            with lock:
                name = time.strftime("backup-%Y%m%d-%H%M%S.json")
                with open(os.path.join(BASE, name), "w") as f:
                    json.dump(db, f, indent=2)
                if any(t.get("real", {}).get("open") for t in db["trades"]):
                    raise ValueError("Close all Binance positions first")
                old_trades = list(db["trades"])
                count = len(old_trades)
                db["trades"].clear()
                save()
            if b.get("telegram"):
                for t in old_trades:
                    telegram.remove(t)
            return self.send(200, {"deleted": count, "backup": name})
        self.send(404, {"error": "Not found"})

    def do_POST(self):
        try:
            path = urlparse(self.path).path
            if path == "/api/login":
                return self.login()
            if path == "/api/logout":
                sessions.pop(self.sid(), None)
                activity.end(self.sid(), "logged out")
                return self.send(200, {})
            if not self.admin():
                return self.send(401, {"error": "Admin login required"})
            if path == "/api/favorites":
                symbol = check_symbol(self.body().get("symbol"))
                with lock:
                    fav = db["favorites"]
                    fav.remove(symbol) if symbol in fav else fav.append(symbol)
                    save()
            elif path == "/api/trades":
                b = self.body()
                extra = real_order(b) if b.get("execute") and not b.get("id") else {}
                with lock:
                    old = next((t for t in db["trades"] if t["id"] == b.get("id")), None)
                    if b.get("id") and not old:
                        raise ValueError("Trade not found")
                    checks = None
                    if not old:  # a new trade has to pass the checklist first
                        sent = b.get("checklist")
                        checks = clean_checklist(sent if isinstance(sent, dict) else {})
                        need = REQUIRED[:2] if checks["model"] == "OB" else REQUIRED
                        if any(checks[k] != "yes" for k in need):
                            raise ValueError("Checklist not passed: a required question is not Yes")
                    trade = clean_trade(b, old)
                    if checks:
                        trade["checklist"] = checks
                    trade.update(extra)
                    if old and old.get("real", {}).get("open"):
                        if any(trade[k] != old[k] for k in ("symbol", "side", "sl", "tps", "status")):
                            raise ValueError("This trade is open on Binance. Use Close on Binance first; only the note can change")
                        trade.update(entry=old["entry"], leverage=old["leverage"])
                    now = int(time.time() * 1000)
                    if old:
                        old.update(trade, updatedAt=now)
                    else:
                        old = {"id": str(uuid.uuid4()), "createdAt": now, **trade}
                        db["trades"].insert(0, old)
                    save()
                    telegram.publish(old["id"])
            elif path == "/api/fx":
                b = self.body()
                if b.get("action") == "order":  # same checklist rule as a signal trade
                    checks = clean_checklist(b.get("checklist") or {})
                    need = REQUIRED[:2] if checks["model"] == "OB" else REQUIRED
                    if any(checks[k] != "yes" for k in need):
                        raise ValueError("Pass the checklist first")
                try:
                    futures.act(b)
                except (KeyError, TypeError):
                    raise ValueError("Missing or invalid value")
            elif path == "/api/real/close":
                key = self.body().get("id")
                t = next((t for t in db["trades"] if t["id"] == key and t.get("real", {}).get("open")), None)
                if not t or t["real"]["live"] != trader.LIVE:
                    raise ValueError("No open Binance position for this trade on this account")
                with trader.busy:
                    trader.close(t["symbol"])
                    with lock:
                        t["real"] = {**t["real"], "open": False}
                        save()
            elif path == "/api/checklist":
                b = self.body()
                checks = clean_checklist(b)
                with lock:  # saving a checklist never posts or changes anything in Telegram
                    t = next((t for t in db["trades"] if t["id"] == b.get("id")), None)
                    if not t:
                        raise ValueError("Trade not found")
                    t["checklist"] = checks
                    save()
            elif path == "/api/activity/end":
                target = str(self.body().get("id", ""))
                for sid in [k for k in sessions if activity.rid(k) == target and k != self.sid()]:
                    del sessions[sid]
                    activity.end(sid, "ended by admin")
            elif path.startswith("/api/settings/"):
                return self.settings(path)
            else:
                return self.send(404, {"error": "Not found"})
            self.send(200, {})
        except ValueError as e:
            self.send(400, {"error": str(e)})

    def do_DELETE(self):
        url = urlparse(self.path)
        if url.path != "/api/trades" or not self.admin():
            return self.send(401, {"error": "Admin login required"})
        tid = parse_qs(url.query).get("id", [""])[0]
        with lock:
            if any(t["id"] in self.path and t.get("real", {}).get("open") for t in db["trades"]):
                return self.send(400, {"error": "Close it on Binance first"})
            for t in db["trades"]:
                if t["id"] == tid:
                    telegram.remove(t)
            db["trades"][:] = [t for t in db["trades"] if t["id"] != tid]
            save()
        self.send(200, {})

    def login(self):
        ip = self.client_address[0]
        count, until = fails.get(ip, (0, 0))
        if until < time.time():
            count, until = 0, time.time() + 900
        if count >= 10:
            return self.send(429, {"error": "Too many attempts. Try again in 15 minutes."})
        digest = lambda s: hashlib.sha256(str(s).encode()).digest()
        digest = lambda v: hashlib.sha256(str(v).encode()).digest()
        form = self.body()
        given = form.get("password")
        if verify_pw(given, "admin"):
            role, days = "admin", 7
        elif verify_pw(given, "user"):
            role, days = "user", 3
        else:
            fails[ip] = (count + 1, until)
            activity.fail(ip, self.headers.get("User-Agent", ""))
            return self.send(401, {"error": "Wrong password"})
        sid = secrets.token_hex(32)
        sessions[sid] = (role, time.time() + days * 86400)  # fixed expiry, not extended by use
        fp = str(form.get("fp", ""))
        activity.login(sid, role, ip, self.headers.get("User-Agent", ""),
                       fp if re.fullmatch(r"[a-f0-9]{16}", fp) else "", sessions[sid][1])
        self.send(200, {}, cookie=f"sid={sid}; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age={days * 86400}")


context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain(CERT, KEY)


class Server(ThreadingHTTPServer):
    def get_request(self):
        sock, addr = self.socket.accept()
        sock.settimeout(20)
        # handshake runs in the request thread, so a slow client can't block others
        return context.wrap_socket(sock, server_side=True, do_handshake_on_connect=False), addr


activity.start()
telegram.start(db, lock, save)
prices.start(db, lock, save)
bot.start(db, lock)
trader.start(db, lock, save)
futures.start(db, lock, save)
print(f"Running on port {PORT}")
Server(("0.0.0.0", PORT), Handler).serve_forever()

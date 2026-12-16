#!/usr/bin/env python3
import hashlib, hmac, json, os, re, secrets, ssl, threading, time, uuid
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
from urllib.request import urlopen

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
    if not tps or not all(map(number, tps)) or not number(sl):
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
        if not old and (ref - number(sl)) * d <= 0:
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
    return {"closedAt": closed_at, "sl0": (old.get("sl0") or old["sl"]) if same else sl,
            "hit": [x for x in old.get("hit", []) if x in tps] if same else [],
            "leverage": leverage, "filled": filled, "exit": exit_price or None, "symbol": symbol, "side": side, "type": kind, "entry": entry, "tps": tps,
            "sl": sl, "status": status, "note": str(b.get("note", ""))[:300]}


class Handler(BaseHTTPRequestHandler):
    timeout = 20

    def send(self, code, data, ctype="application/json", cookie=None):
        out = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(out)))
        self.send_header("X-Frame-Options", "DENY")
        if cookie:
            self.send_header("Set-Cookie", cookie)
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
        elif not self.role():
            self.send(401, {"error": "Login required"})
        elif path == "/api/state":
            self.send(200, {"admin": self.admin(), "trades": [{**t, "price": prices.current(t["symbol"]), "pnl": prices.pnl(t), "rr": prices.rr(t), "stats": prices.stats(t)}
                                       for t in list(db["trades"])],
                            "favorites": db["favorites"] if self.admin() else []})
        elif path == "/api/symbols":
            self.send(200, get_symbols())
        else:
            self.send(404, {"error": "Not found"})

    def do_POST(self):
        try:
            path = urlparse(self.path).path
            if path == "/api/login":
                return self.login()
            if path == "/api/logout":
                sessions.pop(self.sid(), None)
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
                with lock:
                    old = next((t for t in db["trades"] if t["id"] == b.get("id")), None)
                    if b.get("id") and not old:
                        raise ValueError("Trade not found")
                    trade = clean_trade(b, old)
                    now = int(time.time() * 1000)
                    if old:
                        old.update(trade, updatedAt=now)
                    else:
                        old = {"id": str(uuid.uuid4()), "createdAt": now, **trade}
                        db["trades"].insert(0, old)
                    save()
                    telegram.publish(old["id"])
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
            for t in db["trades"]:
                if t["id"] == tid:
                    telegram.remove(t.get("tg"))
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
        given = digest(self.body().get("password"))
        if hmac.compare_digest(given, digest(PASSWORD)):
            role, days = "admin", 7
        elif hmac.compare_digest(given, digest(USER_PASSWORD)):
            role, days = "user", 3
        else:
            fails[ip] = (count + 1, until)
            return self.send(401, {"error": "Wrong password"})
        sid = secrets.token_hex(32)
        sessions[sid] = (role, time.time() + days * 86400)  # fixed expiry, not extended by use
        self.send(200, {}, cookie=f"sid={sid}; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age={days * 86400}")


context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain(CERT, KEY)


class Server(ThreadingHTTPServer):
    def get_request(self):
        sock, addr = self.socket.accept()
        sock.settimeout(20)
        # handshake runs in the request thread, so a slow client can't block others
        return context.wrap_socket(sock, server_side=True, do_handshake_on_connect=False), addr


telegram.start(db, lock, save)
prices.start(db, lock, save)
print(f"Running on port {PORT}")
Server(("0.0.0.0", PORT), Handler).serve_forever()

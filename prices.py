"""Live Binance Futures prices, limit fills and profit/loss."""
import json, threading, time
from urllib.request import urlopen

import telegram

URL = "https://fapi.binance.com/fapi/v1/ticker/price"
latest, updated = {}, 0


def current(symbol):
    return latest.get(symbol) if time.time() - updated < 60 else None


def pnl(t):
    """Leveraged %, without fees or funding. None when it can't be known."""
    if t["status"] == "CANCELLED" or not t.get("entry"):
        return None
    if t["status"] == "CLOSED":
        price = t.get("exit")
    else:
        filled = t["type"] == "MARKET" or t.get("filled")
        price = current(t["symbol"]) if filled else None
    if not price:
        return None
    entry = float(t["entry"])
    move = (float(price) - entry) / entry * 100
    if t["side"] == "SHORT":
        move = -move
    return round(max(move * t.get("leverage", 1), -100), 2)


def rr(t):
    """Reward per 1 unit of risk for each TP. None if no entry or SL is not on the losing side."""
    if not t.get("entry"):
        return None
    entry = float(t["entry"])
    risk = (entry - float(t["sl"])) * (1 if t["side"] == "LONG" else -1)
    if risk <= 0:
        return None
    return [round(abs(float(tp) - entry) / risk, 2) for tp in t["tps"]]


def start(db, lock, save):
    def work():
        global latest, updated
        pushed = 0
        while True:
            try:
                with urlopen(URL, timeout=8) as r:
                    latest = {x["symbol"]: x["price"] for x in json.load(r)}
                updated = time.time()
                with lock:
                    open_trades = [t for t in db["trades"] if t["status"] == "OPEN"]
                    for t in open_trades:
                        p = current(t["symbol"])
                        if t["type"] != "LIMIT" or t.get("filled") or not p:
                            continue
                        gap = float(p) - float(t["entry"])
                        if (gap <= 0) if t["side"] == "LONG" else (gap >= 0):
                            t["filled"] = True
                            save()
                            if t.get("tg"):
                                telegram.publish(t["id"])
                    # refresh Telegram about once a minute, slower with many trades
                    posted = [t for t in open_trades if t.get("tg")]
                    if time.time() - pushed > max(60, 4 * len(posted)) and telegram.jobs.empty():
                        for t in posted:
                            telegram.publish(t["id"])
                        pushed = time.time()
            except Exception as err:
                print("Price update failed:", err)
            time.sleep(5)

    threading.Thread(target=work, daemon=True).start()

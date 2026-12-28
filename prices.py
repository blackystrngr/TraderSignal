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
    if not t["sl"]:
        return []
    risk = (entry - float(t["sl"])) * (1 if t["side"] == "LONG" else -1)
    if risk <= 0:
        return None
    return [round(abs(float(tp) - entry) / risk, 2) for tp in t["tps"]]


def stats(t):
    """Planned R:R to the final TP, and the result in R, both against the first SL."""
    if t["status"] != "CLOSED" or not t.get("entry") or not t.get("exit"):
        return None
    d = 1 if t["side"] == "LONG" else -1
    entry = float(t["entry"])
    if not t["tps"] or not (t.get("sl0") or t["sl"]):
        return None
    risk = (entry - float(t.get("sl0") or t["sl"])) * d
    if risk <= 0:
        return None
    return {"planned": max((float(x) - entry) * d for x in t["tps"]) / risk,
            "r": (float(t["exit"]) - entry) * d / risk}


def check_hits(t, price):
    """Marks TP/SL hits, closes on SL or the last TP. Returns alert texts."""
    d = 1 if t["side"] == "LONG" else -1
    alerts, exit_price = [], None
    if t["sl"] and (price - float(t["sl"])) * d <= 0:
        exit_price = t["sl"]
        alerts.append(f"🛑 {t['symbol']} stop loss hit at {t['sl']}")
    else:
        hit = t.setdefault("hit", [])
        for i, tp in sorted(enumerate(t["tps"]), key=lambda x: float(x[1]) * d):
            if tp not in hit and (price - float(tp)) * d >= 0:
                hit.append(tp)
                alerts.append(f"🎯 {t['symbol']} TP{i + 1} hit at {tp}")
        if t["tps"] and all(tp in hit for tp in t["tps"]):
            exit_price = max(t["tps"], key=lambda x: float(x) * d)
    if exit_price:
        t.update(status="CLOSED", exit=exit_price, closedAt=int(time.time() * 1000))
        value = pnl(t)
        if value is not None:
            alerts[-1] += f"\nTrade closed. Result: {value:+.2f}%"
    return alerts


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
                        if not p:
                            continue
                        changed = False
                        if t["type"] == "LIMIT" and not t.get("filled"):
                            gap = float(p) - float(t["entry"])
                            if not ((gap <= 0) if t["side"] == "LONG" else (gap >= 0)):
                                continue
                            t["filled"] = changed = True
                        alerts = check_hits(t, float(p))
                        if changed or alerts:
                            save()
                            telegram.publish(t["id"], new=False)
                            for text in alerts:
                                telegram.alert(t, text)
                    # refresh Telegram about once a minute, slower with many trades
                    posted = [t for t in open_trades if (t.get("tg") or t.get("dm")) and t["status"] == "OPEN"]
                    if time.time() - pushed > max(60, 4 * len(posted)) and telegram.jobs.empty():
                        for t in posted:
                            telegram.publish(t["id"], new=False)
                        pushed = time.time()
            except Exception as err:
                print("Price update failed:", err)
            time.sleep(5)

    threading.Thread(target=work, daemon=True).start()

"""Real Binance USD-M Futures orders. Demo account unless BINANCE_LIVE=1."""
import hashlib, hmac, json, os, threading, time, uuid
import urllib.error, urllib.parse, urllib.request
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP

LIVE = os.environ.get("BINANCE_LIVE", "").strip() == "1"
PREFIX = "BINANCE_API" if LIVE else "BINANCE_DEMO_API"  # each account has its own key pair
KEY = os.environ.get(PREFIX + "_KEY", "").strip()
SECRET = os.environ.get(PREFIX + "_SECRET", "").strip()
MAX_MARGIN = float(os.environ.get("BINANCE_MAX_MARGIN") or 100)  # USDT per trade
BASE = "https://fapi.binance.com" if LIVE else "https://demo-fapi.binance.com"
busy = threading.Lock()  # one order action at a time


def call(method, path, signed=True, **params):
    if signed:
        if not (KEY and SECRET):
            raise ValueError(f"{PREFIX}_KEY and {PREFIX}_SECRET are not set on the server")
        params.update(timestamp=int(time.time() * 1000), recvWindow=5000)
    query = urllib.parse.urlencode(params)
    if signed:
        query += "&signature=" + hmac.new(SECRET.encode(), query.encode(), hashlib.sha256).hexdigest()
    req = urllib.request.Request(f"{BASE}{path}?{query}", method=method,
                                 headers={"X-MBX-APIKEY": KEY} if signed else {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            msg = json.load(e)["msg"]
        except Exception:
            msg = f"HTTP {e.code}"
        raise ValueError("Binance: " + msg)
    except Exception:
        raise ValueError("Could not reach Binance")


def position(symbol):
    rows = call("GET", "/fapi/v3/positionRisk", symbol=symbol)
    return next((p for p in rows if Decimal(p["positionAmt"]) != 0), None)


def fit(value, step, mode):
    step = Decimal(step)
    return (Decimal(str(value)) / step).to_integral_value(mode) * step


def close(symbol):
    """Market-close whatever is open on this coin, then remove its TP and SL."""
    p = position(symbol)
    if p:
        amt = Decimal(p["positionAmt"])
        call("POST", "/fapi/v1/order", symbol=symbol, side="SELL" if amt > 0 else "BUY",
             type="MARKET", quantity=f"{abs(amt):f}", reduceOnly="true")
    call("DELETE", "/fapi/v1/algoOpenOrders", symbol=symbol)


def open_trade(symbol, side, margin, leverage, tp, sl):
    """Open at market with SL and TP. Raises ValueError; never leaves a position without a stop."""
    try:
        margin = float(margin)
    except (TypeError, ValueError):
        margin = 0
    if not 0 < margin <= MAX_MARGIN:
        raise ValueError(f"Enter a margin between 0 and {MAX_MARGIN:g} USDT")
    with busy:
        info = next((s for s in call("GET", "/fapi/v1/exchangeInfo", False)["symbols"]
                     if s["symbol"] == symbol), None)
        if not info:
            raise ValueError(f"{symbol} is not available on this Binance account type")
        rules = {f["filterType"]: f for f in info["filters"]}
        lot, tick = rules["MARKET_LOT_SIZE"], rules["PRICE_FILTER"]["tickSize"]
        price = float(call("GET", "/fapi/v1/premiumIndex", False, symbol=symbol)["markPrice"])
        sl_price, tp_price = fit(sl, tick, ROUND_HALF_UP), fit(tp, tick, ROUND_HALF_UP)
        d = 1 if side == "LONG" else -1
        if (price - float(sl_price)) * d <= 0 or (float(tp_price) - price) * d <= 0:
            raise ValueError(f"TP or SL is already passed. Binance price is {price:g}")
        if abs(price - float(sl_price)) / price >= 0.8 / leverage:
            raise ValueError("Stop loss is too far for this leverage: liquidation could come first")
        qty = fit(margin * leverage / price, lot["stepSize"], ROUND_DOWN)
        least = float(rules["MIN_NOTIONAL"]["notional"])
        if qty < Decimal(lot["minQty"]) or float(qty) * price < least:
            raise ValueError(f"Position too small: margin x leverage must be over {least:g} USDT")
        if qty > Decimal(lot["maxQty"]):
            raise ValueError("Position is larger than Binance allows")
        if call("GET", "/fapi/v1/positionSide/dual")["dualSidePosition"]:
            raise ValueError("Set Position Mode to One-way in Binance Futures first")
        if position(symbol) or call("GET", "/fapi/v1/openOrders", symbol=symbol) \
                or call("GET", "/fapi/v1/openAlgoOrders", symbol=symbol):
            raise ValueError(f"{symbol} already has a position or open orders on Binance")
        try:
            call("POST", "/fapi/v1/marginType", symbol=symbol, marginType="ISOLATED")
        except ValueError as e:
            if "No need to change" not in str(e):
                raise
        call("POST", "/fapi/v1/leverage", symbol=symbol, leverage=leverage)
        out, back = ("BUY", "SELL") if d == 1 else ("SELL", "BUY")
        error = None
        try:
            call("POST", "/fapi/v1/order", symbol=symbol, side=out, type="MARKET", quantity=f"{qty:f}")
        except ValueError as e:
            error = e  # it may still have filled (e.g. a timeout), so check below; never resend
        try:
            p = position(symbol)
        except ValueError:
            raise ValueError("Order state UNKNOWN. Check Binance now: a position may be open without a stop loss")
        if not p:
            raise error or ValueError("The order did not fill")
        ids = {"sl": "s" + uuid.uuid4().hex[:24], "tp": "t" + uuid.uuid4().hex[:24]}

        def protect(kind, trigger, name):
            call("POST", "/fapi/v1/algoOrder", algoType="CONDITIONAL", symbol=symbol, side=back, type=kind,
                 triggerPrice=f"{trigger:f}", closePosition="true", workingType="CONTRACT_PRICE",
                 clientAlgoId=ids[name])
        try:
            protect("STOP_MARKET", sl_price, "sl")
        except ValueError as e:
            try:
                close(symbol)
            except ValueError:
                raise ValueError(f"DANGER: stop loss failed AND closing failed. Close {symbol} in Binance NOW. ({e})")
            raise ValueError(f"Stop loss was rejected, so the position was closed again. ({e})")
        warning = ""
        try:
            protect("TAKE_PROFIT_MARKET", tp_price, "tp")
        except ValueError as e:
            warning = f"Position is open with its stop loss, but the take profit failed: {e}"
        return {"open": True, "live": LIVE, "margin": margin, "qty": f"{qty:f}",
                "entry": p["entryPrice"], "ids": ids, "warning": warning}


def account():
    a = call("GET", "/fapi/v3/account")
    rows = call("GET", "/fapi/v3/positionRisk")
    orders = call("GET", "/fapi/v1/openAlgoOrders")  # also finds TP/SL set inside Binance

    def trigger(symbol, start):
        return ", ".join(o["triggerPrice"] for o in orders
                         if o["symbol"] == symbol and str(o.get("orderType") or o.get("type")).startswith(start))
    return {"live": LIVE, "max_margin": MAX_MARGIN,
            **{k: a[k] for k in ("totalWalletBalance", "availableBalance", "totalMarginBalance",
                                 "totalUnrealizedProfit")},
            "positions": [{**{k: p[k] for k in ("symbol", "positionAmt", "entryPrice", "markPrice",
                                                "unRealizedProfit", "liquidationPrice")},
                           "side": "LONG" if Decimal(p["positionAmt"]) > 0 else "SHORT",
                           "tp": trigger(p["symbol"], "TAKE"), "sl": trigger(p["symbol"], "STOP")}
                          for p in rows if Decimal(p["positionAmt"]) != 0]}


def sync(db, lock, save):
    """When a real position is gone (TP, SL or closed by hand), remove its leftover order."""
    with busy:
        with lock:
            mine = [t for t in db["trades"] if t.get("real", {}).get("open") and t["real"]["live"] == LIVE]
        for t in mine:
            if position(t["symbol"]):
                continue
            for cid in t["real"]["ids"].values():
                try:
                    call("DELETE", "/fapi/v1/algoOrder", clientAlgoId=cid)
                except ValueError:
                    pass  # the one that triggered is already gone
            with lock:
                t["real"] = {**t["real"], "open": False}
                save()


def start(db, lock, save):
    def work():
        while True:
            time.sleep(10)
            try:
                if KEY and SECRET:
                    sync(db, lock, save)
            except Exception as e:
                print("Binance sync failed:", e)

    threading.Thread(target=work, daemon=True).start()

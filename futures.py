"""Manual Binance-style ticket and position controls. Uses trader.call for every request."""
import threading, time
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
import telegram
import trader
from trader import fit


def c(method, path, signed=True, **p):
    return trader.call(method, path, signed, **p)


def rules(symbol):
    info = next((s for s in c("GET", "/fapi/v1/exchangeInfo", False)["symbols"] if s["symbol"] == symbol), None)
    if not info:
        raise ValueError("Unknown coin on this Binance account")
    return {f["filterType"]: f for f in info["filters"]}


def price_of(symbol, value):
    p = fit(value or 0, rules(symbol)["PRICE_FILTER"]["tickSize"], ROUND_HALF_UP)
    if p <= 0:
        raise ValueError("Enter a price")
    return f"{p:f}"


def hedge():
    return c("GET", "/fapi/v1/positionSide/dual")["dualSidePosition"]


def ticket(symbol):
    cfg = c("GET", "/fapi/v1/symbolConfig", symbol=symbol)[0]
    brackets = c("GET", "/fapi/v1/leverageBracket", symbol=symbol)[0]["brackets"]
    br = brackets[0]
    a = c("GET", "/fapi/v3/account")
    return {"mark": c("GET", "/fapi/v1/premiumIndex", False, symbol=symbol)["markPrice"],
            "leverage": int(cfg["leverage"]), "marginType": cfg["marginType"], "hedge": hedge(),
            "mmr": br["maintMarginRatio"], "brackets": brackets, "max_leverage": br["initialLeverage"],
            "available": a["availableBalance"],
            # cross wallet, less other positions' maintenance margin, plus their PnL
            "cross": str(Decimal(a.get("totalCrossWalletBalance", a["availableBalance"]))
                         - Decimal(a.get("totalMaintMargin", "0")) + Decimal(a.get("totalCrossUnPnl", "0"))), "max_margin": trader.MAX_MARGIN}


def state():
    cfg = {s["symbol"]: s for s in c("GET", "/fapi/v1/symbolConfig")}
    a = c("GET", "/fapi/v3/account")
    orders = [{"symbol": o["symbol"], "id": o["orderId"], "algo": False, "side": o["side"],
               "type": o["type"], "price": o["price"]} for o in c("GET", "/fapi/v1/openOrders")]
    orders += [{"symbol": o["symbol"], "id": o["algoId"], "algo": True, "side": o["side"],
                "type": o.get("orderType"), "price": o.get("triggerPrice")}
               for o in c("GET", "/fapi/v1/openAlgoOrders")]
    positions = [{**p, **{k: cfg.get(p["symbol"], {}).get(k) for k in ("leverage", "marginType")}}
                 for p in c("GET", "/fapi/v3/positionRisk") if Decimal(p["positionAmt"]) != 0]
    return {"live": trader.LIVE, "account": a, "positions": positions, "orders": orders}


def find(symbol, side):
    for p in c("GET", "/fapi/v3/positionRisk", symbol=symbol):
        if p["positionSide"] == side and Decimal(p["positionAmt"]) != 0:
            return p
    raise ValueError("That position is no longer open")


def exit_order(p, kind, **extra):
    """An order that can only reduce the given position."""
    amt, side = Decimal(p["positionAmt"]), p["positionSide"]
    extra.update(symbol=p["symbol"], side="SELL" if amt > 0 else "BUY", type=kind, positionSide=side)
    if side == "BOTH" and extra.get("closePosition") != "true":
        extra["reduceOnly"] = "true"
    return extra


def trigger(p, what, value, limit):
    """what is 'tp' or 'sl'. With a limit price it is a limit order, otherwise market."""
    kind = "TAKE_PROFIT" if what == "tp" else "STOP"
    args = {"algoType": "CONDITIONAL", "triggerPrice": price_of(p["symbol"], value),
            "workingType": "CONTRACT_PRICE"}
    if limit:
        args.update(price=price_of(p["symbol"], limit), timeInForce="GTC",
                    quantity=f"{abs(Decimal(p['positionAmt'])):f}")
    else:
        kind += "_MARKET"
        args["closePosition"] = "true"
    c("POST", "/fapi/v1/algoOrder", **exit_order(p, kind, **args))


def close(p, limit=None):
    kind, extra = "MARKET", {"quantity": f"{abs(Decimal(p['positionAmt'])):f}"}
    if limit:
        kind = "LIMIT"
        extra.update(price=price_of(p["symbol"], limit), timeInForce="GTC")
    c("POST", "/fapi/v1/order", **exit_order(p, kind, **extra))


def order(b):
    symbol, side = str(b["symbol"]).upper(), b["side"]
    if side not in ("LONG", "SHORT"):
        raise ValueError("Choose long or short")
    t = ticket(symbol)
    margin = float(b.get("margin") or 0)
    if not 0 < margin <= trader.MAX_MARGIN:
        raise ValueError(f"Cost must be between 0 and {trader.MAX_MARGIN:g} USDT")
    limit = price_of(symbol, b.get("price")) if b.get("type") == "LIMIT" else None
    tp, sl = b.get("tp"), b.get("sl")
    if limit and (tp or sl):
        raise ValueError("For limit orders, add TP/SL on the position after it fills")
    r = rules(symbol)
    ref = float(limit or t["mark"])
    qty = fit(margin * t["leverage"] / ref, r["LOT_SIZE" if limit else "MARKET_LOT_SIZE"]["stepSize"], ROUND_DOWN)
    if float(qty) * ref < float(r["MIN_NOTIONAL"]["notional"]):
        raise ValueError(f"Order value must be over {r['MIN_NOTIONAL']['notional']} USDT")
    d = 1 if side == "LONG" else -1
    if (sl and (ref - float(sl)) * d <= 0) or (tp and (float(tp) - ref) * d <= 0):
        raise ValueError("TP or SL is on the wrong side of the price")
    position_side = side if t["hedge"] else "BOTH"
    args = {"symbol": symbol, "side": "BUY" if d == 1 else "SELL", "positionSide": position_side,
            "type": "LIMIT" if limit else "MARKET", "quantity": f"{qty:f}"}
    if limit:
        args.update(price=limit, timeInForce="GTC")
    c("POST", "/fapi/v1/order", **args)
    if sl:
        try:
            trigger(find(symbol, position_side), "sl", sl, None)
        except ValueError as e:
            try:
                close(find(symbol, position_side))
            except ValueError:
                raise ValueError(f"DANGER: stop loss AND closing failed. Check {symbol} in Binance NOW. {e}")
            raise ValueError(f"Stop loss rejected, so the position was closed. {e}")
    if tp:
        try:
            trigger(find(symbol, position_side), "tp", tp, None)
        except ValueError as e:
            raise ValueError(f"Order is open, but the take profit failed: {e}")


def act(b):
    a, symbol = b.get("action"), str(b.get("symbol") or "").upper()
    with trader.busy:
        if a == "order":
            order(b)
        elif a == "leverage":
            c("POST", "/fapi/v1/leverage", symbol=symbol, leverage=int(b["value"]))
        elif a == "marginType":
            c("POST", "/fapi/v1/marginType", symbol=symbol, marginType=b["value"])
        elif a == "mode":
            c("POST", "/fapi/v1/positionSide/dual", dualSidePosition="true" if b["value"] else "false")
        elif a == "cancel":
            if b.get("algo"):
                c("DELETE", "/fapi/v1/algoOrder", algoid=int(b["id"]))
            else:
                c("DELETE", "/fapi/v1/order", symbol=symbol, orderId=int(b["id"]))
        else:
            p = find(symbol, b.get("positionSide"))
            if a == "close":
                close(p, b.get("price"))
            elif a == "tpsl":
                for k in ("tp", "sl"):
                    if b.get(k):
                        trigger(p, k, b[k], b.get(k + "Limit"))
            elif a == "margin":
                value = float(b["value"])
                c("POST", "/fapi/v1/positionMargin", symbol=symbol, positionSide=p["positionSide"],
                  amount=abs(value), type=1 if value > 0 else 2)
            else:
                raise ValueError("Unknown action")


def sync_levels(db, lock, save):
    """Copy TP/SL from open Binance positions to website trades and their Telegram messages."""
    with lock:  # executed trades, plus any open trade still missing a TP or SL
        trades = [t for t in db["trades"] if t["status"] == "OPEN" and not t.get("test")
                  and not t.get("link", {}).get("done")
                  and (t.get("link") or not t["tps"] or not t["sl"])]
    if not trades:
        return
    held = {(p["symbol"], "LONG" if Decimal(p["positionAmt"]) > 0 else "SHORT")
            for p in c("GET", "/fapi/v3/positionRisk") if Decimal(p["positionAmt"]) != 0}
    orders = c("GET", "/fapi/v1/openAlgoOrders")
    seen = set()
    for t in trades:  # newest first: one trade per position
        key = (t["symbol"], t["side"])
        linked = t.get("link")
        if key in seen or (linked and linked["live"] != trader.LIVE):
            continue
        seen.add(key)
        if key not in held:
            if linked:  # position closed: a later one must not overwrite this trade
                with lock:
                    t["link"] = {"done": True}
                    save()
            continue
        d = 1 if t["side"] == "LONG" else -1

        def levels(kind):
            found = [Decimal(o["triggerPrice"]) for o in orders
                     if o["symbol"] == t["symbol"] and o["side"] == ("SELL" if d == 1 else "BUY")
                     and o.get("positionSide", "BOTH") in ("BOTH", t["side"])
                     and str(o.get("orderType")).startswith(kind)]
            return [f"{x.normalize():f}" for x in sorted(found, key=lambda x: x * d)]
        tps, stops = levels("TAKE_PROFIT"), levels("STOP")
        sl = stops[-1] if stops else ""  # the stop that would trigger first
        if not linked:
            if not (tps or sl):
                continue
            tps, sl = tps or t["tps"], sl or t["sl"]
        if [float(x) for x in tps] == [float(x) for x in t["tps"]] and float(sl or 0) == float(t["sl"] or 0):
            continue
        with lock:
            if t not in db["trades"] or t["status"] != "OPEN":
                continue
            t.update(tps=tps, sl=sl, sl0=t.get("sl0") or sl, link={"live": trader.LIVE},
                     hit=[x for x in t.get("hit", []) if x in tps], updatedAt=int(time.time() * 1000))
            save()
        telegram.publish(t["id"], new=False)
        telegram.alert(t, f"✏️ {t['symbol']} updated. TP: {', '.join(tps) or 'none'}, SL: {sl or 'none'}")


def start(db, lock, save):
    def work():
        while True:
            time.sleep(10)
            try:
                if trader.KEY and trader.SECRET:
                    with trader.busy:
                        sync_levels(db, lock, save)
            except Exception as e:
                print("TP/SL sync failed:", e)

    threading.Thread(target=work, daemon=True).start()

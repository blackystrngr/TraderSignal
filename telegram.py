"""Posts trades to a Telegram channel and edits the same message on changes."""
import html, json, os, queue, threading, time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
CHAT = os.environ.get("TELEGRAM_CHAT_ID", "")
jobs = queue.Queue()


def message(t):
    import prices  # imported here because prices imports this module
    e = html.escape
    dot = "🟢" if t["side"] == "LONG" else "🔴"
    state = {"OPEN": "⚡ Active", "CLOSED": "✅ Closed", "CANCELLED": "✖️ Cancelled"}[t["status"]]
    kind = "Limit" if t["type"] == "LIMIT" else "Market"
    entry = f"<code>{e(t['entry'])}</code>" if t["entry"] else "market price"
    lines = [f"{dot} <b>{e(t['symbol'])}  {t['side']}</b>", state, "",
             f"🎯 Entry ({kind}): {entry}"]
    for i, p in enumerate(t["tps"], 1):
        label = f"TP{i}" if len(t["tps"]) > 1 else "TP"
        mark = " ✅" if p in t.get("hit", []) else ""
        lines.append(f"💰 {label}: <code>{e(p)}</code>{mark}")
    lines.append(f"🛑 SL: <code>{e(t['sl'])}</code>")
    lines.append(f"⚙️ Leverage: {t.get('leverage', 1)}x")
    ratios = prices.rr(t)
    if ratios:
        lines.append("⚖️ R:R: " + ", ".join(f"1:{r:g}" for r in ratios))
    value = prices.pnl(t)
    if value is not None:
        label = "Result" if t["status"] == "CLOSED" else "Live PnL"
        lines.append(f"{'📈' if value >= 0 else '📉'} <b>{label}: {value:+.2f}%</b>")
    elif t["status"] == "OPEN" and t["type"] == "LIMIT" and not t.get("filled"):
        lines.append("⏳ Waiting for limit fill")
    if t["status"] == "CLOSED" and t.get("exit"):
        lines.append(f"🏁 Exit: <code>{e(t['exit'])}</code>")
    if t["note"]:
        lines += ["", "📝 " + e(t["note"])]
    return "\n".join(lines)


def call(method, data, token=None, timeout=15):
    req = Request(f"https://api.telegram.org/bot{token or TOKEN}/{method}",
                  json.dumps(data).encode(), {"Content-Type": "application/json"})
    for _ in range(3):
        try:
            with urlopen(req, timeout=timeout) as r:
                return json.load(r)["result"]
        except HTTPError as err:
            info = json.load(err)
            if err.code == 429:  # rate limited: wait and retry
                time.sleep(info.get("parameters", {}).get("retry_after", 5))
            elif "not modified" in info.get("description", ""):
                return None
            else:
                raise RuntimeError(info.get("description"))
    raise RuntimeError("rate limited")


def start(db, lock, save):
    """Start one background worker, so messages stay in order and the site never waits."""
    def work():
        while True:
            action, key = jobs.get()
            try:
                if action == "delete":
                    call("deleteMessage", {"chat_id": CHAT, "message_id": key})
                    continue
                if action == "alert":
                    mid, text = key
                    call("sendMessage", {"chat_id": CHAT, "text": text, "reply_parameters":
                         {"message_id": mid, "allow_sending_without_reply": True}})
                    continue
                with lock:
                    t = next((x for x in db["trades"] if x["id"] == key), None)
                    if not t:
                        continue
                    text, mid = message(t), t.get("tg")
                data = {"chat_id": CHAT, "text": text, "parse_mode": "HTML"}
                if mid:
                    call("editMessageText", {**data, "message_id": mid})
                else:
                    sent = call("sendMessage", data)
                    with lock:
                        t["tg"] = sent["message_id"]
                        save()
                        if t not in db["trades"]:  # deleted while sending
                            jobs.put(("delete", t["tg"]))
            except Exception as err:
                print("Telegram failed:", err)
            finally:
                time.sleep(3)  # stay within channel rate limits

    threading.Thread(target=work, daemon=True).start()


def publish(trade_id):
    if TOKEN and CHAT:
        jobs.put(("publish", trade_id))


def alert(message_id, text):
    if TOKEN and CHAT:
        jobs.put(("alert", (message_id, text)))


def remove(message_id):
    if TOKEN and CHAT and message_id:
        jobs.put(("delete", message_id))


def configure(token, chat):
    global TOKEN, CHAT
    TOKEN, CHAT = token, chat


def check(token, chat):
    """Raises if the token or channel is wrong. Returns the channel title."""
    call("getMe", {}, token)
    info = call("getChat", {"chat_id": chat}, token)
    return info.get("title") or str(chat)

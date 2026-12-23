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
    if t.get("test"):
        lines.insert(0, "🧪 <b>TEST TRADE</b>")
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


def targets(t, new):
    """Chats that get this trade, as (chat, message id). new=False only lists messages already sent."""
    import bot  # imported here because bot imports this module
    dm, out = t.get("dm", {}), []
    if t.get("test"):  # test trades only ever go to the owner's own chat
        wanted = [bot.ADMIN] if bot.ADMIN and (t.get("channel") or t.get("push")) else []
    else:
        if CHAT and (t.get("tg") or (new and t.get("channel", True))):
            out.append((CHAT, t.get("tg")))
        wanted = list(bot.users)  # removed users get no more updates
    for uid in wanted:
        if uid in dm or (new and (t.get("push") or t.get("test"))):
            out.append((uid, dm.get(uid)))
    return out


def sent(t):
    """All (chat, message id) pairs that exist for this trade."""
    return ([(CHAT, t["tg"])] if t.get("tg") else []) + list(t.get("dm", {}).items())


def start(db, lock, save):
    """Start one background worker, so messages stay in order and the site never waits."""
    def pause(chat):
        time.sleep(3 if chat == CHAT else 0.1)  # channels have a tighter rate limit

    def deliver(t, chat, text, mid):
        data = {"chat_id": chat, "text": text, "parse_mode": "HTML"}
        if mid:
            call("editMessageText", {**data, "message_id": mid})
            return
        new_id = call("sendMessage", data)["message_id"]
        with lock:
            if chat == CHAT:
                t["tg"] = new_id
            else:
                t["dm"] = {**t.get("dm", {}), chat: new_id}
            save()
            if t not in db["trades"]:  # deleted while sending
                jobs.put(("delete", (chat, new_id)))

    def work():
        while True:
            action, arg = jobs.get()
            try:
                if action == "delete":
                    chat, mid = arg
                    call("deleteMessage", {"chat_id": chat, "message_id": mid})
                    pause(chat)
                    continue
                if action == "alert":
                    chat, mid, text = arg
                    call("sendMessage", {"chat_id": chat, "text": text, "reply_parameters":
                         {"message_id": mid, "allow_sending_without_reply": True}})
                    pause(chat)
                    continue
                key, new = arg
                with lock:
                    t = next((x for x in db["trades"] if x["id"] == key), None)
                    if not t:
                        continue
                    text, chats = message(t), targets(t, new)
                for chat, mid in chats:
                    try:  # one blocked user must not stop the others
                        deliver(t, chat, text, mid)
                    except Exception as err:
                        print("Telegram failed:", err)
                    pause(chat)
            except Exception as err:
                print("Telegram failed:", err)
                time.sleep(3)

    threading.Thread(target=work, daemon=True).start()


def publish(trade_id, new=True):
    if TOKEN:
        jobs.put(("publish", (trade_id, new)))


def alert(t, text):
    if TOKEN:
        for chat, mid in targets(t, False):
            jobs.put(("alert", (chat, mid, text)))


def remove(t):
    if TOKEN:
        for pair in sent(t):
            jobs.put(("delete", pair))


def configure(token, chat):
    global TOKEN, CHAT
    TOKEN, CHAT = token, chat


def check(token, chat):
    """Raises if the token or channel is wrong. Returns the channel title."""
    call("getMe", {}, token)
    info = call("getChat", {"chat_id": chat}, token)
    return info.get("title") or str(chat)

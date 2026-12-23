"""Private chat bot: approved users view trades, only the owner manages who is approved."""
import html, json, os, re, threading, time
from datetime import datetime, timezone

import prices
import telegram

ADMIN = os.environ.get("TELEGRAM_ADMIN_ID", "").strip()  # your own numeric Telegram ID
FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot_users.json")
PAGE = 4  # trades per page, to stay under Telegram's message length limit
users = {}  # chat ID (string) -> name. Only the bot thread changes it.
told = {}  # unapproved ID -> last time we replied
db, lock = None, None


def save_users():
    fd = os.open(FILE + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(users, f)
    os.replace(FILE + ".tmp", FILE)


def send(chat, text, buttons=None, edit=None):
    data = {"chat_id": chat, "text": text, "parse_mode": "HTML"}
    if buttons:
        data["reply_markup"] = {"inline_keyboard": buttons}
    if edit:
        telegram.call("editMessageText", {**data, "message_id": edit})
    else:
        telegram.call("sendMessage", data)


def button(text, data):
    return {"text": text, "callback_data": data}


def trades(q="", owner=False):
    with lock:  # only the owner sees test trades
        return [dict(t) for t in db["trades"] if q in t["symbol"] and (owner or not t.get("test"))]


def tabs(q="", owner=False):
    found = trades(q, owner)
    active = sum(t["status"] == "OPEN" for t in found)
    return [[button(f"⚡ Active ({active})", f"v:active:0:{q}"),
             button(f"🏁 Ended ({len(found) - active})", f"v:ended:0:{q}")],
            [button("📊 Performance", f"v:stats:0:{q}")]]


def card(t):
    text = telegram.message(t)
    price = prices.current(t["symbol"])
    if t["status"] == "OPEN" and price:
        text += f"\n💵 Price now: <code>{html.escape(price)}</code>"
    opened = datetime.fromtimestamp(t["createdAt"] / 1000, timezone.utc)
    return text + f"\n🕒 {opened:%d %b %Y, %H:%M} UTC"


def average(values):
    return sum(values) / len(values)


def summary(title, done):
    wins = sum(t["pnl"] > 0 for t in done)
    losses = sum(t["pnl"] < 0 for t in done)
    total = sum(t["pnl"] for t in done)
    lines = [f"<b>{title}</b>", f"Win rate {wins / len(done) * 100:.1f}%",
             f"{len(done)} trades: {wins} won, {losses} lost, {len(done) - wins - losses} break-even"]
    s = [x for x in (prices.stats(t) for t in done) if x]
    if s:
        lines.append(f"Average planned R:R 1:{average([x['planned'] for x in s]):.2f}, "
                     f"average result {average([x['r'] for x in s]):+.2f}R")
    lines.append(f"Average per trade {total / len(done):+.2f}%, sum {total:+.2f}%")
    return "\n".join(lines)


def performance(q):
    done = [{**t, "pnl": prices.pnl(t)} for t in trades(q) if t["status"] == "CLOSED"]
    done = [t for t in done if t["pnl"] is not None]
    if not done:
        return "No closed results yet."
    months = {}
    for t in done:
        ms = t.get("closedAt") or t.get("updatedAt") or t["createdAt"]
        d = datetime.fromtimestamp(ms / 1000, timezone.utc)
        months.setdefault((d.year, d.month), (f"{d:%B %Y}", []))[1].append(t)
    parts = [summary("All time", done)]
    # latest 12 months, so the message stays short enough
    parts += [summary(*months[k]) for k in sorted(months, reverse=True)[:12]]
    return "\n\n".join(parts)


def view(tab, page, q, owner=False):
    heading = f"🔎 {q}\n\n" if q else ""
    nav = []
    if tab == "stats":
        body, page = performance(q), 0
    else:
        shown = [t for t in trades(q, owner) if (t["status"] == "OPEN") == (tab == "active")]
        pages = max(1, -(-len(shown) // PAGE))
        page = max(0, min(page, pages - 1))
        body = "\n\n➖➖➖\n\n".join(card(t) for t in shown[page * PAGE:(page + 1) * PAGE]) \
            or f"No {tab} trades{' for this coin' if q else ' yet'}."
        if pages > 1:
            heading += f"Page {page + 1} of {pages}\n\n"
            if page:
                nav.append(button("⬅️ Newer", f"v:{tab}:{page - 1}:{q}"))
            if page < pages - 1:
                nav.append(button("Older ➡️", f"v:{tab}:{page + 1}:{q}"))
    rows = ([nav] if nav else []) + [[button("🔄 Refresh", f"v:{tab}:{page}:{q}")]] + tabs(q, owner)
    if q:
        rows.append([button("✖️ Clear search", "v:active:0:")])
    return heading + body, rows


def user_list():
    if not users:
        return "No users yet. Add one with <code>/add ID name</code>", None
    text = "\n".join(f"• {html.escape(name)}: <code>{uid}</code>" for uid, name in users.items())
    return f"<b>Approved users ({len(users)})</b>\n{text}", \
        [[button(f"❌ Remove {name}", f"rm:{uid}")] for uid, name in users.items()]


def admin_command(chat, cmd, args):
    """Returns True if the command was an owner command."""
    if cmd == "/users":
        send(chat, *user_list())
    elif cmd in ("/add", "/remove"):
        uid = args[0] if args else ""
        if not re.fullmatch(r"[1-9]\d{4,19}", uid):
            send(chat, f"Use <code>{cmd} 123456789</code>. The person gets their ID by sending /id to this bot.")
        elif cmd == "/add":
            users[uid] = " ".join(args[1:])[:30] or uid
            save_users()
            try:
                send(uid, "✅ You now have access.", tabs())
                note = "They have been told."
            except Exception:
                note = "I couldn't message them. They need to press Start in this bot."
            send(chat, f"Added <b>{html.escape(users[uid])}</b>. {note}")
        elif users.pop(uid, None) is None:
            send(chat, "That ID isn't on the list.")
        else:
            save_users()
            send(chat, "Removed. They can't view trades any more.")
    else:
        return False
    return True


def handle(update):
    query = update.get("callback_query")
    msg = query.get("message") if query else update.get("message")
    if query:
        telegram.call("answerCallbackQuery", {"callback_query_id": query["id"]})
    if not msg or msg["chat"]["type"] != "private":  # never show trades in groups
        return
    chat = str(msg["chat"]["id"])
    owner = bool(ADMIN) and chat == ADMIN
    text = "" if query else msg.get("text", "").strip()
    words = text.split()
    cmd = words[0].split("@")[0].lower() if words else ""
    if cmd == "/id":
        if owner or chat in users or time.time() - told.get(chat, 0) > 60:
            told[chat] = time.time()
            send(chat, f"Your ID: <code>{chat}</code>")
        return
    if not owner and chat not in users:  # checked on every message and button
        if time.time() - told.get(chat, 0) > 60:
            told[chat] = time.time()
            send(chat, f"🔒 This bot is private.\nYour ID: <code>{chat}</code>\nSend it to the owner to get access.")
        return
    if query:
        data = query.get("data", "")
        if data.startswith("rm:"):
            if owner and users.pop(data[3:], None) is not None:
                save_users()
                send(chat, *user_list(), edit=msg["message_id"])
        elif data.startswith("v:"):
            _, tab, page, q = data.split(":", 3)
            send(chat, *view(tab, int(page), q, owner), edit=msg["message_id"])
        return
    if owner and admin_command(chat, cmd, words[1:]):
        return
    if cmd in ("/active", "/ended", "/stats"):
        send(chat, *view(cmd[1:], 0, "", owner))
    elif re.fullmatch(r"[A-Za-z0-9_]{2,20}", text):  # a coin name searches, like the site
        send(chat, *view("active", 0, text.upper(), owner))
    else:
        help_text = "📈 <b>Signal desk</b>\nPick a tab, or type a coin name (like BTC) to search."
        if owner:
            help_text += ("\n\n<b>Owner</b>\n<code>/add ID name</code> give access\n"
                          "<code>/remove ID</code> take access away\n/users list who has access")
        send(chat, help_text, tabs("", owner))


def start(database, database_lock):
    global db, lock
    db, lock = database, database_lock
    if os.path.exists(FILE):
        with open(FILE) as f:
            users.update(json.load(f))
    if not ADMIN:
        print("TELEGRAM_ADMIN_ID is not set: send /id to the bot, add it to /etc/signals.env and restart.")

    def work():
        token, offset = None, 0
        while True:
            try:
                if not telegram.TOKEN:
                    time.sleep(5)
                    continue
                if token != telegram.TOKEN:  # first run, or changed in Settings
                    token, offset = telegram.TOKEN, 0
                updates = telegram.call("getUpdates", {"offset": offset, "timeout": 25,
                                        "allowed_updates": ["message", "callback_query"]}, token, timeout=35)
                for update in updates:
                    offset = update["update_id"] + 1
                    try:
                        handle(update)
                    except Exception as err:
                        print("Bot reply failed:", err)
            except Exception as err:
                print("Bot polling failed:", err)
                time.sleep(10)

    threading.Thread(target=work, daemon=True).start()

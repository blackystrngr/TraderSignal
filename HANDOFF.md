# Handoff: Signal desk

## Idea and owner
The owner is a crypto trader who shares Binance Futures signals with friends on a website and a Telegram channel.
The owner asked for a working core first, to adjust later. Keep it simple, mainly Python 3.

## Requirements
- Only the admin posts and edits trades. Friends are view only, with a separate password and a 3-day session.
- Inputs: futures coin (with favorites), long/short, market or limit entry, take profits, stop loss.
- One-click price copy on the website and in Telegram.
- Modern, crypto-friendly UI and Telegram messages.
- Active and Ended tabs.
- Planned: automatic risk/reward, and profit/loss percentage per coin from real-time prices,
  shown on the site and updated in the same Telegram message.

## Deployment
- Ubuntu VPS, public internet, https://kisal.blackstrngr.qzz.io:4455
- Certificate: /root/cert/kisal.blackstrngr.qzz.io/{fullchain,privkey}.pem, passed in by systemd LoadCredential
- The VPS hostname is "xray"; it may run Xray, so don't disturb other ports or services.
- App in /opt/signals, user "signals", service "signals", secrets in /etc/signals.env
- Install/update: `bash install.sh`. Logs: `journalctl -u signals`.

## Code
- app.py: standard-library HTTPS server, sessions (memory), login rate limit, trade validation, data.json.
- telegram.py: one background worker; sendMessage / editMessageText / deleteMessage, HTML mode, prices in <code>.
- public/index.html: single-file UI, plain JavaScript, refreshes every 5 s.

## API
- POST /api/login {password}; POST /api/logout
- GET /api/state (logged in), GET /api/symbols (logged in)
- POST /api/trades {id?, symbol, side, type, entry, tps: "a, b", sl, status, note} (admin)
- DELETE /api/trades?id= (admin); POST /api/favorites {symbol} toggles (admin)

## Trade record
id, symbol, side, type, entry (string or null), tps (list), sl, status (OPEN/CLOSED/CANCELLED),
note, createdAt, updatedAt (ms), tg (Telegram message id)

## Status
Python files pass a compile check. The assistant that built it never ran it; verify on the VPS first.
Known limits: restart logs everyone out; a failed Telegram send is only logged (saving the trade again retries);
market entry is the price at posting time.

## Prices and PnL (done, prices.py)
- All futures prices polled every 5 s (last price, not mark price). Stale after 60 s.
- PnL % = price move x leverage (floor -100), no fees, funding or liquidation price.
- Fields added: leverage, filled (limit orders), exit (closed trades).
- Limit fills are detected from polled prices, so a very brief wick can be missed.
- Telegram open trades re-edited about every 60 s. No auto close on TP or SL.

## Next
TP/SL hit detection is done (prices.check_hits): alerts reply to the trade's Telegram message; the trade auto-closes
on SL or the last TP (exit = that level). No partial closes, so TP1 followed by SL records the SL result.
Performance tab (index.html) uses CLOSED trades with a known PnL; sl0 keeps the first SL for R figures.
Ideas not built: position size calculator, partial closes, daily backup, per-friend logins.

Risk/reward is done: prices.rr(), one ratio per TP from the current SL; hidden once SL is at break-even or in profit.

## Settings (admin only)
Settings panel in index.html; endpoints /api/settings, /api/settings/{telegram,telegram-test,password,logout-users,reset}, /api/backup.
settings.json (mode 600, next to data.json) holds the Telegram token and channel and the scrypt hashes of changed passwords.
It overrides /etc/signals.env. The token is never sent back to the browser, only its last 4 characters.
Reset writes backup-YYYYMMDD-HHMMSS.json first, keeps favorites, and can delete the Telegram messages.

## Activity (admin only, activity.py)
Each login makes a session record (role, IP, parsed browser/OS/device, client fingerprint, login time, last check, check count).
Each GET /api/state poll updates last check; "online" means a check within 3 minutes. Failed logins are logged too.
Stored in activity.json (mode 600, latest 500 sessions and 200 failures). Admin can end a session (not block it).
The fingerprint is a hash of browser properties made in index.html at login. It is a hint, easy to spoof.
The login page tells users that visits are logged. IP is the direct TCP peer; behind a reverse proxy, read X-Forwarded-For instead.
Not built: IP geolocation, blocking an IP or device.

## Private bot (bot.py)
Long-polls getUpdates with the same token as the channel. Owner = TELEGRAM_ADMIN_ID (env only).
Approved IDs are in bot_users.json (mode 600). Access is checked on every message and button; groups are ignored.
Read-only views of Active, Ended and Performance; no trade editing through the bot. No push messages to users.

## Rules
Never expose settings.json or backup files.
Never commit passwords or the bot token. Keep admin checks on the server. Render user text with textContent / html.escape.

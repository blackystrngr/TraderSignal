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
- public/index.html: single-file UI, plain JavaScript, refreshes every 15 s.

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

## Next: prices and profit/loss (prices.py)
- Fetch https://fapi.binance.com/fapi/v1/ticker/price (all symbols in one call).
- Risk/reward = |TP - entry| / |entry - SL|. PnL % = (price - entry) / entry * 100, negated for SHORT; state leverage if added.
- Unfilled limit orders need a fill check before showing PnL.
- Freeze PnL when a trade ends (store the exit price).
- Add to telegram.message() and re-publish on a throttle (for example every 60 s, open trades only)
  to stay within Telegram rate limits.

## Rules
Never commit passwords or the bot token. Keep admin checks on the server. Render user text with textContent / html.escape.

# Trade signals (Python 3, no packages needed)
Install or update on the VPS, as root: `bash install.sh`
Logs: `journalctl -u signals -e`
After renewing the SSL certificate: `systemctl restart signals`
Change password: edit /etc/signals.env, then restart.
## Private bot
Set TELEGRAM_ADMIN_ID (your own numeric ID) in /etc/signals.env and restart. Send /id to the bot to get it.
Friends send /id to the bot and give you the number. Then: `/add ID name`, `/remove ID`, `/users`.
The list is in /opt/signals/bot_users.json. Views: /active, /ended, /stats, or type a coin name.
## Sending and testing
One checkbox in the trade form sends to the Telegram channel and bot users. A sent message keeps updating; delete the trade to remove it.
A trade marked "Test trade" when created shows only to the admin on the website. It is never sent to Telegram or shown in the bot.
A new trade needs Yes on checklist questions 2, 4, 6 and 8 (the OB model needs only 2 and 4). Question 9 (any exceptions?) is saved but does not block. The admin-only Checklist tab shows the saved answers. Friends and Telegram never get them.
## Real trading
BINANCE_LIVE picks the account: 0 = demo (BINANCE_DEMO_API_KEY, BINANCE_DEMO_API_SECRET), 1 = real money (BINANCE_API_KEY, BINANCE_API_SECRET).
These and BINANCE_MAX_MARGIN are in /etc/signals.env; restart after changes.
Use a key with Futures enabled, withdrawals off and your server IP only. Editing a trade never changes Binance orders.
Trades are stored in /opt/signals/data.json (back it up). Avoid " and \ in the password.

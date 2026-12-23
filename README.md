# Trade signals (Python 3, no packages needed)
Install or update on the VPS, as root: `bash install.sh`
Logs: `journalctl -u signals -e`
After renewing the SSL certificate: `systemctl restart signals`
Change password: edit /etc/signals.env, then restart.
## Private bot
Set TELEGRAM_ADMIN_ID (your own numeric ID) in /etc/signals.env and restart. Send /id to the bot to get it.
Friends send /id to the bot and give you the number. Then: `/add ID name`, `/remove ID`, `/users`.
The list is in /opt/signals/bot_users.json. Views: /active, /ended, /stats, or type a coin name.
Trades are stored in /opt/signals/data.json (back it up). Avoid " and \ in the password.

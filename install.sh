#!/bin/bash
# Run as root from the unzipped folder: bash install.sh
set -e
CERTS=/root/cert/kisal.blackstrngr.qzz.io
apt-get install -y python3
id signals &>/dev/null || useradd -r -s /usr/sbin/nologin signals
mkdir -p /opt/signals
cp -r app.py futures.py trader.py bot.py telegram.py prices.py activity.py public /opt/signals/
chown -R signals:signals /opt/signals
if [ ! -f /etc/signals.env ]; then
  read -rsp "New admin password (8+ characters): " PW; echo
  [ ${#PW} -ge 8 ] || { echo "Too short, run again."; exit 1; }
  (umask 077; printf 'ADMIN_PASSWORD="%s"\n' "$PW" > /etc/signals.env)
fi
if ! grep -q '^USER_PASSWORD=' /etc/signals.env; then
  read -rsp "New password for friends (8+ characters, different from admin): " UP; echo
  [ ${#UP} -ge 8 ] || { echo "Too short, run again."; exit 1; }
  printf 'USER_PASSWORD="%s"\n' "$UP" >> /etc/signals.env
fi
if ! grep -q '^TELEGRAM_BOT_TOKEN=' /etc/signals.env; then
  read -rsp "Telegram bot token (Enter to skip): " TOKEN; echo
  if [ -n "$TOKEN" ]; then
    read -rp "Channel ID (@name or -100...): " CHAT
    printf 'TELEGRAM_BOT_TOKEN="%s"\nTELEGRAM_CHAT_ID="%s"\n' "$TOKEN" "$CHAT" >> /etc/signals.env
  fi
fi
if ! grep -q '^TELEGRAM_ADMIN_ID=' /etc/signals.env; then
  read -rp "Your own Telegram ID, to manage bot users (Enter to skip; send /id to the bot to get it): " AID
  if [[ "$AID" =~ ^[0-9]+$ ]]; then printf 'TELEGRAM_ADMIN_ID="%s"\n' "$AID" >> /etc/signals.env; fi
fi
# Older installs kept the demo keys under BINANCE_API_*: move them once
if ! grep -q '^BINANCE_DEMO_API_KEY=' /etc/signals.env && ! grep -Eq '^BINANCE_LIVE="?1"?$' /etc/signals.env; then
  sed -i 's/^BINANCE_API_KEY=/BINANCE_DEMO_API_KEY=/; s/^BINANCE_API_SECRET=/BINANCE_DEMO_API_SECRET=/' /etc/signals.env
fi
ask_keys() {  # $1 = variable prefix, $2 = account name. Empty lines are written if skipped.
  grep -q "^$1_KEY=" /etc/signals.env && return 0
  local BK BS=""
  read -rsp "Binance Futures $2 API key (Enter to skip): " BK; echo
  if [ -n "$BK" ]; then read -rsp "Binance Futures $2 API secret: " BS; echo; fi
  printf '%s_KEY="%s"\n%s_SECRET="%s"\n' "$1" "$BK" "$1" "$BS" >> /etc/signals.env
}
ask_keys BINANCE_DEMO_API DEMO
ask_keys BINANCE_API LIVE
grep -q '^BINANCE_LIVE=' /etc/signals.env || echo 'BINANCE_LIVE="0"' >> /etc/signals.env
grep -q '^BINANCE_MAX_MARGIN=' /etc/signals.env || echo 'BINANCE_MAX_MARGIN="100"' >> /etc/signals.env
cat > /etc/systemd/system/signals.service <<UNIT
[Unit]
Description=Trade signals
After=network.target

[Service]
User=signals
WorkingDirectory=/opt/signals
EnvironmentFile=/etc/signals.env
LoadCredential=fullchain.pem:$CERTS/fullchain.pem
LoadCredential=privkey.pem:$CERTS/privkey.pem
ExecStart=/usr/bin/python3 -u /opt/signals/app.py
Restart=always

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable signals
systemctl restart signals
if command -v ufw >/dev/null; then ufw allow 4455/tcp; fi
sleep 2
systemctl --no-pager status signals
echo "Open https://kisal.blackstrngr.qzz.io:4455"

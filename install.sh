#!/bin/bash
# Run as root from the unzipped folder: bash install.sh
set -e
CERTS=/root/cert/kisal.blackstrngr.qzz.io
apt-get install -y python3
id signals &>/dev/null || useradd -r -s /usr/sbin/nologin signals
mkdir -p /opt/signals
cp -r app.py public /opt/signals/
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

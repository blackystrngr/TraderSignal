# Trade signals (Python 3, no packages needed)
Install or update on the VPS, as root: `bash install.sh`
Logs: `journalctl -u signals -e`
After renewing the SSL certificate: `systemctl restart signals`
Change password: edit /etc/signals.env, then restart.
Trades are stored in /opt/signals/data.json (back it up). Avoid " and \ in the password.

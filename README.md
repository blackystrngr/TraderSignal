# Trade signals
Needs Node.js 18 or newer. No packages to install.

Mac/Linux:          ADMIN_PASSWORD='your-long-password' node server.js
Windows PowerShell: $env:ADMIN_PASSWORD='your-long-password'; node server.js

Open http://localhost:3000. Friends see signals without logging in; only you can post, edit or delete.

## Putting it online
- Use a VPS, or a Node host with a persistent disk (trades are saved in data.json).
- Use HTTPS, so your password is not sent in plain text.
- Anyone with the link can view the signals.
- Restarting the server logs you out.
- If Binance blocks your server's region, the coin list and market price won't load. You can still type symbols.

## Later
Telegram and live profit/loss: hook into the "future" comment in server.js.

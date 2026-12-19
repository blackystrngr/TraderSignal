# Signal desk
A private Binance Futures signal board: you post trades, friends view and copy prices.

## Roles
- Admin: post, edit, end, delete, manage favorites. Session lasts 7 days.
- Friends: view only, with a shared password. Session lasts 3 days.

## Files
    app.py             server, login, trade rules, storage
    public/index.html  interface
    telegram.py        channel posting
    activity.py        login and visit log
    HANDOFF.md         context for the next developer or AI
    install.sh         VPS setup and updates
    README.md          running and maintenance
    PLAN.md            this plan
    data.json          created on the server in /opt/signals

## Roadmap
1. Done: core signals, two logins, Active and Ended tabs, new interface.
2. Done: live profit/loss with leverage (prices.py). Risk/reward included.
7. Done: admin Activity panel (online users, IP, device, login and check times).
6. Done: admin Settings panel (Telegram, passwords, backup, reset).
5. Done: TP/SL alerts as Telegram replies, Performance tab.
3. Done: telegram.py posts to the channel, edits on change, tap-to-copy prices.

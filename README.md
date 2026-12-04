# Zone BM Checklist Bot 🤖

A Telegram bot (and Telegram Mini App) for Zone BM teams to work through their daily checklist, sourced from Google Sheets.

---

## Features

- 🗓️ Weekday Zone BM or 🧹 Weekend Reset, chosen once a day by the first person to open the bot
- 👥 Pick your team; see only your team's areas
- 📖 Instructions, equipment and photo guide per task
- ✅ Tick tasks done/undone, with who did each one
- ✨ **Checklist Mini App**: a full-screen checklist inside Telegram (search, hide done, tick all, photo guides)
- 📊 Team progress, plus an all-teams summary for admins and an optional midday post to a group
- 🔄 Automatic daily reset at 3 AM SGT; `/reload` re-reads the sheet without losing ticks
- 🎄 Christmas look from 1 Dec to 6 Jan (set `THEME=off` to turn it off)

Progress is kept in memory: a restart or redeploy clears today's ticks.

---

## Files

```
bot.py           # The bot: chat flow, Google Sheets, schedules, and the Mini App's logic
miniapp.py       # Web server for the Mini App (checks Telegram's signature on every request)
webapp/          # Mini App page: index.html, app.css, app.js
requirements.txt
railway.toml
.env.example
```

---

## Google Sheet

Two tabs: `Tasks` (weekday) and `Weekend`. Column headers (all configurable):

| Task | Category | Task Description | Equipment | Area | Photo |
|------|----------|------------------|-----------|------|-------|

`Area` must match the team → area list in `TEAM_AREAS` in `bot.py` exactly. `Photo` can be a Google Drive share link (the file must be shared as "Anyone with the link").

Share the sheet with the service account's email (Viewer is enough).

---

## Railway variables

| Variable | Required | Notes |
|----------|----------|-------|
| `BOT_TOKEN` | ✅ | From BotFather |
| `GOOGLE_SHEET_ID` | ✅ | From the sheet's URL |
| `GOOGLE_CREDENTIALS_JSON` | ✅ | Service-account JSON key |
| `ADMIN_USER_IDS` | ✅ | Comma-separated Telegram user IDs allowed to use `/reset`, `/reload`, `/summary` |
| `WEBAPP_URL` | for Mini App | This service's public `https://` address (Railway → Settings → Networking → Generate Domain). Leave blank to turn the Mini App off |
| `WEBAPP_LINK` | optional | `t.me/<bot>/<app>` link from BotFather's `/newapp`, so group chats get an "Open Checklist App" button too |
| `SUMMARY_CHAT_IDS` | optional | Chat IDs that get the all-teams progress at `MIDDAY_HOUR` (default 12) SGT |
| `THEME` | optional | `auto` (default), `christmas` or `off` |
| `RESET_HOUR` / `RESET_MINUTE` | optional | Daily reset time, SGT (default 03:00) |
| `SHEET_TAB_NAME`, `WEEKEND_SHEET_TAB_NAME`, `COL_*` | optional | See `.env.example` |

Railway sets `PORT` itself; the Mini App listens on it.

### Turning on the Mini App

1. Railway → the service → **Settings → Networking → Generate Domain**.
2. Set `WEBAPP_URL` to that address (e.g. `https://zone-bm.up.railway.app`) and redeploy.
3. The bot adds a **Checklist** button beside the message box in private chats, and an **Open Checklist App** button to the main menu.
4. Optional, for group chats: in BotFather run `/newapp`, give it the same URL, and set `WEBAPP_LINK` to the `t.me/...` link it gives you.

---

## Commands

| Command | Who | What |
|---------|-----|------|
| `/start` | All | Pick Weekday/Weekend (first person each day) and your team |
| `/checklist` | All | Today's checklist |
| `/progress` | All | Your team's progress |
| `/summary` | Admin | All teams' progress |
| `/reload` | Admin | Re-read the sheet; today's ticks are kept |
| `/reset` | Admin | Clear all ticks, re-read the sheet and ask Weekday/Weekend again |

---

## Local development

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # fill in your values
python bot.py
```

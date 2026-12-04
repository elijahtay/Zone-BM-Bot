import os
import re
import sys
import json
import asyncio
import logging
import time as time_module
from datetime import datetime, timezone, timedelta, time

import gspread
from dotenv import load_dotenv
from google.oauth2.service_account import Credentials
from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto,
    BotCommand, WebAppInfo, MenuButtonWebApp,
)
from telegram.error import BadRequest, NetworkError
from telegram.helpers import escape_markdown
from telegram.ext import ApplicationBuilder, Application, CommandHandler, CallbackQueryHandler, ContextTypes

load_dotenv()
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logging.getLogger("httpx").setLevel(logging.WARNING)   # don't log every Telegram request (the URL holds the bot token)
logger = logging.getLogger(__name__)

# ── Config ────────────────────────────────────────────────────────────────────
BOT_TOKEN               = os.environ["BOT_TOKEN"]
GOOGLE_SHEET_ID         = os.environ["GOOGLE_SHEET_ID"]
GOOGLE_CREDENTIALS_JSON = os.environ["GOOGLE_CREDENTIALS_JSON"]
SHEET_TAB_NAME          = os.environ.get("SHEET_TAB_NAME", "Tasks")
WEEKEND_SHEET_TAB_NAME  = os.environ.get("WEEKEND_SHEET_TAB_NAME", "Weekend")
COL_TASK                = os.environ.get("COL_TASK", "Task")
COL_CATEGORY            = os.environ.get("COL_CATEGORY", "Category")
COL_INSTRUCTIONS        = os.environ.get("COL_INSTRUCTIONS", "Task Description")
COL_EQUIPMENT           = os.environ.get("COL_EQUIPMENT", "Equipment")
COL_LOCATION            = os.environ.get("COL_LOCATION", "Area")
COL_PHOTO               = os.environ.get("COL_PHOTO", "Photo")
ADMIN_USER_IDS          = {int(x) for x in os.environ.get("ADMIN_USER_IDS", "").replace(" ", "").split(",") if x.lstrip("-").isdigit()}
RESET_HOUR              = int(os.environ.get("RESET_HOUR", "3"))
RESET_MINUTE            = int(os.environ.get("RESET_MINUTE", "0"))
TASKS_PER_PAGE          = 8
SGT                     = timezone(timedelta(hours=8))
WEEKEND_ID_OFFSET       = 100_000  # keeps weekend-tab task IDs from colliding with daily-tab task IDs

# Midday progress post: chat IDs (comma-separated) that get an all-teams summary at MIDDAY_HOUR SGT.
# Leave SUMMARY_CHAT_IDS unset to turn it off.
SUMMARY_CHAT_IDS        = [x for x in os.environ.get("SUMMARY_CHAT_IDS", "").replace(" ", "").split(",") if x.lstrip("-").isdigit()]
MIDDAY_HOUR             = int(os.environ.get("MIDDAY_HOUR", "12"))

# Seasonal look: "auto" (Christmas from 1 Dec to 6 Jan), "christmas" (always) or "off".
THEME                   = os.environ.get("THEME", "auto").strip().lower()

# Google Sheets sometimes answers 503 for a minute: retry instead of starting with no tasks.
STARTUP_RETRIES         = int(os.environ.get("STARTUP_RETRIES", "6"))
RETRY_WAITS             = [5, 10, 20, 30, 30, 30]   # seconds between attempts (~2 min in total)


def with_https(value: str) -> str:
    """Accept addresses pasted without a scheme (BotFather shows links as 't.me/...').
    Adds https:// when no scheme is given; an explicit http:// is left alone (and so stays refused)."""
    value = (value or "").strip().strip('"').strip("'").strip()
    if value and "://" not in value:
        value = "https://" + value.lstrip("/")
    return value

# Checklist Mini App. WEBAPP_URL = this service's public https address (Railway → Settings → Networking).
# Leave it unset to turn the Mini App off. WEBAPP_LINK (optional) = the t.me/<bot>/<app> link from
# BotFather's /newapp, used for the button in group chats (Telegram only allows Mini App buttons in private chats).
WEBAPP_URL  = with_https(os.environ.get("WEBAPP_URL", "")).rstrip("/")
WEBAPP_LINK = with_https(os.environ.get("WEBAPP_LINK", ""))
if WEBAPP_LINK.startswith("https://telegram.me/"):
    WEBAPP_LINK = "https://t.me/" + WEBAPP_LINK[len("https://telegram.me/"):]
WEBAPP_PORT = int(os.environ.get("PORT", "8080"))


def webapp_on() -> bool:
    return WEBAPP_URL.startswith("https://")

# ── Team → Areas mapping ──────────────────────────────────────────────────────
# Location values must match exactly what's in your Google Sheet's Area column (COL_LOCATION)
TEAM_AREAS = {
    "Atrium":                 ["Atrium"],
    "Keyboard Male Toilets":  ["Atrium - Keyboard Male Toilet"],
    "Drums Male Toilet":      ["Atrium - Drums Male Toilet"],
    "Keyboard Female Toilet": ["Atrium - Keyboard Female Toilet"],
    "Drums Female Toilet":    ["Atrium - Drums Female Toilet"],
    "Audi":                   ["Auditorium"],
    "Lift Lobby":             ["Lift Lobby & Concept Walkway"],
    "Hub":                    ["Hub"],
}

TEAM_NAMES = list(TEAM_AREAS.keys())

# Teams that get an extra reminder when they join
TEAM_NOTICES = {
    "Keyboard Female Toilet": "Please note not to wet wash the nursing room areas in the female toilets 🙂",
    "Drums Female Toilet":    "Please note not to wet wash the nursing room areas in the female toilets 🙂",
}

# ── Text helpers (Telegram "Markdown" v1) ─────────────────────────────────────
def md(value) -> str:
    """Text from the sheet or users, placed OUTSIDE *bold* / _italic_: escape _ * ` [."""
    return escape_markdown(str(value), version=1)

def md_bold(value) -> str:
    """Text placed INSIDE *bold*. Telegram ignores escapes there, so swap out the closing '*'."""
    return str(value).replace("*", "∗")

def md_italic(value) -> str:
    """Text placed INSIDE _italic_. Telegram ignores escapes there, so swap out the closing '_'."""
    return str(value).replace("_", "ˍ")


def festive(now=None) -> bool:
    if THEME == "christmas": return True
    if THEME != "auto":      return False
    now = now or datetime.now(SGT)
    return now.month == 12 or (now.month == 1 and now.day <= 6)

def season_line(now=None) -> str:
    """A short seasonal greeting (plain text), or "" outside the season."""
    now = now or datetime.now(SGT)
    if not festive(now): return ""
    m, d = now.month, now.day
    if m == 12 and d in (24, 25):        return "🎅 Merry Christmas! Thank you for serving today."
    if (m == 12 and d == 31) or m == 1:  return "🎆 Happy New Year! Thank you for serving today."
    if m == 12 and d < 24:               return f"🎄 {25 - d} days to Christmas. Thank you for serving!"
    return "✨ Season's greetings! Thank you for serving today."

def progress_bar(pct: int, width: int = 10) -> str:
    filled = int(width * pct / 100)
    return "█" * filled + "░" * (width - filled)

# ── In-memory store ───────────────────────────────────────────────────────────
# _progress[team][task_id] = name of whoever ticked it. A task is done when it has an entry.
_progress: dict[str, dict[int, str]] = {team: {} for team in TEAM_NAMES}
_user_teams: dict[int, str] = {}
_tasks_cache: list[dict] = []
_weekend_tasks_cache: list[dict] = []
_weekend_mode: bool | None = None  # None = not decided yet today; asked once at /start

def set_user_team(user_id: int, team: str): _user_teams[user_id] = team
def get_user_team(user_id: int): return _user_teams.get(user_id)

def is_done(team: str, task_id: int) -> bool:
    return task_id in _progress.get(team, {})

def done_by(team: str, task_id: int) -> str | None:
    return _progress.get(team, {}).get(task_id)

def set_task_done(team: str, task_id: int, done: bool, name: str = "") -> bool:
    team_progress = _progress.setdefault(team, {})
    if done:
        team_progress.setdefault(task_id, name or "Someone")
    else:
        team_progress.pop(task_id, None)
    return done

def toggle_task(team: str, task_id: int, name: str = "") -> bool:
    return set_task_done(team, task_id, not is_done(team, task_id), name)

def weekend_mode_decided() -> bool:
    return _weekend_mode is not None

def weekend_mode_enabled() -> bool:
    return bool(_weekend_mode)

def set_weekend_mode(enabled: bool):
    global _weekend_mode
    _weekend_mode = enabled
    logger.info(f"Weekend mode set to {enabled}.")

def clear_weekend_mode():
    """Un-decide weekend mode, so the next /start asks again."""
    global _weekend_mode
    _weekend_mode = None

def get_all_tasks_for_today() -> list[dict]:
    """Only the Weekend tab's tasks when Weekend Reset mode is on; otherwise only the daily Tasks tab."""
    if weekend_mode_enabled():
        return list(fetch_weekend_tasks())
    return list(fetch_tasks())

def find_task_by_id(task_id: int) -> dict | None:
    return next((t for t in get_all_tasks_for_today() if t["id"] == task_id), None)

def get_team_tasks(team: str) -> list[dict]:
    """Return only today's tasks whose Location matches the team's assigned areas."""
    areas = TEAM_AREAS.get(team, [])
    return [t for t in get_all_tasks_for_today() if t["location"] in areas]

def get_team_progress(team: str) -> dict:
    tasks = get_team_tasks(team)
    total = len(tasks)
    done  = sum(1 for t in tasks if is_done(team, t["id"]))
    return {"done": done, "total": total, "pct": int(done / total * 100) if total else 0}

def get_all_progress() -> dict:
    return {team: get_team_progress(team) for team in TEAM_NAMES}

def reset_all_progress():
    for team in _progress: _progress[team] = {}
    logger.info("All progress reset.")

# ── Google Sheets ─────────────────────────────────────────────────────────────
_DRIVE_FILE_RE = re.compile(r"drive\.google\.com/file/d/([a-zA-Z0-9_-]+)")
_DRIVE_OPEN_RE = re.compile(r"drive\.google\.com/open\?id=([a-zA-Z0-9_-]+)")

def normalize_photo_url(url: str) -> str:
    """Convert a Google Drive 'share' link into a direct-image URL Telegram can actually fetch.
    Plain image URLs (Imgur, Google Photos direct links, etc.) pass through unchanged.

    Uses Drive's thumbnail endpoint rather than uc?export=view — the latter often serves an
    HTML interstitial page instead of raw image bytes (Telegram then fails with
    'Failed to get http url content'), while /thumbnail reliably returns an actual image."""
    url = (url or "").strip()
    if not url:
        return ""
    m = _DRIVE_FILE_RE.search(url) or _DRIVE_OPEN_RE.search(url)
    if m:
        return f"https://drive.google.com/thumbnail?id={m.group(1)}&sz=w1000"
    return url


def sanitize_private_key(creds_dict: dict) -> dict:
    """Undo the usual ways a private key gets mangled when pasted into Railway Variables."""
    if "private_key" in creds_dict:
        key = creds_dict["private_key"].strip('"').strip("'").replace("\\n", "\n")
        creds_dict["private_key"] = key.replace("\r\n", "\n").replace("\r", "\n")
    return creds_dict


_gspread_client = None

def sheets_client():
    """One authorised gspread client, made on first use."""
    global _gspread_client
    if _gspread_client is None:
        try:
            creds_dict = sanitize_private_key(json.loads(GOOGLE_CREDENTIALS_JSON))
            creds = Credentials.from_service_account_info(creds_dict, scopes=[
                "https://www.googleapis.com/auth/spreadsheets.readonly",
                "https://www.googleapis.com/auth/drive.readonly",
            ])
        except Exception as e:
            # Bad credentials won't fix themselves; say so plainly (never print the key itself).
            raise RuntimeError(f"GOOGLE_CREDENTIALS_JSON is not valid service-account JSON ({type(e).__name__}). "
                               "Fix it in Railway → Variables.") from None
        _gspread_client = gspread.authorize(creds)
    return _gspread_client


def _fetch_tasks_from_tab(tab_name: str, id_offset: int = 0) -> list[dict]:
    """Read one worksheet tab and return it as a list of task dicts."""
    sheet   = sheets_client().open_by_key(GOOGLE_SHEET_ID).worksheet(tab_name)
    records = sheet.get_all_records()
    logger.info(f"[SHEETS] Got {len(records)} rows from '{tab_name}'.")
    tasks = []
    for i, row in enumerate(records):
        task = {
            "id":           id_offset + i,
            "task":         str(row.get(COL_TASK, "")).strip(),
            "category":     str(row.get(COL_CATEGORY, "")).strip(),
            "instructions": str(row.get(COL_INSTRUCTIONS, "")).strip(),
            "equipment":    str(row.get(COL_EQUIPMENT, "")).strip(),
            "location":     str(row.get(COL_LOCATION, "")).strip(),
            "photo_url":    normalize_photo_url(str(row.get(COL_PHOTO, ""))),
        }
        if task["task"]:
            tasks.append(task)
    return tasks


def fetch_tasks(force: bool = False) -> list[dict]:
    global _tasks_cache
    if _tasks_cache and not force:
        return _tasks_cache
    try:
        tasks = _fetch_tasks_from_tab(SHEET_TAB_NAME)
        _tasks_cache = tasks
        logger.info(f"[SHEETS] Cached {len(tasks)} tasks.")
        return tasks
    except Exception as e:
        logger.error(f"Sheet fetch error: {e}")
        return _tasks_cache


def fetch_weekend_tasks(force: bool = False) -> list[dict]:
    """Same as fetch_tasks(), but reads the weekend-only tab (e.g. 'Weekend')."""
    global _weekend_tasks_cache
    if _weekend_tasks_cache and not force:
        return _weekend_tasks_cache
    try:
        tasks = _fetch_tasks_from_tab(WEEKEND_SHEET_TAB_NAME, id_offset=WEEKEND_ID_OFFSET)
        _weekend_tasks_cache = tasks
        logger.info(f"[SHEETS] Cached {len(tasks)} weekend tasks.")
        return tasks
    except Exception as e:
        logger.error(f"Weekend sheet fetch error: {e}")
        return _weekend_tasks_cache


def _task_identity(t: dict) -> tuple:
    return (t["location"], t["category"], t["task"])

def reload_tasks_keep_progress() -> tuple[int, int, int]:
    """Re-read both tabs. Ticks are kept and moved to the same task (matched by area, category and name)
    even if rows were added or moved. Returns (daily count, weekend count, ticks dropped)."""
    global _tasks_cache, _weekend_tasks_cache
    old = {t["id"]: _task_identity(t) for t in _tasks_cache + _weekend_tasks_cache}
    daily   = _fetch_tasks_from_tab(SHEET_TAB_NAME)
    try:
        weekend = _fetch_tasks_from_tab(WEEKEND_SHEET_TAB_NAME, id_offset=WEEKEND_ID_OFFSET)
    except gspread.WorksheetNotFound:
        weekend = []
    new_ids = {}
    for t in daily + weekend:
        new_ids.setdefault(_task_identity(t), []).append(t["id"])
    dropped = 0
    for team, ticks in _progress.items():
        moved, used = {}, set()
        for task_id, name in ticks.items():
            ident = old.get(task_id)
            same_tab = [i for i in new_ids.get(ident, []) if (i >= WEEKEND_ID_OFFSET) == (task_id >= WEEKEND_ID_OFFSET)]
            target = next((i for i in same_tab if i not in used), None)
            if target is None:
                dropped += 1
                continue
            used.add(target)
            moved[target] = name
        _progress[team] = moved
    _tasks_cache, _weekend_tasks_cache = daily, weekend
    return len(daily), len(weekend), dropped


def preload_tasks_with_retry():
    """Load both tabs at startup, retrying while Google Sheets is briefly unavailable."""
    for n in range(1, STARTUP_RETRIES + 1):
        try:
            global _tasks_cache, _weekend_tasks_cache
            _tasks_cache = _fetch_tasks_from_tab(SHEET_TAB_NAME)
            try:
                _weekend_tasks_cache = _fetch_tasks_from_tab(WEEKEND_SHEET_TAB_NAME, id_offset=WEEKEND_ID_OFFSET)
            except gspread.WorksheetNotFound:
                logger.warning(f"[SHEETS] No '{WEEKEND_SHEET_TAB_NAME}' tab; Weekend Reset will show no tasks.")
            logger.info(f"[SHEETS] Loaded {len(_tasks_cache)} daily and {len(_weekend_tasks_cache)} weekend tasks.")
            return
        except RuntimeError as e:   # bad credentials: retrying won't help
            logger.error(str(e))
            return
        except Exception as e:
            if n == STARTUP_RETRIES:
                logger.error(f"[SHEETS] Couldn't load tasks after {n} attempts; will try again on first use: {e}")
                return
            wait = RETRY_WAITS[min(n - 1, len(RETRY_WAITS) - 1)]
            logger.warning(f"[SHEETS] Load failed (attempt {n}/{STARTUP_RETRIES}), retrying in {wait}s: {e}")
            time_module.sleep(wait)

# ── Keyboards ─────────────────────────────────────────────────────────────────
def app_button() -> InlineKeyboardButton | None:
    """'Open Checklist App' button, or None when the Mini App is off."""
    if not webapp_on():
        return None
    return InlineKeyboardButton("✨ Open Checklist App", web_app=WebAppInfo(url=WEBAPP_URL))

def team_selection_keyboard(current_team: str = None) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(f"👥 {team}", callback_data=f"team_{team}")] for team in TEAM_NAMES]
    if current_team:
        rows.append([InlineKeyboardButton("⬅️ Back", callback_data="main_menu")])
    return InlineKeyboardMarkup(rows)

def main_menu_keyboard(chat_type: str = "private") -> InlineKeyboardMarkup:
    rows = []
    # Telegram only allows Mini App (web_app) buttons in private chats; groups get the t.me link instead.
    if chat_type == "private" and app_button():
        rows.append([app_button()])
    elif WEBAPP_LINK.startswith("https://"):
        rows.append([InlineKeyboardButton("✨ Open Checklist App", url=WEBAPP_LINK)])
    rows += [
        [InlineKeyboardButton("📋 View Checklist",      callback_data="view_checklist")],
        [InlineKeyboardButton("📊 My Team's Progress",  callback_data="progress")],
        [InlineKeyboardButton("🔄 Change Team",         callback_data="change_team")],
    ]
    return InlineKeyboardMarkup(rows)

def checklist_keyboard(page_tasks, team, page, total_tasks, end) -> InlineKeyboardMarkup:
    rows = []
    for t in page_tasks:
        icon  = "✅" if is_done(team, t["id"]) else "⬜"
        rows.append([InlineKeyboardButton(f"{icon} {t['task']}", callback_data=f"task_{t['id']}")])
    nav = []
    if page > 0:          nav.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"page_{page-1}"))
    if end < total_tasks: nav.append(InlineKeyboardButton("Next ➡️", callback_data=f"page_{page+1}"))
    if nav: rows.append(nav)
    rows.append([
        InlineKeyboardButton("📊 Progress",  callback_data="progress"),
        InlineKeyboardButton("🏠 Main Menu", callback_data="main_menu"),
    ])
    return InlineKeyboardMarkup(rows)

def task_keyboard(task_id: int, done: bool) -> InlineKeyboardMarkup:
    toggle_label = "✅ Mark as Done" if not done else "↩️ Mark as Not Done"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(toggle_label,               callback_data=f"toggle_{task_id}")],
        [InlineKeyboardButton("⬅️ Back to Checklist",     callback_data="back_checklist")],
        [InlineKeyboardButton("🏠 Main Menu",              callback_data="main_menu")],
    ])

def progress_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📋 Back to Checklist", callback_data="view_checklist")],
        [InlineKeyboardButton("🏠 Main Menu",          callback_data="main_menu")],
    ])

# ── Helpers ───────────────────────────────────────────────────────────────────
def chat_type_of(update: Update) -> str:
    return update.effective_chat.type if update.effective_chat else "private"

def areas_text_of(team: str) -> str:
    return "\n".join(f"  • {md(a)}" for a in TEAM_AREAS.get(team, []))

def task_detail_text(task: dict, team: str) -> str:
    by    = done_by(team, task["id"])
    lines = [f"*{md_bold(task['task'])}*\n"]
    if task["category"]:     lines.append(f"🏷️ *Category:* {md(task['category'])}")
    if task["location"]:     lines.append(f"📍 *Area:* {md(task['location'])}")
    lines.append(f"📌 *Status:* {'✅ Done by ' + md(by) if by else '⬜ Not Done'}")
    if task["instructions"]: lines.append(f"\n📖 *Instructions:*\n{md(task['instructions'])}")
    if task["equipment"]:    lines.append(f"\n🔧 *Equipment needed:*\n{md(task['equipment'])}")
    return "\n".join(lines)


async def safe_edit_text(query, context: ContextTypes.DEFAULT_TYPE, text: str,
                          parse_mode: str = "Markdown", reply_markup=None):
    """Like query.edit_message_text, but works even if the current message is a photo
    (e.g. a task-detail view with a photo guide) — Telegram can't edit a photo message's
    text directly, so in that case we delete it and send a fresh text message instead."""
    if query.message and query.message.photo:
        try:
            await query.message.delete()
        except BadRequest:
            pass
        await context.bot.send_message(
            chat_id=query.message.chat_id, text=text,
            parse_mode=parse_mode, reply_markup=reply_markup
        )
    else:
        await query.edit_message_text(text, parse_mode=parse_mode, reply_markup=reply_markup)


async def render_task_detail(query, context: ContextTypes.DEFAULT_TYPE, task: dict, team: str, keyboard):
    """Show a task's detail, with its photo guide if the sheet has one for this row.
    Falls back to plain text if there's no photo, or if Telegram can't fetch/display it
    (bad link, sharing not public, caption too long, etc.)."""
    text      = task_detail_text(task, team)
    photo_url = task.get("photo_url", "")

    if photo_url:
        try:
            if query.message and query.message.photo:
                await query.edit_message_media(
                    media=InputMediaPhoto(media=photo_url, caption=text, parse_mode="Markdown"),
                    reply_markup=keyboard,
                )
            else:
                # Send the photo first — only delete the old text message once we know
                # the photo message actually went through, so a failed send never loses
                # the user's current view.
                await context.bot.send_photo(
                    chat_id=query.message.chat_id, photo=photo_url, caption=text,
                    parse_mode="Markdown", reply_markup=keyboard
                )
                if query.message:
                    try:
                        await query.message.delete()
                    except BadRequest:
                        pass
            return
        except BadRequest as e:
            logger.error(f"[PHOTO] Couldn't show photo for task {task['id']} ({photo_url}): {e}")
            # Fall through and show it as plain text below instead of failing the whole request.

    await safe_edit_text(query, context, text, reply_markup=keyboard)

# ── Handlers ──────────────────────────────────────────────────────────────────
def weekend_toggle_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🗓️ Weekday Zone BM", callback_data="weekend_no")],
        [InlineKeyboardButton("🧹 Weekend Reset",   callback_data="weekend_yes")],
    ])


def season_prefix() -> str:
    line = season_line()
    return f"{md(line)}\n\n" if line else ""


async def show_team_selection(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user         = update.effective_user
    current_team = get_user_team(user.id)
    msg = (
        f"👋 Hi {md(user.first_name)}! Welcome to the *Zone BM Checklist Bot*.\n\n"
        + season_prefix()
        + (f"✅ You are currently in *{md_bold(current_team)}*.\n\n" if current_team else "")
        + "Select your team to get started:"
    )
    if update.message:
        await update.message.reply_text(msg, parse_mode="Markdown", reply_markup=team_selection_keyboard(current_team))
    else:
        await safe_edit_text(update.callback_query, context, msg, reply_markup=team_selection_keyboard(current_team))


async def start_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not weekend_mode_decided():
        msg = (
            ("🎄 " if festive() else "👋 ") + "*Welcome to the Zone BM Checklist Bot.*\n\n"
            + season_prefix()
            + "Which checklist is this?\n\n"
            "_This applies for everyone until an admin runs /reset._"
        )
        if update.message:
            await update.message.reply_text(msg, parse_mode="Markdown", reply_markup=weekend_toggle_keyboard())
        else:
            await safe_edit_text(update.callback_query, context, msg, reply_markup=weekend_toggle_keyboard())
        return
    await show_team_selection(update, context)


async def weekend_toggle_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    # Two people can be looking at the question at once: the first answer counts.
    if not weekend_mode_decided():
        set_weekend_mode(query.data == "weekend_yes")
    await show_team_selection(update, context)


def team_notice(team: str) -> str:
    notice = TEAM_NOTICES.get(team)
    return f"\n\n⚠️ *Important Reminder:*\n{md(notice)}" if notice else ""


async def select_team_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    team  = query.data.replace("team_", "", 1)
    if team not in TEAM_AREAS:
        await safe_edit_text(query, context, "⚠️ That team no longer exists. Please pick again.",
                             reply_markup=team_selection_keyboard())
        return
    set_user_team(update.effective_user.id, team)

    await safe_edit_text(
        query, context,
        f"✅ You've joined *{md_bold(team)}*!\n\n"
        f"📍 *Your assigned areas:*\n{areas_text_of(team)}"
        f"{team_notice(team)}\n\n"
        f"What would you like to do?",
        reply_markup=main_menu_keyboard(chat_type_of(update))
    )


async def main_menu_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user  = update.effective_user
    team  = get_user_team(user.id)

    if not team:
        await safe_edit_text(
            query, context,
            "⚠️ Please select a team first.",
            reply_markup=team_selection_keyboard()
        )
        return

    p = get_team_progress(team)
    await safe_edit_text(
        query, context,
        f"🏠 *Main Menu*\n\n"
        f"👥 Team: *{md_bold(team)}*\n"
        f"📍 Areas:\n{areas_text_of(team)}\n\n"
        f"📊 Progress today: {progress_bar(p['pct'])} {p['done']}/{p['total']}",
        reply_markup=main_menu_keyboard(chat_type_of(update))
    )


async def change_team_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query        = update.callback_query
    await query.answer()
    current_team = get_user_team(update.effective_user.id)
    await safe_edit_text(
        query, context,
        "🔄 *Change Team*\n\nSelect your new team:",
        reply_markup=team_selection_keyboard(current_team)
    )


async def render_checklist(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int = 0):
    query = update.callback_query
    user  = update.effective_user
    team  = get_user_team(user.id)

    if not team:
        msg = "⚠️ You haven't selected a team yet. Use /start to pick your team."
        if query: await safe_edit_text(query, context, msg)
        else:     await update.message.reply_text(msg)
        return

    tasks = get_team_tasks(team)
    if not tasks:
        msg = (
            f"⚠️ No tasks found for *{md_bold(team)}*.\n\n"
            f"Assigned areas: {md(', '.join(TEAM_AREAS.get(team, [])))}\n\n"
            f"_Check that the {md_italic(COL_LOCATION)} column in your sheet matches exactly._"
        )
        markup = InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Main Menu", callback_data="main_menu")]])
        if query: await safe_edit_text(query, context, msg, reply_markup=markup)
        else:     await update.message.reply_text(msg, parse_mode="Markdown", reply_markup=markup)
        return

    total      = len(tasks)
    page       = max(0, min(page, (total - 1) // TASKS_PER_PAGE))
    start      = page * TASKS_PER_PAGE
    end        = min(start + TASKS_PER_PAGE, total)
    page_tasks = tasks[start:end]
    p          = get_team_progress(team)
    areas      = ", ".join(TEAM_AREAS.get(team, []))

    weekend_note = "\n🧹 _Weekend Reset — showing Weekend tab tasks only_" if weekend_mode_enabled() else ""
    header = (
        f"📋 *{md_bold(team)} Checklist*\n"
        f"📍 _{md_italic(areas)}_"
        f"{weekend_note}\n"
        f"{progress_bar(p['pct'])} {p['done']}/{p['total']} done\n\n"
        f"Tap a task to view details & mark complete."
    )

    markup = checklist_keyboard(page_tasks, team, page, total, end)
    if query: await safe_edit_text(query, context, header, reply_markup=markup)
    else:     await update.message.reply_text(header, parse_mode="Markdown", reply_markup=markup)


async def checklist_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.callback_query: await update.callback_query.answer()
    page = context.user_data.get("page", 0) if context.user_data else 0
    if update.callback_query and update.callback_query.data in ("view_checklist", "back_checklist"):
        page = 0
    await render_checklist(update, context, page)


async def page_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    page = int(query.data.replace("page_", ""))
    if context.user_data is not None: context.user_data["page"] = page
    await render_checklist(update, context, page)


def team_owns_task(team: str, task: dict | None) -> bool:
    return bool(task) and task["location"] in TEAM_AREAS.get(team, [])


async def task_detail_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user  = update.effective_user
    team  = get_user_team(user.id)
    if not team:
        await safe_edit_text(query, context, "⚠️ Please select a team first using /start.")
        return

    task_id = int(query.data.replace("task_", ""))
    task    = find_task_by_id(task_id)
    if not task:
        await safe_edit_text(query, context, "⚠️ Task not found. The checklist may have changed; tap /checklist.")
        return

    await render_task_detail(
        query, context, task, team,
        task_keyboard(task_id, is_done(team, task_id))
    )


async def toggle_task_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user  = update.effective_user
    team  = get_user_team(user.id)
    if not team:
        await safe_edit_text(query, context, "⚠️ Please select a team first using /start.")
        return

    task_id = int(query.data.replace("toggle_", ""))
    task    = find_task_by_id(task_id)
    if not team_owns_task(team, task):
        await safe_edit_text(query, context, "⚠️ Task not found. The checklist may have changed; tap /checklist.")
        return
    new_state = toggle_task(team, task_id, user.first_name)

    await render_task_detail(
        query, context, task, team,
        task_keyboard(task_id, new_state)
    )


async def progress_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user  = update.effective_user
    team  = get_user_team(user.id)
    if query: await query.answer()

    if not team:
        msg = "⚠️ Please select a team first using /start."
    else:
        p         = get_team_progress(team)
        remaining = p["total"] - p["done"]
        undone    = [t["task"] for t in get_team_tasks(team) if not is_done(team, t["id"])]
        msg = (
            f"📊 *{md_bold(team)} — Today's Progress*\n\n"
            f"{progress_bar(p['pct'])} {p['pct']}%\n"
            f"✅ {p['done']} of {p['total']} tasks completed\n\n"
        )
        if remaining == 0:
            msg += "🎄 All tasks done! Thank you & Merry Christmas!" if festive() else "🎉 All tasks done! Great work today!"
        else:
            msg += f"🔲 *{remaining} remaining:*\n"
            msg += "\n".join(f"  • {md(t)}" for t in undone[:10])
            if len(undone) > 10:
                msg += f"\n  _...and {len(undone)-10} more_"

    if query: await safe_edit_text(query, context, msg, reply_markup=progress_keyboard())
    else:     await update.message.reply_text(msg, parse_mode="Markdown", reply_markup=progress_keyboard())


def is_admin(update: Update) -> bool:
    return update.effective_user is not None and update.effective_user.id in ADMIN_USER_IDS


async def reset_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        await update.message.reply_text("🚫 You don't have permission to use this command.")
        return
    reset_all_progress()
    await asyncio.to_thread(fetch_tasks, True)
    await asyncio.to_thread(fetch_weekend_tasks, True)
    clear_weekend_mode()
    await update.message.reply_text(
        "🔄 *Progress reset complete.*\nAll teams cleared and tasks refreshed from Google Sheets.\n"
        "You'll be asked to pick Weekday Zone BM or Weekend Reset again on the next /start.",
        parse_mode="Markdown"
    )


async def reload_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Re-read the Google Sheet without clearing anyone's ticks (unlike /reset)."""
    if not is_admin(update):
        await update.message.reply_text("🚫 You don't have permission to use this command.")
        return
    await update.message.reply_text("⏳ Reloading tasks from Google Sheets...")
    try:
        daily, weekend, dropped = await asyncio.to_thread(reload_tasks_keep_progress)
    except Exception as e:
        logger.error(f"Reload error: {e}")
        await update.message.reply_text("⚠️ Couldn't read the sheet, so the old tasks are still in use.")
        return
    lines = [f"✅ Reloaded {daily} daily and {weekend} weekend tasks. Today's ticks were kept."]
    if dropped:
        lines.append(f"➖ {dropped} tick(s) were dropped because their task is no longer in the sheet.")
    lines.append("Volunteers should reopen /checklist or the Checklist App to see the changes.")
    await update.message.reply_text("\n".join(lines))


def summary_text(title: str) -> str:
    lines = [f"{title}\n"]
    if weekend_mode_enabled():
        lines.append("🧹 _Weekend Reset_\n")
    for team, p in get_all_progress().items():
        lines.append(f"*{md_bold(team)}*\n{progress_bar(p['pct'])} {p['pct']}%  ({p['done']}/{p['total']})\n")
    return "\n".join(lines)


async def summary_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        await update.message.reply_text("🚫 You don't have permission to use this command.")
        return
    await update.message.reply_text(summary_text("📊 *All Teams — Progress Summary*"), parse_mode="Markdown")

# ── Mini App core (called by miniapp.py) ──────────────────────────────────────
class AppError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def _https_or_blank(url: str) -> str:
    return url if url.startswith("https://") else ""


def app_view(user: dict) -> dict:
    """Everything the Mini App shows for this person: their team's tasks for today, grouped by category."""
    now  = datetime.now(SGT)
    team = get_user_team(user["id"])
    view = {
        "date":    now.strftime("%a %d %b"),
        "festive": festive(now),
        "season":  season_line(now),
        "name":    user.get("first_name") or "Volunteer",
        "mode":    None if not weekend_mode_decided() else ("weekend" if weekend_mode_enabled() else "weekday"),
        "teams":   TEAM_NAMES,
        "team":    team,
    }
    if not team or not weekend_mode_decided():
        return view
    groups: dict[str, list] = {}
    for t in get_team_tasks(team):
        groups.setdefault(t["category"] or "Tasks", []).append({
            "id":           t["id"],
            "task":         t["task"],
            "instructions": t["instructions"],
            "equipment":    t["equipment"],
            "area":         t["location"],
            "photo":        _https_or_blank(t["photo_url"]),
            "done_by":      done_by(team, t["id"]),
        })
    view.update({
        "areas":  TEAM_AREAS.get(team, []),
        "notice": TEAM_NOTICES.get(team, ""),
        "groups": [{"name": name, "tasks": tasks} for name, tasks in groups.items()],
    })
    return view


async def app_state(user: dict) -> dict:
    # The first call after a restart may need to read the sheet: keep that off the event loop.
    if weekend_mode_decided():
        await asyncio.to_thread(get_all_tasks_for_today)
    return app_view(user)


async def app_set_mode(user: dict, weekend: bool) -> dict:
    if not weekend_mode_decided():   # the first answer counts, as in the chat
        set_weekend_mode(weekend)
    return await app_state(user)


async def app_set_team(user: dict, team: str) -> dict:
    if team not in TEAM_AREAS:
        raise AppError(400, "Unknown team.")
    set_user_team(user["id"], team)
    return await app_state(user)


def _app_team(user: dict) -> str:
    team = get_user_team(user["id"])
    if not team:
        raise AppError(409, "Please pick your team first.")
    if not weekend_mode_decided():
        raise AppError(409, "Today's checklist was reset. Please pick Weekday or Weekend again.")
    return team


async def app_tick(user: dict, task_id: int, done: bool) -> dict:
    team = _app_team(user)
    task = find_task_by_id(task_id)
    if not task:
        raise AppError(409, "The checklist was updated. Please reload.")
    if not team_owns_task(team, task):
        raise AppError(403, "That task belongs to another team.")
    set_task_done(team, task_id, done, user.get("first_name") or "Someone")
    return app_view(user)


async def app_tick_all(user: dict, group: str) -> dict:
    team  = _app_team(user)
    tasks = [t for t in get_team_tasks(team) if (t["category"] or "Tasks") == group]
    if not tasks:
        raise AppError(409, "The checklist was updated. Please reload.")
    for t in tasks:
        set_task_done(team, t["id"], True, user.get("first_name") or "Someone")
    return app_view(user)

# ── Scheduled jobs ────────────────────────────────────────────────────────────
async def daily_reset(context: ContextTypes.DEFAULT_TYPE):
    logger.info("Daily reset running...")
    reset_all_progress()
    await asyncio.to_thread(fetch_tasks, True)
    await asyncio.to_thread(fetch_weekend_tasks, True)
    clear_weekend_mode()
    logger.info("Daily reset complete.")


async def midday_update(context: ContextTypes.DEFAULT_TYPE):
    """All-teams progress to SUMMARY_CHAT_IDS, only on days someone has started the checklist."""
    if not SUMMARY_CHAT_IDS or not weekend_mode_decided():
        return
    title = "🎄 *MIDDAY UPDATE*" if festive() else "🕛 *MIDDAY UPDATE*"
    text  = summary_text(title) + ("\nGreat job so far, team! 🎁" if festive() else "\nGreat job so far, team! 💪")
    for chat_id in SUMMARY_CHAT_IDS:
        try:
            await context.bot.send_message(chat_id=int(chat_id), text=text, parse_mode="Markdown")
        except Exception as e:
            logger.error(f"Midday update to {chat_id} failed: {e}")

# ── Startup / shutdown ────────────────────────────────────────────────────────
async def post_init(application: Application):
    await application.bot.set_my_commands([
        BotCommand("start",     "👋 Pick your team"),
        BotCommand("checklist", "📋 Today's checklist"),
        BotCommand("progress",  "📊 Your team's progress"),
    ])
    await asyncio.to_thread(preload_tasks_with_retry)

    jq = application.job_queue
    jq.run_daily(daily_reset,   time=time(hour=RESET_HOUR, minute=RESET_MINUTE, tzinfo=SGT))
    jq.run_daily(midday_update, time=time(hour=MIDDAY_HOUR, minute=0, tzinfo=SGT))
    logger.info(f"Daily reset set for {RESET_HOUR:02d}:{RESET_MINUTE:02d} SGT"
                + (f"; midday update at {MIDDAY_HOUR:02d}:00 SGT." if SUMMARY_CHAT_IDS else "."))

    if webapp_on():
        import miniapp   # only needed when the Mini App is switched on
        application.bot_data["web_runner"] = await miniapp.start_server(sys.modules[__name__], BOT_TOKEN, WEBAPP_PORT)
        try:   # the button beside the message box in private chats opens the app
            await application.bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(text="Checklist", web_app=WebAppInfo(url=WEBAPP_URL)))
        except Exception as e:
            logger.warning(f"Could not set the Mini App menu button: {e}")
    elif WEBAPP_URL:
        logger.warning("WEBAPP_URL must start with https:// — the Mini App is off.")


async def post_shutdown(application: Application):
    runner = application.bot_data.get("web_runner")
    if runner:
        await runner.cleanup()


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    """Ignore harmless noise; log anything else without crashing the bot."""
    err = context.error
    if isinstance(err, BadRequest) and "Message is not modified" in str(err):
        return
    if isinstance(err, NetworkError):
        return
    logger.error(f"Unhandled error: {type(err).__name__}: {err}")
    if isinstance(update, Update) and update.callback_query:
        try:
            await update.callback_query.answer("⚠️ Something went wrong. Please try again.", show_alert=True)
        except Exception:
            pass


# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    app = ApplicationBuilder().token(BOT_TOKEN).post_init(post_init).post_shutdown(post_shutdown).build()

    app.add_handler(CommandHandler("start",     start_handler))
    app.add_handler(CommandHandler("checklist", checklist_handler))
    app.add_handler(CommandHandler("progress",  progress_handler))
    app.add_handler(CommandHandler("reset",     reset_handler))
    app.add_handler(CommandHandler("reload",    reload_handler))
    app.add_handler(CommandHandler("summary",   summary_handler))

    app.add_handler(CallbackQueryHandler(weekend_toggle_handler, pattern="^weekend_(yes|no)$"))
    app.add_handler(CallbackQueryHandler(select_team_handler,  pattern="^team_"))
    app.add_handler(CallbackQueryHandler(main_menu_handler,    pattern="^main_menu$"))
    app.add_handler(CallbackQueryHandler(change_team_handler,  pattern="^change_team$"))
    app.add_handler(CallbackQueryHandler(checklist_handler,    pattern="^view_checklist$"))
    app.add_handler(CallbackQueryHandler(checklist_handler,    pattern="^back_checklist$"))
    app.add_handler(CallbackQueryHandler(task_detail_handler,  pattern="^task_\\d+$"))
    app.add_handler(CallbackQueryHandler(toggle_task_handler,  pattern="^toggle_\\d+$"))
    app.add_handler(CallbackQueryHandler(progress_handler,     pattern="^progress$"))
    app.add_handler(CallbackQueryHandler(page_handler,         pattern="^page_\\d+$"))
    app.add_error_handler(error_handler)

    logger.info("Bot is running...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()

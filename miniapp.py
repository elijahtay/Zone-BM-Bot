"""
miniapp.py: the web server behind the Zone BM Checklist Mini App.

It only does HTTP and security. The checklist logic stays in bot.py and is passed in as `core`:
    core.app_state(user), core.app_set_mode(user, weekend), core.app_set_team(user, team),
    core.app_tick(user, task_id, done), core.app_tick_all(user, group)
Each raises core.AppError(status, message) for anything the user should see.

Every API request must carry Telegram's signed launch data ("initData") in the header
    Authorization: tma <initData>
We check its signature with the bot token, so nobody can call the API pretending to be a volunteer.
"""

import hashlib
import hmac
import json
import time
from pathlib import Path
from urllib.parse import parse_qsl

from aiohttp import web

STATIC_DIR = Path(__file__).parent / "webapp"
MAX_INIT_DATA_AGE = 24 * 60 * 60   # seconds; Telegram signs the data when the app is opened

# Telegram's script is the only outside script. Task photos come from the sheet (Google Drive etc.), so
# images may load from any https address. Telegram Web shows Mini Apps in an iframe.
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self' https://telegram.org; style-src 'self'; "
        "img-src 'self' data: https:; connect-src 'self'; base-uri 'none'; form-action 'none'; "
        "frame-ancestors https://web.telegram.org"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def validate_init_data(init_data: str, bot_token: str, now=None, max_age=MAX_INIT_DATA_AGE):
    """Return the Telegram user dict if init_data is genuinely signed for this bot and recent, else None.
    Follows https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app"""
    if not init_data or not bot_token or len(init_data) > 4096:
        return None
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
    except ValueError:
        return None
    data = dict(pairs)
    if len(data) != len(pairs):          # repeated keys: refuse rather than guess which one counts
        return None
    received_hash = data.pop("hash", "")
    if not received_hash:
        return None
    check_string = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received_hash):
        return None
    try:
        auth_date = int(data.get("auth_date", "0"))
        user = json.loads(data.get("user", ""))
        user_id = int(user["id"])
    except (ValueError, TypeError, KeyError):
        return None
    now = time.time() if now is None else now
    if auth_date <= 0 or now - auth_date > max_age or auth_date - now > 300:
        return None
    user["id"] = user_id
    if not isinstance(user.get("first_name"), str):
        user["first_name"] = ""
    user["first_name"] = user["first_name"][:64]
    return user


def create_app(core, bot_token: str) -> web.Application:
    @web.middleware
    async def headers_and_errors(request, handler):
        try:
            response = await handler(request)
        except core.AppError as e:
            response = web.json_response({"error": e.message}, status=e.status)
        except web.HTTPException as e:
            response = web.json_response({"error": e.reason}, status=e.status)
        except Exception as e:   # never leak internals to the page
            print(f"⚠️ Mini App error on {request.path}: {type(e).__name__}: {e}")
            response = web.json_response({"error": "Something went wrong. Please try again."}, status=500)
        response.headers.update(SECURITY_HEADERS)
        return response

    def user_of(request) -> dict:
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("tma "):
            raise core.AppError(401, "Please open the checklist from the bot in Telegram.")
        user = validate_init_data(auth[4:], bot_token)
        if not user:
            raise core.AppError(401, "This session has expired. Please close and reopen the checklist.")
        return user

    async def body_of(request, limit=8 * 1024) -> dict:
        if request.content_length is not None and request.content_length > limit:
            raise web.HTTPRequestEntityTooLarge(max_size=limit, actual_size=request.content_length)
        try:
            body = await request.json()
        except web.HTTPException:
            raise
        except Exception:
            raise core.AppError(400, "Bad request.")
        if not isinstance(body, dict):
            raise core.AppError(400, "Bad request.")
        return body

    def int_of(value, message) -> int:
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise core.AppError(400, message)
        return value

    def bool_of(value) -> bool:
        if not isinstance(value, bool):
            raise core.AppError(400, "Bad request.")
        return value

    def text_of(value, message, limit=200) -> str:
        if not isinstance(value, str) or not value or len(value) > limit:
            raise core.AppError(400, message)
        return value

    async def page(request):
        return web.FileResponse(STATIC_DIR / "index.html")

    async def health(request):
        return web.Response(text="ok")

    async def get_state(request):
        return web.json_response(await core.app_state(user_of(request)))

    async def post_mode(request):
        user = user_of(request)
        body = await body_of(request)
        return web.json_response(await core.app_set_mode(user, bool_of(body.get("weekend"))))

    async def post_team(request):
        user = user_of(request)
        body = await body_of(request)
        return web.json_response(await core.app_set_team(user, text_of(body.get("team"), "Unknown team.")))

    async def post_tick(request):
        user = user_of(request)
        body = await body_of(request)
        task_id = int_of(body.get("id"), "Unknown task.")
        return web.json_response(await core.app_tick(user, task_id, bool_of(body.get("done"))))

    async def post_tick_all(request):
        user = user_of(request)
        body = await body_of(request)
        return web.json_response(await core.app_tick_all(user, text_of(body.get("group"), "Unknown group.")))

    app = web.Application(middlewares=[headers_and_errors], client_max_size=64 * 1024)
    app.router.add_get("/", page)
    app.router.add_get("/healthz", health)
    app.router.add_static("/static/", STATIC_DIR, show_index=False, follow_symlinks=False)
    app.router.add_get("/api/state", get_state)
    app.router.add_post("/api/mode", post_mode)
    app.router.add_post("/api/team", post_team)
    app.router.add_post("/api/tick", post_tick)
    app.router.add_post("/api/tickall", post_tick_all)
    return app


async def start_server(core, bot_token: str, port: int) -> web.AppRunner:
    runner = web.AppRunner(create_app(core, bot_token), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", port).start()
    print(f"Mini App server listening on port {port}")
    return runner

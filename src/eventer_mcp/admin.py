"""Plain HTTP routes beside /mcp (HTTP mode only): /health and the admin endpoint.

Deliberately NOT MCP tools: no model may ever create users or see their tokens.

- GET  /health       -> {"status": "ok"} - no token, no database. For keep-alive pings
                        (Project 2 wakes the server with it) and the host's health check.
- POST /admin/users  -> create a user, return their token ONCE. Project 2 calls it for
                        each guest.
- POST /admin/users/{user_id}/forget
                     -> Project 2's /forget: the user leaves every event they're a guest
                        in and their token stops working (users.end_access, then
                        guests.leave_all).
                        200 {user_id, left: [{event_id, title, santa}]} - santa is
                        "redrawn" / "cleared" / null. Safe to repeat.
Both are protected by the X-Admin-Key header (EVENTER_ADMIN_KEY).

Status codes: 200 / 201 done · 400 bad body or name · 401 missing/wrong key ·
404 no such user, or no admin key configured (the endpoints are off - fail closed) ·
409 the user hosts an event (nothing changed). Every refusal is
{"error": <message>, "code": <admin_off | bad_admin_key | bad_body | bad_name |
unknown_user | hosts_event>}: programs read `code`, never the status alone.
The SDK leaves custom routes outside its bearer-token check; this key is the guard.
"""

import hmac
import logging

from anyio import to_thread
from mcp.server import MCPServer
from sqlalchemy import Engine
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from eventer_mcp import __version__
from eventer_mcp.db import session_scope
from eventer_mcp.errors import Conflict, InvalidInput, NotFound
from eventer_mcp.runtime import Runtime
from eventer_mcp.services.guests import leave_all
from eventer_mcp.services.users import create_user, end_access

logger = logging.getLogger(__name__)

ADMIN_HEADER = "X-Admin-Key"
# A key shorter than this could be guessed by trying many: refuse to start instead.
# Make one with: python -c "import secrets; print(secrets.token_urlsafe(32))"
ADMIN_KEY_MIN_LENGTH = 32
# Tokens must never sit in a cache between Project 2 and us.
NO_STORE = {"Cache-Control": "no-store"}


def check_admin_key(admin_key: str | None) -> None:
    """At startup: an admin key, if set, must be long enough. None = endpoint off."""
    if admin_key is not None and len(admin_key) < ADMIN_KEY_MIN_LENGTH:
        raise ValueError(
            f"EVENTER_ADMIN_KEY must be at least {ADMIN_KEY_MIN_LENGTH} characters. Make one with: "
            'python -c "import secrets; print(secrets.token_urlsafe(32))"'
        )


def _error(message: str, status: int, code: str) -> JSONResponse:
    """Every refusal: a message for people + a fixed `code` for programs (Project 2),
    because one status can mean different things (404: endpoint off OR unknown user)."""
    return JSONResponse({"error": message, "code": code}, status_code=status, headers=NO_STORE)


def _create(engine: Engine, name: str) -> dict[str, str]:
    """Blocking database work (runs in a worker thread)."""
    with session_scope(engine) as session:
        new = create_user(session, name)
        return {"user_id": new.user.id, "name": new.user.display_name, "token": new.token}


def _forget(engine: Engine, user_id: str) -> list[dict[str, str | None]]:
    """Blocking database work (runs in a worker thread), in TWO transactions: first the
    token dies (committed), then the user leaves their events. A crash between the two
    leaves a user without access who is still on guest lists: repeating the call
    finishes the job (both steps are safe to repeat)."""
    with session_scope(engine) as session:
        end_access(session, user_id)
    with session_scope(engine) as session:
        return [
            {"event_id": d.event_id, "title": d.title, "santa": d.santa_redraw}
            for d in leave_all(session, user_id)
        ]


def register_routes(server: MCPServer, runtime: Runtime) -> None:
    """Add /health and /admin/users to the HTTP server (call before building the app)."""

    @server.custom_route("/health", methods=["GET"], include_in_schema=False)
    async def health(request: Request) -> Response:  # noqa: ARG001 - Starlette passes it
        return JSONResponse({"status": "ok", "version": __version__})

    def refused(request: Request) -> Response | None:
        """The admin key check both admin routes start with (None = let it through)."""
        admin_key = runtime.settings.admin_key
        if admin_key is None:
            return _error("Not found.", 404, "admin_off")  # off: as if it didn't exist
        given = request.headers.get(ADMIN_HEADER, "")
        # compare_digest takes the same time wherever the first wrong character is, so
        # the response time doesn't hint how much of a guessed key was right.
        if not hmac.compare_digest(given.encode(), admin_key.encode()):
            return _error(f"Missing or wrong {ADMIN_HEADER} header.", 401, "bad_admin_key")
        return None

    @server.custom_route("/admin/users", methods=["POST"], include_in_schema=False)
    async def admin_create_user(request: Request) -> Response:
        if (refusal := refused(request)) is not None:
            return refusal

        try:
            body = await request.json()
        except ValueError:
            body = None
        name = body.get("name") if isinstance(body, dict) else None
        if not isinstance(name, str):
            return _error('Send JSON like {"name": "Dana"}.', 400, "bad_body")

        try:
            created = await to_thread.run_sync(_create, runtime.engine, name)
        except InvalidInput as error:  # empty or too long name
            return _error(str(error), 400, "bad_name")
        # Who was created, for the server log (Render's log view) - NEVER the token.
        logger.info("Admin created user %s (%r)", created["user_id"], created["name"])
        return JSONResponse(created, status_code=201, headers=NO_STORE)

    @server.custom_route("/admin/users/{user_id}/forget", methods=["POST"], include_in_schema=False)
    async def admin_forget_user(request: Request) -> Response:
        if (refusal := refused(request)) is not None:
            return refusal
        user_id = request.path_params["user_id"]
        try:
            left = await to_thread.run_sync(_forget, runtime.engine, user_id)
        except NotFound as error:
            return _error(str(error), 404, "unknown_user")
        except Conflict as error:  # hosts an event: nothing was changed
            return _error(str(error), 409, "hosts_event")
        # Who was forgotten and from how many events, for the server log - ids only.
        logger.info("Admin forgot user %s (left %d event(s))", user_id, len(left))
        return JSONResponse({"user_id": user_id, "left": left}, headers=NO_STORE)

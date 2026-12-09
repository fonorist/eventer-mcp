"""Plain HTTP routes beside /mcp (HTTP mode only): /health and the admin endpoint.

Deliberately NOT MCP tools: no model may ever create users or see their tokens.

- GET  /health       -> {"status": "ok"} - no token, no database. For keep-alive pings
                        (Project 2 wakes the server with it) and the host's health check.
- POST /admin/users  -> create a user, return their token ONCE. Project 2 calls it for
                        each guest. Protected by the X-Admin-Key header (EVENTER_ADMIN_KEY).

Status codes: 201 created · 400 bad body or name · 401 missing/wrong key ·
404 when no admin key is configured (the endpoint is off - fail closed).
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
from eventer_mcp.errors import InvalidInput
from eventer_mcp.runtime import Runtime
from eventer_mcp.services.users import create_user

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


def _error(message: str, status: int) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status, headers=NO_STORE)


def _create(engine: Engine, name: str) -> dict[str, str]:
    """Blocking database work (runs in a worker thread)."""
    with session_scope(engine) as session:
        new = create_user(session, name)
        return {"user_id": new.user.id, "name": new.user.display_name, "token": new.token}


def register_routes(server: MCPServer, runtime: Runtime) -> None:
    """Add /health and /admin/users to the HTTP server (call before building the app)."""

    @server.custom_route("/health", methods=["GET"], include_in_schema=False)
    async def health(request: Request) -> Response:  # noqa: ARG001 - Starlette passes it
        return JSONResponse({"status": "ok", "version": __version__})

    @server.custom_route("/admin/users", methods=["POST"], include_in_schema=False)
    async def admin_create_user(request: Request) -> Response:
        admin_key = runtime.settings.admin_key
        if admin_key is None:
            return _error("Not found.", 404)  # off: as if the endpoint didn't exist
        given = request.headers.get(ADMIN_HEADER, "")
        # compare_digest takes the same time wherever the first wrong character is, so
        # the response time doesn't hint how much of a guessed key was right.
        if not hmac.compare_digest(given.encode(), admin_key.encode()):
            return _error(f"Missing or wrong {ADMIN_HEADER} header.", 401)

        try:
            body = await request.json()
        except ValueError:
            body = None
        name = body.get("name") if isinstance(body, dict) else None
        if not isinstance(name, str):
            return _error('Send JSON like {"name": "Dana"}.', 400)

        try:
            created = await to_thread.run_sync(_create, runtime.engine, name)
        except InvalidInput as error:  # empty or too long name
            return _error(str(error), 400)
        # Who was created, for the server log (Render's log view) - NEVER the token.
        logger.info("Admin created user %s (%r)", created["user_id"], created["name"])
        return JSONResponse(created, status_code=201, headers=NO_STORE)

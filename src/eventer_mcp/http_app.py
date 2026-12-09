"""HTTP mode: the hosted server (Streamable HTTP), where every request carries a token.

How a request is checked (the SDK does the plumbing, we decide who you are):
  1. The client sends `Authorization: Bearer etk_...` (Project 2 sends each guest's token).
  2. The SDK's auth middleware calls our UserTokenVerifier.verify_token(token).
  3. We hash the token and look the user up - the same lookup as stdio's EVENTER_TOKEN.
     Unknown token (or the user is gone) -> None -> the SDK answers 401, the tools
     never run.
  4. Known -> AccessToken(client_id=user id). identity.current_user_id reads it back
     with get_access_token(). There is NO fallback to the local user "Me" here.

Stateless on purpose: each request stands alone (no server-side MCP session), so a
restart, a redeploy or Render waking the server from sleep loses nothing.

(Not called http.py: `uv run mcp dev` puts this folder on Python's path, and a local
http.py would hide the standard library's `http` module.)
"""

from anyio import to_thread
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AnyHttpUrl
from sqlalchemy import Engine
from starlette.applications import Starlette

from eventer_mcp import admin
from eventer_mcp.app import build_server
from eventer_mcp.config import Settings
from eventer_mcp.db import session_scope
from eventer_mcp.runtime import Runtime
from eventer_mcp.services.users import find_user_by_token

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


class UserTokenVerifier:
    """Bearer token -> our user (implements the SDK's TokenVerifier protocol)."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    async def verify_token(self, token: str) -> AccessToken | None:
        # The database calls are blocking: run them in a worker thread, so one slow
        # lookup doesn't stall every other request on the server's event loop.
        user_id = await to_thread.run_sync(self._user_id, token)
        if user_id is None:
            return None  # the SDK turns this into 401 Unauthorized
        return AccessToken(token=token, client_id=user_id, scopes=[])

    def _user_id(self, token: str) -> str | None:
        with session_scope(self._engine) as session:
            user = find_user_by_token(session, token)
            return None if user is None else user.id


def transport_security(settings: Settings) -> TransportSecuritySettings | None:
    """Which Host headers to accept (protection against DNS rebinding: a malicious web
    page making the browser talk to a server under another name).

    - EVENTER_ALLOWED_HOSTS set -> only those names.
    - listening on this computer only -> None: the SDK allows just localhost names.
    - listening beyond this computer with no list -> refuse to start (fail closed).
    """
    if settings.allowed_hosts:
        return TransportSecuritySettings(
            allowed_hosts=list(settings.allowed_hosts),
            allowed_origins=[f"https://{host}" for host in settings.allowed_hosts],
        )
    if settings.host in LOCAL_HOSTS:
        return None
    raise ValueError(
        f"HOST={settings.host} lets other machines connect: set EVENTER_ALLOWED_HOSTS to the "
        "public host name(s), e.g. EVENTER_ALLOWED_HOSTS=eventer-mcp.onrender.com"
    )


def check_settings(settings: Settings) -> None:
    """Every startup check of HTTP mode. cli.py runs it BEFORE touching the database, so a
    misconfigured server refuses to start without migrating anything. Raises ValueError
    with what to set."""
    admin.check_admin_key(settings.admin_key)
    transport_security(settings)  # a public HOST needs EVENTER_ALLOWED_HOSTS
    if settings.host not in LOCAL_HOSTS and not settings.database_url_given:
        # The silent-data-loss case: on Render (or any container) the fallback SQLite
        # file lives inside the container and is gone after every restart or redeploy.
        raise ValueError(
            f"HOST={settings.host} without DATABASE_URL would keep every user and event in a "
            "SQLite file inside this machine - lost when the container restarts. Set "
            "DATABASE_URL to the Postgres URL (e.g. Neon's). For a throwaway local container, "
            "name a SQLite file on purpose: DATABASE_URL=sqlite:////home/eventer/eventer.db"
        )


def build_http_app(runtime: Runtime) -> Starlette:
    """The ASGI app uvicorn serves: the MCP endpoint at /mcp (token required), plus
    /health and /admin/users (admin.py). Raises ValueError for unsafe settings."""
    settings = runtime.settings
    check_settings(settings)  # again, for callers that skip cli.py (tests)
    # issuer_url is required by the SDK, but it's only used for OAuth: we run no OAuth
    # server (tokens come from `eventer-mcp user create` or the admin endpoint), and with
    # resource_server_url=None no OAuth discovery pages are published - so its value
    # (e.g. http://0.0.0.0:10000 on Render) is never shown to anyone.
    auth = AuthSettings(
        issuer_url=AnyHttpUrl(f"http://{settings.host}:{settings.port}"),
        resource_server_url=None,
    )
    server = build_server(auth=auth, token_verifier=UserTokenVerifier(runtime.engine))
    admin.register_routes(server, runtime)
    return server.streamable_http_app(
        stateless_http=True,
        json_response=True,  # plain JSON replies: every request is one call and its answer
        transport_security=transport_security(settings),
        host=settings.host,
    )

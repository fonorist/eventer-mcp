"""HTTP-mode test helpers: the real app on the test database, reached in-process.

httpx's ASGI transport hands requests straight to the app (no port, no network), yet
they pass the same middleware as on the hosted server: auth, host check, stateless MCP.
Fixtures using these live in conftest.py (http_app, http_raw, http_connect).
"""

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import Engine
from starlette.applications import Starlette

from eventer_mcp import runtime
from eventer_mcp.config import Settings
from eventer_mcp.db import session_scope
from eventer_mcp.http_app import build_http_app
from eventer_mcp.services.users import create_user

BASE = "http://127.0.0.1:8000"
LIST_TOOLS = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
ADMIN_KEY = "test-admin-key-0123456789abcdefghij"  # 35 chars: long enough

Connect = Callable[[str], AbstractAsyncContextManager[Client]]


def build_app(
    engine: Engine, *, allowed_hosts: tuple[str, ...] = (), admin_key: str | None = ADMIN_KEY
) -> Starlette:
    """The HTTP app on the test database, with the runtime installed like the CLI does."""
    settings = Settings(
        database_url="sqlite://", token=None, admin_key=admin_key, allowed_hosts=allowed_hosts
    )
    rt = runtime.Runtime(settings=settings, transport="http", engine=engine)
    runtime.set_runtime(rt)
    return build_http_app(rt)


def client_for(app: Starlette, headers: dict[str, str] | None = None) -> httpx2.AsyncClient:
    """Plain HTTP requests to the app (to see status codes an MCP client would hide)."""
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url=BASE, headers=headers
    )


def mcp_client(app: Starlette, token: str) -> AbstractAsyncContextManager[Client]:
    """An MCP client that sends `token` as its bearer token."""
    http = client_for(app, {"Authorization": f"Bearer {token}"})
    return Client(streamable_http_client(f"{BASE}/mcp", http_client=http))


def new_token(engine: Engine, name: str) -> str:
    with session_scope(engine) as session:
        return create_user(session, name).token

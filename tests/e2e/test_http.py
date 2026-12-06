"""HTTP mode end to end: a real HTTP client against the app, as several users.

The app runs in-process (httpx's ASGI transport: no port, no network) but goes
through the same middleware as the hosted server - auth, host check, stateless MCP.
"""

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from pytest_check import check
from sqlalchemy import Engine
from sqlmodel import Session, func, select
from starlette.applications import Starlette

from eventer_mcp import runtime
from eventer_mcp.config import Settings
from eventer_mcp.db import session_scope
from eventer_mcp.http_app import build_http_app
from eventer_mcp.models import User
from eventer_mcp.services.users import create_user

pytestmark = pytest.mark.anyio

BASE = "http://127.0.0.1:8000"
LIST_TOOLS = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}

Connect = Callable[[str], AbstractAsyncContextManager[Client]]


def _app(engine: Engine, allowed_hosts: tuple[str, ...] = ()) -> Starlette:
    """The HTTP app on the test database, with the runtime installed like the CLI does."""
    settings = Settings(
        database_url="sqlite://", token=None, admin_key=None, allowed_hosts=allowed_hosts
    )
    rt = runtime.Runtime(
        settings=settings,
        transport="http",
        engine=engine,
    )
    runtime.set_runtime(rt)
    return build_http_app(rt)


@pytest.fixture
async def app(engine: Engine) -> AsyncIterator[Starlette]:
    http_app = _app(engine)
    async with http_app.router.lifespan_context(http_app):  # starts the MCP session manager
        yield http_app


@pytest.fixture
def raw(app: Starlette) -> httpx2.AsyncClient:
    """Plain HTTP requests (to see status codes the MCP client would hide)."""
    return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE)


@pytest.fixture
def connect(app: Starlette) -> Connect:
    """`async with connect(token) as client:` - an MCP client sending that bearer token."""

    def make(token: str) -> AbstractAsyncContextManager[Client]:
        http = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url=BASE,
            headers={"Authorization": f"Bearer {token}"},
        )
        return Client(streamable_http_client(f"{BASE}/mcp", http_client=http))

    return make


def _token(engine: Engine, name: str) -> str:
    with session_scope(engine) as session:
        return create_user(session, name).token


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer etk_not_a_real_token"}, {"Authorization": "Basic Zm9vOmJhcg=="}],
    ids=["no_token", "unknown_token", "not_bearer"],
)
async def test_requests_without_a_valid_token_get_401(
    raw: httpx2.AsyncClient, headers: dict[str, str]
) -> None:
    # Act
    response = await raw.post("/mcp", json=LIST_TOOLS, headers=headers)

    # Assert - refused before any tool runs
    assert response.status_code == 401


async def test_a_refused_request_never_becomes_the_local_user(
    raw: httpx2.AsyncClient, engine: Engine
) -> None:
    """stdio's fallback (no token -> local user "Me") must not exist over HTTP."""
    # Arrange
    await raw.post("/mcp", json=LIST_TOOLS)

    # Act
    with Session(engine) as session:
        users = session.exec(select(func.count()).select_from(User)).one()

    # Assert - nobody was created
    assert users == 0


async def test_two_tokens_act_as_two_users(engine: Engine, connect: Connect) -> None:
    # Arrange
    george, dana = _token(engine, "George"), _token(engine, "Dana")
    async with connect(george) as client:
        created = await client.call_tool("create_event", {"title": "NYE", "date": "2026-12-31"})
    event_id = (created.structured_content or {})["event"]["id"]

    # Act
    async with connect(george) as client:
        georges = await client.call_tool("list_my_events", {})
    async with connect(dana) as client:
        danas = await client.call_tool("list_my_events", {})
        peek = await client.call_tool("get_event", {"event_id": event_id})

    # Assert - same server, different people: Dana isn't in George's event
    with check:
        assert [e["id"] for e in (georges.structured_content or {})["events"]] == [event_id]
    with check:
        assert (danas.structured_content or {})["events"] == []
    with check:
        assert peek.is_error


async def test_unknown_host_names_are_refused(engine: Engine) -> None:
    """With EVENTER_ALLOWED_HOSTS set, a request naming any other Host is refused
    (DNS rebinding protection) - even with a valid token."""
    # Arrange
    token = _token(engine, "George")
    http_app = _app(engine, allowed_hosts=("eventer.example.com",))
    async with http_app.router.lifespan_context(http_app):
        client = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=http_app))
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}

        # Act
        wrong = await client.post("http://evil.example.net/mcp", json=LIST_TOOLS, headers=headers)
        right = await client.post(
            "http://eventer.example.com/mcp", json=LIST_TOOLS, headers=headers
        )

    # Assert
    with check:
        assert wrong.status_code == 421  # "Misdirected Request": not a name we serve
    with check:
        assert right.status_code == 200

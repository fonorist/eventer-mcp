"""HTTP mode end to end: a real HTTP client against the app, as several users.

The app runs in-process (httpx's ASGI transport: no port, no network) but goes
through the same middleware as the hosted server - auth, host check, stateless MCP.
"""

import httpx2
import pytest
from pytest_check import check
from sqlalchemy import Engine
from sqlmodel import Session, func, select

from eventer_mcp.models import User

from .http_harness import LIST_TOOLS, Connect, build_app, client_for, new_token

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer etk_not_a_real_token"}, {"Authorization": "Basic Zm9vOmJhcg=="}],
    ids=["no_token", "unknown_token", "not_bearer"],
)
async def test_requests_without_a_valid_token_get_401(
    http_raw: httpx2.AsyncClient, headers: dict[str, str]
) -> None:
    # Act
    response = await http_raw.post("/mcp", json=LIST_TOOLS, headers=headers)

    # Assert - refused before any tool runs
    assert response.status_code == 401


async def test_a_refused_request_never_becomes_the_local_user(
    http_raw: httpx2.AsyncClient, engine: Engine
) -> None:
    """stdio's fallback (no token -> local user "Me") must not exist over HTTP."""
    # Arrange
    await http_raw.post("/mcp", json=LIST_TOOLS)

    # Act
    with Session(engine) as session:
        users = session.exec(select(func.count()).select_from(User)).one()

    # Assert - nobody was created
    assert users == 0


async def test_two_tokens_act_as_two_users(engine: Engine, http_connect: Connect) -> None:
    # Arrange
    george, dana = new_token(engine, "George"), new_token(engine, "Dana")
    async with http_connect(george) as client:
        created = await client.call_tool("create_event", {"title": "NYE", "date": "2026-12-31"})
    event_id = (created.structured_content or {})["event"]["id"]

    # Act
    async with http_connect(george) as client:
        georges = await client.call_tool("list_my_events", {})
    async with http_connect(dana) as client:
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
    token = new_token(engine, "George")
    app = build_app(engine, allowed_hosts=("eventer.example.com",))
    async with app.router.lifespan_context(app):
        client = client_for(app)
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

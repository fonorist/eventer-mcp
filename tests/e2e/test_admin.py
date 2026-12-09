"""HTTP routes beside /mcp: /health and POST /admin/users (admin.py)."""

import logging

import httpx2
import pytest
from pytest_check import check
from sqlalchemy import Engine

from eventer_mcp.admin import ADMIN_HEADER, check_admin_key

from .http_harness import ADMIN_KEY, Connect, build_app, client_for

pytestmark = pytest.mark.anyio

DANA = {"name": "Dana"}


async def test_health_needs_no_token(http_raw: httpx2.AsyncClient) -> None:
    # Act
    response = await http_raw.get("/health")

    # Assert
    with check:
        assert response.status_code == 200
    with check:
        assert response.json()["status"] == "ok"


async def test_admin_creates_a_user_whose_token_works(
    http_raw: httpx2.AsyncClient, http_connect: Connect
) -> None:
    # Act
    response = await http_raw.post("/admin/users", json=DANA, headers={ADMIN_HEADER: ADMIN_KEY})

    # Assert - 201, the token is shown once (never cached) and really is Dana's
    created = response.json()
    async with http_connect(created["token"]) as client:
        events = await client.call_tool("list_my_events", {})
    with check:
        assert response.status_code == 201
    with check:
        assert (created["name"], created["user_id"][:4]) == ("Dana", "usr_")
    with check:
        assert response.headers["cache-control"] == "no-store"
    with check:
        assert not events.is_error


async def test_admin_logs_who_was_created_but_never_the_token(
    http_raw: httpx2.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    # Arrange
    caplog.set_level(logging.INFO, logger="eventer_mcp.admin")

    # Act
    response = await http_raw.post("/admin/users", json=DANA, headers={ADMIN_HEADER: ADMIN_KEY})

    # Assert
    created = response.json()
    with check:
        assert f"Admin created user {created['user_id']} ('Dana')" in caplog.text
    with check:
        assert created["token"] not in caplog.text


@pytest.mark.parametrize(
    "headers",
    [{}, {ADMIN_HEADER: "wrong"}, {ADMIN_HEADER: ADMIN_KEY + "x"}, {ADMIN_HEADER: ADMIN_KEY[:-1]}],
    ids=["no_key", "wrong_key", "key_plus_one", "key_minus_one"],
)
async def test_admin_refuses_a_missing_or_wrong_key(
    http_raw: httpx2.AsyncClient, headers: dict[str, str]
) -> None:
    # Act
    response = await http_raw.post("/admin/users", json=DANA, headers=headers)

    # Assert
    assert response.status_code == 401


async def test_a_bearer_token_is_not_an_admin_key(
    http_raw: httpx2.AsyncClient, http_connect: Connect
) -> None:
    """A guest's own token must not open the admin door."""
    # Arrange
    made = await http_raw.post("/admin/users", json=DANA, headers={ADMIN_HEADER: ADMIN_KEY})
    headers = {"Authorization": f"Bearer {made.json()['token']}"}

    # Act
    response = await http_raw.post("/admin/users", json={"name": "Eve"}, headers=headers)

    # Assert
    assert response.status_code == 401


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (b"not json", "Send JSON like"),
        (b'["Dana"]', "Send JSON like"),
        (b'{"name": 5}', "Send JSON like"),
        (b'{"name": "   "}', "can't be empty"),
    ],
    ids=["not_json", "a_list", "name_not_text", "blank_name"],
)
async def test_admin_says_what_is_wrong_with_the_body(
    http_raw: httpx2.AsyncClient, body: bytes, message: str
) -> None:
    # Act
    response = await http_raw.post(
        "/admin/users",
        content=body,
        headers={ADMIN_HEADER: ADMIN_KEY, "Content-Type": "application/json"},
    )

    # Assert
    with check:
        assert response.status_code == 400
    with check:
        assert message in response.json()["error"]


async def test_without_an_admin_key_the_endpoint_is_off(engine: Engine) -> None:
    # Arrange - EVENTER_ADMIN_KEY not set
    app = build_app(engine, admin_key=None)

    # Act - even a request that would carry "the" key gets nothing
    async with app.router.lifespan_context(app):
        response = await client_for(app).post(
            "/admin/users", json=DANA, headers={ADMIN_HEADER: ADMIN_KEY}
        )

    # Assert
    assert response.status_code == 404


def test_a_short_admin_key_is_refused_at_startup() -> None:
    # Act + Assert - 31 characters could be guessed: don't even start
    with pytest.raises(ValueError, match="at least 32 characters"):
        check_admin_key("x" * 31)

"""HTTP routes beside /mcp: /health, POST /admin/users and its /forget (admin.py)."""

import logging
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from pytest_check import check
from sqlalchemy import Engine

from eventer_mcp import admin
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
    assert (response.status_code, response.json()["code"]) == (401, "bad_admin_key")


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

    # Assert - and says so in a way a program can't mix up with "unknown user"
    assert (response.status_code, response.json()["code"]) == (404, "admin_off")


def test_a_short_admin_key_is_refused_at_startup() -> None:
    # Act + Assert - 31 characters could be guessed: don't even start
    with pytest.raises(ValueError, match="at least 32 characters"):
        check_admin_key("x" * 31)


# --- POST /admin/users/{user_id}/forget (task 6.7, Project 2's /forget) -------------

ADMIN = {ADMIN_HEADER: ADMIN_KEY}


async def _new_user(http_raw: httpx2.AsyncClient, name: str) -> dict[str, str]:
    response = await http_raw.post("/admin/users", json={"name": name}, headers=ADMIN)
    return response.json()


async def _party_with(
    http_raw: httpx2.AsyncClient, http_connect: Connect, guest_token: str
) -> tuple[dict[str, str], str]:
    """George's party with the guest joined: (George as created, event id)."""
    george = await _new_user(http_raw, "George")
    async with http_connect(george["token"]) as host:
        made = await host.call_tool("create_event", {"title": "Party", "date": "2026-12-31"})
        event_id = made.structured_content["event"]["id"]  # type: ignore[index]
        invite = await host.call_tool("create_invite", {"event_id": event_id})
    code = invite.structured_content["code"]  # type: ignore[index]
    async with http_connect(guest_token) as guest:
        joined = await guest.call_tool("join_event", {"invite_code": code})
    assert not joined.is_error
    return george, event_id


async def test_forget_takes_the_user_out_and_their_token_stops_working(
    http_raw: httpx2.AsyncClient, http_connect: Connect
) -> None:
    # Arrange
    dana = await _new_user(http_raw, "Dana")
    george, event_id = await _party_with(http_raw, http_connect, dana["token"])

    # Act
    response = await http_raw.post(f"/admin/users/{dana['user_id']}/forget", headers=ADMIN)

    # Assert - 200 with what she left; her token is refused; George no longer sees her
    after = await http_raw.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"Authorization": f"Bearer {dana['token']}", "Accept": "application/json"},
    )
    async with http_connect(george["token"]) as host:
        seen = await host.call_tool("list_guests", {"event_id": event_id})
    names = [g["display_name"] for g in seen.structured_content["guests"]]  # type: ignore[index]
    with check:
        assert response.status_code == 200
    with check:
        assert response.json() == {
            "user_id": dana["user_id"],
            "left": [{"event_id": event_id, "title": "Party", "santa": None}],
        }
    with check:
        assert response.headers["cache-control"] == "no-store"
    with check:
        assert after.status_code == 401
    with check:
        assert names == ["George"]


async def test_forget_twice_is_harmless(http_raw: httpx2.AsyncClient) -> None:
    # Arrange
    dana = await _new_user(http_raw, "Dana")
    await http_raw.post(f"/admin/users/{dana['user_id']}/forget", headers=ADMIN)

    # Act
    again = await http_raw.post(f"/admin/users/{dana['user_id']}/forget", headers=ADMIN)

    # Assert
    assert (again.status_code, again.json()["left"]) == (200, [])


async def test_forget_refuses_a_host_and_changes_nothing(
    http_raw: httpx2.AsyncClient, http_connect: Connect
) -> None:
    # Arrange - George hosts a party
    dana = await _new_user(http_raw, "Dana")
    george, event_id = await _party_with(http_raw, http_connect, dana["token"])

    # Act
    response = await http_raw.post(f"/admin/users/{george['user_id']}/forget", headers=ADMIN)

    # Assert - 409 naming the event; his token still works and Dana is still a guest
    async with http_connect(george["token"]) as host:
        seen = await host.call_tool("list_guests", {"event_id": event_id})
    names = [g["display_name"] for g in seen.structured_content["guests"]]  # type: ignore[index]
    with check:
        assert (response.status_code, response.json()["code"]) == (409, "hosts_event")
    with check:
        assert event_id in response.json()["error"]
    with check:
        assert names == ["George", "Dana"]


async def test_forget_an_unknown_user_is_404(http_raw: httpx2.AsyncClient) -> None:
    # Act
    response = await http_raw.post("/admin/users/usr_nobody/forget", headers=ADMIN)

    # Assert
    assert (response.status_code, response.json()["code"]) == (404, "unknown_user")


@pytest.mark.parametrize("headers", [{}, {ADMIN_HEADER: "wrong"}], ids=["no_key", "wrong_key"])
async def test_forget_needs_the_admin_key(
    http_raw: httpx2.AsyncClient, headers: dict[str, str]
) -> None:
    # Arrange
    dana = await _new_user(http_raw, "Dana")

    # Act
    response = await http_raw.post(f"/admin/users/{dana['user_id']}/forget", headers=headers)

    # Assert
    assert response.status_code == 401


async def test_forget_logs_the_id_only(
    http_raw: httpx2.AsyncClient, http_connect: Connect, caplog: pytest.LogCaptureFixture
) -> None:
    """Dana is in an event, so a name or a title slipping into the log would show."""
    # Arrange
    dana = await _new_user(http_raw, "Dana")
    await _party_with(http_raw, http_connect, dana["token"])
    caplog.set_level(logging.INFO, logger="eventer_mcp.admin")

    # Act
    await http_raw.post(f"/admin/users/{dana['user_id']}/forget", headers=ADMIN)

    # Assert - the id and the count; no token, no name, no event title
    forget_lines = [r.getMessage() for r in caplog.records if "forgot" in r.getMessage()]
    with check:
        assert forget_lines == [f"Admin forgot user {dana['user_id']} (left 1 event(s))"]
    with check:
        assert dana["token"] not in caplog.text


async def test_forget_reports_a_santa_redraw(
    http_raw: httpx2.AsyncClient, http_connect: Connect
) -> None:
    """Project 2 needs `santa: "redrawn"` to tell everyone to check their person again."""
    # Arrange - George, Dana, Alex and Maya drawn
    dana = await _new_user(http_raw, "Dana")
    george, event_id = await _party_with(http_raw, http_connect, dana["token"])
    async with http_connect(george["token"]) as host:
        invite = await host.call_tool("create_invite", {"event_id": event_id})
    code = invite.structured_content["code"]  # type: ignore[index]
    for name in ("Alex", "Maya"):
        other = await _new_user(http_raw, name)
        async with http_connect(other["token"]) as guest:
            await guest.call_tool("join_event", {"invite_code": code})
    async with http_connect(george["token"]) as host:
        await host.call_tool("santa_setup", {"event_id": event_id})
        drawn = await host.call_tool("santa_draw", {"event_id": event_id})
    assert not drawn.is_error

    # Act
    response = await http_raw.post(f"/admin/users/{dana['user_id']}/forget", headers=ADMIN)

    # Assert
    assert response.json()["left"] == [{"event_id": event_id, "title": "Party", "santa": "redrawn"}]


async def test_forget_kills_the_token_in_its_own_transaction_before_the_leaves(
    http_raw: httpx2.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of PR #9: no new request with the old token may start while the user is
    being taken out of events - so the token dies first, in a transaction of its own."""
    # Arrange - record which step ran in which session
    dana = await _new_user(http_raw, "Dana")
    steps: list[tuple[str, object]] = []

    def recording(name: str, real: Callable[..., Any]) -> Callable[..., Any]:
        def step(session: object, user_id: str) -> Any:
            steps.append((name, session))
            return real(session, user_id)

        return step

    monkeypatch.setattr(admin, "end_access", recording("end_access", admin.end_access))
    monkeypatch.setattr(admin, "leave_all", recording("leave_all", admin.leave_all))

    # Act
    await http_raw.post(f"/admin/users/{dana['user_id']}/forget", headers=ADMIN)

    # Assert - token first, then the leaves, in two different sessions (transactions)
    with check:
        assert [name for name, _ in steps] == ["end_access", "leave_all"]
    with check:
        assert steps[0][1] is not steps[1][1]

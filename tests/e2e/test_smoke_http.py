"""scripts/smoke_http.py (6.4's done-check), run against the real HTTP app in-process.
main() only adds a real network client; the same steps run against Docker / Render."""

import httpx2
import pytest
from pytest_check import check
from sqlalchemy import Engine
from sqlmodel import Session, select
from starlette.applications import Starlette

from eventer_mcp.models import Membership, User
from scripts import smoke_http
from scripts.smoke_http import SmokeFailed, run_smoke

from .http_harness import ADMIN_KEY, BASE, client_for

pytestmark = pytest.mark.anyio


async def _no_sleep(_seconds: float) -> None:
    return None


async def test_smoke_passes_against_the_real_app(http_app: Starlette, engine: Engine) -> None:
    # Arrange
    said: list[str] = []

    # Act
    await run_smoke(
        BASE, lambda headers: client_for(http_app, headers), ADMIN_KEY, stamp="t1", say=said.append
    )

    # Assert - every step reported, and two real users share one event
    with check:
        assert [line.split(" (")[0] for line in said] == [
            "ok  /health answers",
            "ok  a request without a token is refused",
            "ok  created users smoke-host-t1 and smoke-guest-t1",
            said[3],  # names the new event's id
            "ok  guest joined and claimed the item",
            "ok  the host's shopping list shows the guest bringing it",
        ]
    with Session(engine) as session:
        names = sorted(session.exec(select(User.display_name)).all())
        members = session.exec(select(Membership)).all()
    with check:
        assert names == ["smoke-guest-t1", "smoke-host-t1"]
    with check:
        assert len({m.event_id for m in members}) == 1 and len(members) == 2


async def test_smoke_fails_with_a_wrong_admin_key(http_app: Starlette) -> None:
    # Act + Assert - stops at user creation and says why
    with pytest.raises(SmokeFailed, match="POST /admin/users -> 401"):
        await run_smoke(
            BASE,
            lambda headers: client_for(http_app, headers),
            "wrong-key",
            stamp="t2",
            say=lambda _line: None,
        )


async def test_smoke_waits_for_a_server_that_is_still_starting(http_app: Starlette) -> None:
    """Connection refused at first (container starting, Render waking) -> keep trying."""
    # Arrange - the first two /health calls can't connect, then the real app answers
    attempts = 0
    real = httpx2.ASGITransport(app=http_app)

    async def flaky(request: httpx2.Request) -> httpx2.Response:
        nonlocal attempts
        if request.url.path == "/health":
            attempts += 1
            if attempts <= 2:
                raise httpx2.ConnectError("connection refused", request=request)
        return await real.handle_async_request(request)

    def make_http(headers: dict[str, str]) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.MockTransport(flaky), headers=headers)

    # Act
    await run_smoke(BASE, make_http, ADMIN_KEY, stamp="t3", say=lambda _l: None, sleep=_no_sleep)

    # Assert
    assert attempts == 3


async def test_smoke_gives_up_when_nothing_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange - nothing listens; no waiting in the test
    monkeypatch.setattr(smoke_http, "WAKE_UP_SECONDS", 0)

    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection refused", request=request)

    def make_http(headers: dict[str, str]) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.MockTransport(refuse), headers=headers)

    # Act + Assert
    with pytest.raises(SmokeFailed, match="didn't answer in 0s"):
        await run_smoke(BASE, make_http, ADMIN_KEY, stamp="t4", say=lambda _l: None)


@pytest.mark.parametrize(
    ("argv", "key"), [([], ADMIN_KEY), ([BASE], "")], ids=["no_url", "no_admin_key"]
)
async def test_main_explains_usage(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    key: str,
) -> None:
    # Arrange
    monkeypatch.setenv("EVENTER_ADMIN_KEY", key)

    # Act
    code = await smoke_http.main(argv)

    # Assert
    with check:
        assert code == 2
    with check:
        assert capsys.readouterr().out.startswith("Usage: EVENTER_ADMIN_KEY=<key>")

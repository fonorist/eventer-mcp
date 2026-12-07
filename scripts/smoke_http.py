"""Smoke test for a RUNNING server in HTTP mode: the local Docker container or the hosted URL.

It is task 6.4's done-check as a script: two users edit the same event through the URL.
  1. GET /health answers (waits up to 2 minutes: a sleeping Render service takes ~1 to wake).
  2. A request without a token is refused (401).
  3. Two throwaway users are created with the admin key (POST /admin/users).
  4. "Host" creates an event, an item and an invite; "guest" joins and claims the item.
  5. The host's shopping list shows the guest bringing it.

It leaves those two users and the event in the database (there's no "delete user"); their
names start with "smoke-" so they're easy to spot. The key and the tokens are never printed.

Usage (Git Bash, in the repo):
    EVENTER_ADMIN_KEY=<key> uv run python scripts/smoke_http.py http://localhost:8000
    EVENTER_ADMIN_KEY=<key> uv run python scripts/smoke_http.py https://<service>.onrender.com
Exit code: 0 passed, 1 a step failed, 2 usage error.
"""

import asyncio
import os
import sys
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

WAKE_UP_SECONDS = 120  # how long to keep trying /health before giving up
REQUEST_TIMEOUT_SECONDS = 90  # one request may wait for a waking server
LIST_TOOLS = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
ITEM = "Smoke wine"

# Makes an HTTP client that sends these headers (tests pass one that talks to the app
# in-process; main() passes a real one).
MakeHttp = Callable[[dict[str, str]], httpx2.AsyncClient]
Say = Callable[[str], None]


class SmokeFailed(Exception):
    """A step didn't do what it should. The message says which step and what came back."""


def _expect(ok: bool, message: str) -> None:
    if not ok:
        raise SmokeFailed(message)


async def _wait_for_health(
    http: httpx2.AsyncClient, base_url: str, sleep: Callable[[float], Awaitable[None]]
) -> httpx2.Response:
    """GET /health, retrying while the server can't be reached yet (container starting,
    Render waking up). Any answer - even an error status - ends the wait."""
    deadline = time.monotonic() + WAKE_UP_SECONDS
    while True:
        try:
            return await http.get(f"{base_url}/health")
        except httpx2.TransportError as error:  # refused / timed out: not up yet
            if time.monotonic() >= deadline:
                raise SmokeFailed(
                    f"{base_url} didn't answer in {WAKE_UP_SECONDS}s: {error!r}"
                ) from error
            await sleep(2)


async def _new_user(http: httpx2.AsyncClient, base_url: str, admin_key: str, name: str) -> str:
    """Create a user with the admin endpoint; returns their token."""
    response = await http.post(
        f"{base_url}/admin/users", json={"name": name}, headers={"X-Admin-Key": admin_key}
    )
    _expect(
        response.status_code == 201,
        f"POST /admin/users -> {response.status_code} {response.text[:200]} "
        "(401 = wrong EVENTER_ADMIN_KEY, 404 = the server has no admin key set)",
    )
    return response.json()["token"]


async def _call(client: Client, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    """Call a tool; a tool error stops the smoke test with the server's message."""
    result = await client.call_tool(tool, args)
    if result.is_error:
        text = " ".join(getattr(part, "text", "") for part in result.content)
        raise SmokeFailed(f"{tool} failed: {text}")
    return result.structured_content or {}


async def run_smoke(
    base_url: str,
    make_http: MakeHttp,
    admin_key: str,
    *,
    stamp: str,
    say: Say,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Run every step, reporting each with `say`. Raises SmokeFailed at the first
    failed step. `stamp` makes the names unique (e.g. the time)."""

    def connect(token: str) -> Client:
        """An MCP client acting as the user who owns `token`."""
        http = make_http({"Authorization": f"Bearer {token}"})
        return Client(streamable_http_client(f"{base_url}/mcp", http_client=http))

    # 1-3: plain HTTP
    async with make_http({}) as http:
        health = await _wait_for_health(http, base_url, sleep)
        _expect(health.status_code == 200, f"GET /health -> {health.status_code}")
        say(f"ok  /health answers (version {health.json().get('version')})")

        refused = await http.post(
            f"{base_url}/mcp",
            json=LIST_TOOLS,
            headers={"Accept": "application/json, text/event-stream"},
        )
        _expect(refused.status_code == 401, f"no token -> {refused.status_code}, expected 401")
        say("ok  a request without a token is refused (401)")

        host_name, guest_name = f"smoke-host-{stamp}", f"smoke-guest-{stamp}"
        host = await _new_user(http, base_url, admin_key, host_name)
        guest = await _new_user(http, base_url, admin_key, guest_name)
        say(f"ok  created users {host_name} and {guest_name}")

    # 4: two users, one event
    async with connect(host) as as_host:
        when = (date.today() + timedelta(days=30)).isoformat()
        created = await _call(
            as_host, "create_event", {"title": f"Smoke test {stamp}", "date": when}
        )
        event_id = created["event"]["id"]
        added = await _call(as_host, "add_item", {"event_id": event_id, "name": ITEM})
        invite = await _call(as_host, "create_invite", {"event_id": event_id, "max_uses": 1})
    say(f"ok  host created event {event_id} with an item and an invite")

    async with connect(guest) as as_guest:
        await _call(as_guest, "join_event", {"invite_code": invite["code"]})
        await _call(as_guest, "claim_item", {"item_id": added["item"]["id"]})
    say("ok  guest joined and claimed the item")

    # 5: the host sees the guest's change
    async with connect(host) as as_host:
        shopping = await _call(as_host, "shopping_list", {"event_id": event_id})
    by_person = {g["label"]: [line["name"] for line in g["lines"]] for g in shopping["groups"]}
    _expect(
        by_person.get(guest_name) == [ITEM],
        f"the host's shopping list doesn't show the guest bringing {ITEM!r}: {by_person}",
    )
    say("ok  the host's shopping list shows the guest bringing it")


async def main(argv: list[str]) -> int:
    admin_key = os.environ.get("EVENTER_ADMIN_KEY", "").strip()
    if len(argv) != 1 or not admin_key:
        print(
            "Usage: EVENTER_ADMIN_KEY=<key> uv run python scripts/smoke_http.py <server URL>\n"
            "  e.g. ... scripts/smoke_http.py http://localhost:8000"
        )
        return 2
    base_url = argv[0].rstrip("/")
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")

    def make_http(headers: dict[str, str]) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(headers=headers, timeout=REQUEST_TIMEOUT_SECONDS)

    print(f"Smoke test of {base_url}")
    try:
        await run_smoke(base_url, make_http, admin_key, stamp=stamp, say=print)
    except (SmokeFailed, httpx2.HTTPError) as error:
        print(f"FAILED: {error}")
        return 1
    print("PASSED: two users edited the same event through the URL")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))

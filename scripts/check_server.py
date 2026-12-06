"""Talk to the REAL eventer server the way Claude Desktop does, as a real user.

Why: MCP clients (the SDK, the MCP Inspector) start a server with only a few system
variables (PATH, HOME, ...) and drop the rest - including EVENTER_TOKEN. The server then
runs as the automatic local user "Me", who isn't in your events. This script passes the
token on explicitly, like Claude Desktop's config does. The token is never printed.

Usage (Git Bash, in the repo):
    EVENTER_TOKEN=<token> uv run python scripts/check_server.py            # first event
    EVENTER_TOKEN=<token> uv run python scripts/check_server.py evt_k3x9pa # that event

Prints: your events, the event_summary and shopping_list resources, the plan_event prompt.
"""

import asyncio
import os
import sys
from pathlib import Path
from typing import Any

from mcp import Client
from mcp.client.stdio import StdioServerParameters, get_default_environment

REPO = Path(__file__).resolve().parent.parent
# Passed on too when set: where the database is, and uv's own settings.
PASS_THROUGH = ("DATABASE_URL", "USERPROFILE", "HOME", "LOCALAPPDATA", "APPDATA")


def _text(result: Any) -> str:
    """The text parts of a tool result, resource or prompt."""
    parts = getattr(result, "content", None) or getattr(result, "contents", None) or []
    return "".join(getattr(p, "text", "") for p in parts)


async def main(event_id: str | None) -> int:
    token = os.environ.get("EVENTER_TOKEN", "").strip()
    if not token:
        print(
            "Set EVENTER_TOKEN first, e.g.  EVENTER_TOKEN=... uv run python scripts/check_server.py"
        )
        return 2
    env = {**get_default_environment(), "EVENTER_TOKEN": token}
    env |= {k: v for k, v in os.environ.items() if k in PASS_THROUGH or k.startswith("UV_")}
    server = StdioServerParameters(command="uv", args=["run", "eventer-mcp"], env=env, cwd=REPO)

    async with Client(server) as client:
        listed = await client.call_tool("list_my_events", {})
        events = (listed.structured_content or {}).get("events", [])
        print("== list_my_events ==")
        print(
            _text(listed) if listed.is_error else (listed.structured_content or {}).get("summary")
        )
        for e in events:
            print(f"  {e['id']}  {e['title']}  ({e['date']}, {e['my_role']})")
        if listed.is_error or not events:
            print("\nNo events for this token: is it the right token for this database?")
            return 1

        event_id = event_id or events[0]["id"]
        for uri in (f"event://{event_id}/summary", f"event://{event_id}/shopping-list"):
            print(f"\n== resource {uri} ==")
            print(_text(await client.read_resource(uri)))

        prompt = await client.get_prompt("plan_event", {"what": "NYE party", "when": "Dec 31"})
        print("== prompt plan_event ==")
        print("".join(_text_of(m.content) for m in prompt.messages))
    return 0


def _text_of(content: Any) -> str:
    return getattr(content, "text", "")


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None)))

"""Talk to the REAL eventer server the way Claude Desktop does, as a real user.

Why: MCP clients start a server with only a few system variables (PATH, HOME, ...) plus
the env you configure for it - your shell's EVENTER_TOKEN isn't passed on by itself (the
SDK's stdio client, the MCP Inspector unless you add it in its settings). The server then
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

from mcp import Client
from mcp.client.stdio import StdioServerParameters, get_default_environment
from mcp.types import ReadResourceResult, TextContent

REPO = Path(__file__).resolve().parent.parent
# Passed on too when set: where the database is, and uv's own settings.
PASS_THROUGH = ("DATABASE_URL", "USERPROFILE", "HOME", "LOCALAPPDATA", "APPDATA")


def _resource_text(result: ReadResourceResult) -> str:
    return "".join(getattr(part, "text", "") for part in result.contents)


async def report(client: Client, event_id: str | None) -> tuple[int, list[str]]:
    """Read everything once as the client's user. Returns (exit code, lines to print).
    Separate from main() so a test can run it against the in-memory server."""
    lines = ["== list_my_events =="]
    listed = await client.call_tool("list_my_events", {})
    data = listed.structured_content or {}
    if listed.is_error:
        lines += [c.text for c in listed.content if isinstance(c, TextContent)]
    else:
        lines.append(str(data.get("summary")))
    events = data.get("events", [])
    lines += [f"  {e['id']}  {e['title']}  ({e['date']}, {e['my_role']})" for e in events]
    if listed.is_error or not events:
        return 1, [*lines, "", "No events for this token: is it the right token for this database?"]

    event_id = event_id or events[0]["id"]
    for uri in (f"event://{event_id}/summary", f"event://{event_id}/shopping-list"):
        lines += ["", f"== resource {uri} ==", _resource_text(await client.read_resource(uri))]

    prompt = await client.get_prompt("plan_event", {"what": "NYE party", "when": "Dec 31"})
    lines.append("== prompt plan_event ==")
    lines += [m.content.text for m in prompt.messages if isinstance(m.content, TextContent)]
    return 0, lines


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
        code, lines = await report(client, event_id)
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None)))

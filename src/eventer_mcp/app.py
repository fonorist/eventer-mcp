"""Builds the MCP server and registers its tools.

This is the thin MCP layer: no business logic lives here (see CLAUDE.md).
`uv run mcp dev src/eventer_mcp/app.py` finds the `mcp` object below.

build_server() makes a server; `mcp` is the one for stdio, the Inspector and tests.
HTTP mode (http_app.py) builds its own with a token check - the same tools either way, so
the two can never drift apart.
"""

# MCP Python SDK v2. (v1 called this class FastMCP - don't copy v1 examples.)
from mcp.server import MCPServer
from mcp.server.auth.provider import TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.types import ToolAnnotations

from eventer_mcp import __version__
from eventer_mcp.tools import events as event_tools
from eventer_mcp.tools import expenses as expense_tools
from eventer_mcp.tools import items as item_tools
from eventer_mcp.tools import resources as resource_tools
from eventer_mcp.tools import santa as santa_tools

# `instructions` is read by the AI model: it explains what this server is for,
# so write it for Claude, not for humans.
INSTRUCTIONS = (
    "Plan group events with several people: guests, who brings what, "
    "a shared shopping list, Secret Santa and shared expenses. "
    "Every call acts as the signed-in user."
)


def ping() -> str:
    """Check that the eventer server is running. Returns 'pong' and the server version."""
    return f"pong (eventer-mcp {__version__})"


def build_server(
    *, auth: AuthSettings | None = None, token_verifier: TokenVerifier | None = None
) -> MCPServer:
    """A server with every tool, resource and the prompt.

    auth + token_verifier: HTTP mode only (http_app.py) - every request must carry a valid
    bearer token. Without them (stdio), whoever started the process is the user.
    """
    # Clients see `name` and `version` when they connect.
    server = MCPServer(
        name="eventer",
        version=__version__,
        instructions=INSTRUCTIONS,
        auth=auth,
        token_verifier=token_verifier,
    )

    # `server.tool(...)` turns a plain function into a tool Claude can call (the same as
    # the @server.tool decorator). The SDK builds the tool definition automatically:
    #   - function name  -> tool name ("ping")
    #   - docstring      -> description the model reads to decide WHEN to call it
    #   - type hints     -> input/output schema (no parameters here; returns a string)
    # Annotations are hints for the client, not security:
    #   - read_only_hint=True   -> changes nothing, safe to run without asking the user
    #   - open_world_hint=False -> doesn't reach the internet / outside systems
    server.tool(
        title="Ping", annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False)
    )(ping)

    event_tools.register(server)  # events, invites, guests (tools/events.py)
    item_tools.register(server)  # items and the shopping list (tools/items.py)
    santa_tools.register(server)
    expense_tools.register(server)
    resource_tools.register(server)  # resources + the plan_event prompt
    return server


# The stdio server (Claude Desktop, the Inspector, tests).
mcp = build_server()

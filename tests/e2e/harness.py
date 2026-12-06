"""End-to-end fixtures: a real MCP client talking to our server, with real tokens.

Users are switched the same way Claude Desktop does it: each "user" is the server
running with that user's EVENTER_TOKEN. So these tests exercise the real identity
path, not a test-only shortcut.
"""

from typing import Any

from mcp import Client
from mcp.types import CallToolResult, TextContent
from sqlalchemy import Engine

from eventer_mcp import runtime
from eventer_mcp.config import Settings
from eventer_mcp.db import session_scope
from eventer_mcp.services.users import create_user


class Harness:
    def __init__(self, engine: Engine, client: Client) -> None:
        self.engine = engine
        self.client = client
        self.tokens: dict[str, str] = {}
        self.ids: dict[str, str] = {}

    def add_user(self, name: str) -> str:
        with session_scope(self.engine) as session:
            new = create_user(session, name)
            self.tokens[name], self.ids[name] = new.token, new.user.id
        return self.ids[name]

    def act_as(self, name: str | None, token: str | None = None) -> None:
        """Following calls come from `name` (or from a raw token, e.g. a wrong one)."""
        settings = Settings(
            database_url="sqlite://",
            token=token if token is not None else self.tokens[name] if name else None,
            admin_key=None,
        )
        runtime.set_runtime(
            runtime.Runtime(settings=settings, transport="stdio", engine=self.engine)
        )

    # `/` = tool and user are positional-only, so tool arguments may be called "name" too.
    async def call(self, tool: str, user: str, /, **arguments: Any) -> CallToolResult:
        self.act_as(user)
        return await self.client.call_tool(tool, arguments)

    async def read(self, uri: str, user: str, /) -> str:
        """Read a resource as `user`; returns its text (errors raise, like the SDK does)."""
        self.act_as(user)
        result = await self.client.read_resource(uri)
        return "".join(getattr(c, "text", "") for c in result.contents)

    async def ok(self, tool: str, user: str, /, **arguments: Any) -> dict[str, Any]:
        """Call a tool that must succeed; return its structured output."""
        result = await self.call(tool, user, **arguments)
        assert not result.is_error, error_text(result)
        assert result.structured_content is not None
        return result.structured_content


def error_text(result: CallToolResult) -> str:
    return " ".join(c.text for c in result.content if isinstance(c, TextContent))


def assert_tool_error(result: CallToolResult, expected_fragment: str) -> None:
    """The call must fail with a message containing `expected_fragment`.

    Two plain asserts with explicit messages, so a failure shows the REAL error text
    (or the unexpected success) instead of a bare (True, False) != (True, True).
    """
    text = error_text(result)
    assert result.is_error, f"expected an error, got success: {result.structured_content}"
    assert expected_fragment in text, f"error was: {text!r}"

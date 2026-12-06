"""The tool checklist from PLAN 5.2, enforced: every tool Claude sees must be usable
without guessing. A new tool that skips any of this fails here."""

from typing import Any

import pytest

from .harness import Harness

pytestmark = pytest.mark.anyio


def _described(schema: dict[str, Any]) -> bool:
    """A parameter has a description, directly or on one of its 'anyOf' options."""
    return "description" in schema or any("description" in o for o in schema.get("anyOf", []))


async def test_every_tool_meets_the_checklist(app: Harness) -> None:
    # Act
    tools = (await app.client.list_tools()).tools

    # Assert - one dict of problems per tool, so a failure names the tool and the gap
    problems: dict[str, list[str]] = {}
    for tool in tools:
        gaps = []
        if not tool.title:
            gaps.append("no title")
        if not tool.description or len(tool.description.strip()) < 30:
            gaps.append("description missing or too short to say when to use it")
        if tool.annotations is None or tool.annotations.read_only_hint is None:
            gaps.append("no read-only/destructive hints")
        properties = (tool.input_schema or {}).get("properties", {})
        gaps += [
            f"parameter '{p}' has no description"
            for p, s in properties.items()
            if not _described(s)
        ]
        output = (tool.output_schema or {}).get("properties", {})
        if tool.name != "ping" and "summary" not in output:
            gaps.append("reply has no one-line 'summary'")
        if gaps:
            problems[tool.name] = gaps
    assert problems == {}

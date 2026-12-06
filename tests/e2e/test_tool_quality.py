"""The checklist from PLAN 5.2, enforced: every tool, resource and prompt Claude sees
must be usable without guessing. A new one that skips any of this fails here.

What this can't judge - whether a description really says WHEN to use the tool - was
reviewed by hand in 5.2; the length floor only catches a missing or one-word text.
The exact annotation VALUES of every tool are pinned in
test_event_tools.py::test_tool_hints_match_what_the_tools_do (a new tool fails there
until someone decides its hints).
"""

from typing import Any

import pytest

from .harness import Harness

pytestmark = pytest.mark.anyio


MIN_DESCRIPTION = 30  # characters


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
        if not tool.description or len(tool.description.strip()) < MIN_DESCRIPTION:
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


async def test_every_resource_and_prompt_meets_the_checklist(app: Harness) -> None:
    # Act
    templates = (await app.client.list_resource_templates()).resource_templates
    fixed = (await app.client.list_resources()).resources
    prompts = (await app.client.list_prompts()).prompts

    # Assert - one dict of problems per resource / prompt
    problems: dict[str, list[str]] = {}
    for name, title, description, mime in [
        *((t.uri_template, t.title, t.description, t.mime_type) for t in templates),
        *((str(r.uri), r.title, r.description, r.mime_type) for r in fixed),
    ]:
        gaps = [] if title else ["no title"]
        if not description or len(description.strip()) < MIN_DESCRIPTION:
            gaps.append("description missing or too short")
        if not mime:
            gaps.append("no mime type")
        if gaps:
            problems[name] = gaps
    for prompt in prompts:
        gaps = [] if prompt.title else ["no title"]
        if not prompt.description or len(prompt.description.strip()) < MIN_DESCRIPTION:
            gaps.append("description missing or too short")
        gaps += [
            f"argument '{a.name}' has no description"
            for a in prompt.arguments or []
            if not a.description
        ]
        if gaps:
            problems[f"prompt {prompt.name}"] = gaps
    assert problems == {}

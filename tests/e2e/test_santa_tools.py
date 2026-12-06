"""Secret Santa tools as Claude calls them: scenario 6, plus the privacy check over
the real MCP tools (the same two-draw comparison as tests/services/test_santa_privacy.py)."""

from typing import Any

import pytest
from mcp.types import CallToolResult
from sqlmodel import select

from eventer_mcp.db import session_scope
from eventer_mcp.models import SantaPair

from .harness import Harness, assert_tool_error, error_text

pytestmark = pytest.mark.anyio

PEOPLE = ("George", "Dana", "Alex", "Maya")


async def _party(app: Harness) -> str:
    """George hosts; Dana, Alex and Maya join with an invite. Returns the event id."""
    for name in PEOPLE:
        app.add_user(name)
    event = await app.ok("create_event", "George", title="New Year party", date="2026-12-31")
    event_id: str = event["event"]["id"]
    invite = await app.ok("create_invite", "George", event_id=event_id)
    for name in PEOPLE[1:]:
        await app.ok("join_event", name, invite_code=invite["code"])
    return event_id


def _pairs(app: Harness, event_id: str) -> dict[str, str]:
    """TEST-ONLY peek at the secret pairs, straight from the database."""
    with session_scope(app.engine) as session:
        rows = session.exec(select(SantaPair).where(SantaPair.event_id == event_id)).all()
        return {p.giver_id: p.receiver_id for p in rows}


async def test_scenario_6_secret_santa(app: Harness) -> None:
    """Host: "Set up Secret Santa, ₪100 budget, Alex and Maya are a couple, then draw."
    Guest: "Who's my Secret Santa target and what's on their wishlist?" """
    # Arrange
    event_id = await _party(app)
    alex, maya = app.ids["Alex"], app.ids["Maya"]
    await app.ok(
        "santa_setup", "George", event_id=event_id, budget="100", exclusions=[[alex, maya]]
    )
    for name in PEOPLE:
        await app.ok("set_santa_wishlist", name, event_id=event_id, wishlist=f"{name}: books")
    drawn = await app.ok("santa_draw", "George", event_id=event_id)

    # Act
    target = await app.ok("my_santa_target", "Dana", event_id=event_id)

    # Assert - Dana sees exactly her own receiver, their wishlist and the budget
    receiver = _pairs(app, event_id)[app.ids["Dana"]]
    name = next(n for n in PEOPLE if app.ids[n] == receiver)
    assert drawn["drawn"] is True
    assert (target["receiver_id"], target["wishlist"], target["budget"]) == (
        receiver,
        f"{name}: books",
        "₪100.00",
    )
    assert target["summary"] == (
        f"You're Secret Santa for {name}. Their wishlist: {name}: books. Budget: ₪100.00."
    )


async def test_santa_is_optional(app: Harness) -> None:
    # Arrange
    event_id = await _party(app)

    # Act
    status = await app.ok("santa_status", "Dana", event_id=event_id)
    target = await app.call("my_santa_target", "Dana", event_id=event_id)

    # Assert
    assert status["summary"] == "Secret Santa isn't set up for this event."
    assert_tool_error(target, "isn't set up")


async def test_no_wishlist_means_surprise(app: Harness) -> None:
    # Arrange
    event_id = await _party(app)
    await app.ok("santa_setup", "George", event_id=event_id)
    await app.ok("santa_draw", "George", event_id=event_id)

    # Act
    target = await app.ok("my_santa_target", "Alex", event_id=event_id)

    # Assert
    assert (target["wishlist"], "surprise them" in target["summary"]) == (None, True)


async def test_opting_out_and_guest_cannot_draw(app: Harness) -> None:
    # Arrange
    event_id = await _party(app)
    await app.ok("santa_setup", "George", event_id=event_id)

    # Act
    out = await app.ok("set_santa_participation", "Maya", event_id=event_id, take_part=False)
    guest_draw = await app.call("santa_draw", "Dana", event_id=event_id)

    # Assert
    assert (out["i_take_part"], out["participants"]) == (False, 3)
    assert_tool_error(guest_draw, "host")


async def test_reset_needs_confirm(app: Harness) -> None:
    # Arrange
    event_id = await _party(app)
    await app.ok("santa_setup", "George", event_id=event_id)
    await app.ok("santa_draw", "George", event_id=event_id)

    # Act
    refused = await app.call("santa_reset", "George", event_id=event_id)
    reset = await app.ok("santa_reset", "George", event_id=event_id, confirm=True)

    # Assert
    assert_tool_error(refused, "confirm=true")
    assert reset["drawn"] is False


async def test_opting_out_after_the_draw_tells_everyone_to_check_again(app: Harness) -> None:
    # Arrange
    event_id = await _party(app)
    await app.ok("santa_setup", "George", event_id=event_id)
    await app.ok("santa_draw", "George", event_id=event_id)

    # Act
    out = await app.ok("set_santa_participation", "Maya", event_id=event_id, take_part=False)

    # Assert
    assert (out["drawn"], out["participants"], "fresh Secret Santa circle" in out["summary"]) == (
        True,
        3,
        True,
    )


async def test_removal_after_the_draw_tells_the_host_it_was_redrawn(app: Harness) -> None:
    # Arrange
    event_id = await _party(app)
    await app.ok("santa_setup", "George", event_id=event_id)
    await app.ok("santa_draw", "George", event_id=event_id)

    # Act
    removed = await app.ok("remove_guest", "George", event_id=event_id, user_id=app.ids["Maya"])

    # Assert
    assert "check my_santa_target again" in removed["summary"]


async def test_opting_out_without_a_possible_circle_says_the_draw_was_cleared(
    app: Harness,
) -> None:
    # Arrange - George/Dana excluded: without Alex no circle is possible
    event_id = await _party(app)
    await app.ok(
        "santa_setup",
        "George",
        event_id=event_id,
        exclusions=[[app.ids["George"], app.ids["Dana"]]],
    )
    await app.ok("santa_draw", "George", event_id=event_id)

    # Act
    out = await app.ok("set_santa_participation", "Alex", event_id=event_id, take_part=False)

    # Assert
    assert (out["drawn"], "draw was cleared" in out["summary"]) == (False, True)


async def test_host_is_warned_when_the_group_is_easy_to_guess(app: Harness) -> None:
    # Arrange - 4 people, a couple excluded: only 2 circles possible
    event_id = await _party(app)
    await app.ok(
        "santa_setup", "George", event_id=event_id, exclusions=[[app.ids["Alex"], app.ids["Maya"]]]
    )

    # Act
    drawn = await app.ok("santa_draw", "George", event_id=event_id)

    # Assert
    assert (drawn["easy_to_guess"], "Heads-up" in drawn["summary"]) == (True, True)


async def test_opting_back_in_after_the_draw_says_next_draw(app: Harness) -> None:
    # Arrange
    event_id = await _party(app)
    await app.ok("santa_setup", "George", event_id=event_id)
    await app.ok("set_santa_participation", "Maya", event_id=event_id, take_part=False)
    await app.ok("santa_draw", "George", event_id=event_id)

    # Act
    back = await app.ok("set_santa_participation", "Maya", event_id=event_id, take_part=True)

    # Assert
    assert (back["i_am_waiting"], "in from the next draw" in back["summary"]) == (True, True)


async def test_removal_that_clears_the_draw_tells_the_host(app: Harness) -> None:
    # Arrange - George and Dana excluded: without Alex, no circle is possible
    event_id = await _party(app)
    await app.ok(
        "santa_setup",
        "George",
        event_id=event_id,
        exclusions=[[app.ids["George"], app.ids["Dana"]]],
    )
    await app.ok("santa_draw", "George", event_id=event_id)

    # Act
    removed = await app.ok("remove_guest", "George", event_id=event_id, user_id=app.ids["Alex"])

    # Assert
    assert "run santa_draw again" in removed["summary"]


# --- PRIVACY over the real tools (never cut) --------------------------------------------


def _without_draw_time(value: Any) -> Any:
    """drawn_at (WHEN the draw happened) is public and naturally differs between draws -
    drop it at ANY depth (get_event nests the Santa status)."""
    if isinstance(value, dict):
        return {k: _without_draw_time(v) for k, v in value.items() if k != "drawn_at"}
    if isinstance(value, list):
        return [_without_draw_time(v) for v in value]
    return value


def _seen(result: CallToolResult) -> Any:
    """What the person sees: the structured result (minus drawn_at), or the error text."""
    if result.is_error:
        return ("error", error_text(result))
    return _without_draw_time(result.structured_content or {})


READS: dict[str, dict[str, Any]] = {  # tool -> extra arguments (event_id added below)
    "list_my_events": {},
    "get_event": {},
    "list_guests": {},
    "shopping_list": {},
    "santa_status": {},
    "list_expenses": {},
    "settle_up": {},
}
RESOURCES = ["event://{event_id}/summary", "event://{event_id}/shopping-list"]
REFUSED: dict[str, dict[str, Any]] = {  # changes that must fail - their errors count too
    "santa_draw": {},
    "santa_reset": {"confirm": False},
}


async def _record(app: Harness, event_id: str) -> dict[str, Any]:
    seen: dict[str, Any] = {}
    for person in PEOPLE:
        for tool, extra in {**READS, **REFUSED}.items():
            args = extra if tool == "list_my_events" else {"event_id": event_id, **extra}
            seen[f"{person}:{tool}"] = _seen(await app.call(tool, person, **args))
        for template in RESOURCES:  # resources are read paths too
            seen[f"{person}:{template}"] = await app.read(
                template.format(event_id=event_id), person
            )
        seen[f"{person}:shopping_by_category"] = _seen(
            await app.call("shopping_list", person, event_id=event_id, group_by="category")
        )
        # successful no-op changes: their results are output too
        seen[f"{person}:wishlist"] = _seen(
            await app.call(
                "set_santa_wishlist", person, event_id=event_id, wishlist=f"{person}'s wishes"
            )
        )
        seen[f"{person}:opt_in"] = _seen(
            await app.call("set_santa_participation", person, event_id=event_id, take_part=True)
        )
    return seen


async def test_privacy_no_tool_reveals_anyone_elses_pair(app: Harness) -> None:
    # Arrange - George/Dana excluded: exactly two circles exist (G-A-D-M and G-M-D-A)
    event_id = await _party(app)
    item = await app.ok("add_item", "Dana", event_id=event_id, name="Wine", quantity=2)
    await app.ok("claim_item", "Alex", item_id=item["item"]["id"], quantity=1)
    await app.ok(
        "santa_setup",
        "George",
        event_id=event_id,
        budget="100",
        exclusions=[[app.ids["George"], app.ids["Dana"]]],
    )
    for name in PEOPLE:
        await app.ok("set_santa_wishlist", name, event_id=event_id, wishlist=f"{name}'s wishes")
    drawn_a = _seen(await app.call("santa_draw", "George", event_id=event_id))
    circle_a = _pairs(app, event_id)
    seen_a = await _record(app, event_id)
    targets_a = {p: await app.ok("my_santa_target", p, event_id=event_id) for p in PEOPLE}

    # Act - redraw until the circle is the other one (each draw: 50/50)
    for _ in range(60):
        await app.ok("santa_reset", "George", event_id=event_id, confirm=True)
        drawn_b = _seen(await app.call("santa_draw", "George", event_id=event_id))
        if _pairs(app, event_id) != circle_a:
            break
    circle_b = _pairs(app, event_id)
    seen_b = await _record(app, event_id)
    targets_b = {p: await app.ok("my_santa_target", p, event_id=event_id) for p in PEOPLE}

    # Assert - the circles differ, yet nobody sees any difference...
    assert circle_a != circle_b
    assert (seen_a, drawn_a) == (seen_b, drawn_b)  # incl. what the host got from the draw
    # ...except in their own target, which is exactly their own receiver
    for p in PEOPLE:
        giver = app.ids[p]
        assert (targets_a[p]["receiver_id"], targets_b[p]["receiver_id"]) == (
            circle_a[giver],
            circle_b[giver],
        )
        # and mentions nobody else - not by id, not by name (summary included)
        for target, circle in ((targets_a[p], circle_a), (targets_b[p], circle_b)):
            others = [q for q in PEOPLE if app.ids[q] != circle[giver]]
            assert [q for q in others if q in str(target) or app.ids[q] in str(target)] == []


async def _read_paths(app: Harness) -> tuple[set[str], set[str]]:
    """Everything a client can read: read-only tools, and resources - templates AND
    fixed URIs (a resource without parameters is listed by list_resources only)."""
    tools = (await app.client.list_tools()).tools
    templates = (await app.client.list_resource_templates()).resource_templates
    fixed = (await app.client.list_resources()).resources
    read_only = {t.name for t in tools if t.annotations and t.annotations.read_only_hint}
    return read_only, {t.uri_template for t in templates} | {str(r.uri) for r in fixed}


async def test_privacy_check_covers_every_read_tool(app: Harness) -> None:
    """Guard: a new read-only tool or resource must be added to the privacy check above."""
    # Act
    read_tools, resources = await _read_paths(app)

    # Assert - one comparison, so a failure names what's missing
    assert (read_tools - {"ping", "my_santa_target"}, resources) == (set(READS), set(RESOURCES))

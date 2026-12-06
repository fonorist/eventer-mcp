"""Resources and the plan_event prompt, as a client sees them (M5 task 5.1)."""

import pytest

from .harness import Harness

pytestmark = pytest.mark.anyio


async def _event(app: Harness) -> str:
    """George hosts (budget ₪1500); Dana joins (vegetarian, doesn't drink) and adds a
    private note; wine and salad on the list; Alex... isn't in it. Returns the event id."""
    for name in ("George", "Dana", "Alex"):
        app.add_user(name)
    event = await app.ok(
        "create_event", "George", title="NYE", date="2026-12-31", location="My place", budget="1500"
    )
    event_id: str = event["event"]["id"]
    invite = await app.ok("create_invite", "George", event_id=event_id)
    await app.ok(
        "join_event",
        "Dana",
        invite_code=invite["code"],
        dietary="vegetarian",
        excludes=["meat", "alcohol"],
    )
    await app.ok("update_my_membership", "Dana", event_id=event_id, notes="arriving late")
    wine = await app.ok(
        "add_item",
        "George",
        event_id=event_id,
        name="Wine",
        quantity=2,
        unit="bottles",
        est_cost="80",
        contains=["alcohol"],
    )
    await app.ok("add_item", "Dana", event_id=event_id, name="Salad", est_cost="45")
    await app.ok("claim_item", "Dana", item_id=wine["item"]["id"], quantity=1)
    return event_id


async def test_resources_and_prompt_are_listed(app: Harness) -> None:
    # Act
    templates = (await app.client.list_resource_templates()).resource_templates
    prompts = (await app.client.list_prompts()).prompts

    # Assert
    assert sorted(t.uri_template for t in templates) == [
        "event://{event_id}/shopping-list",
        "event://{event_id}/summary",
    ]
    assert [p.name for p in prompts] == ["plan_event"]


async def test_summary_shows_the_event_at_a_glance(app: Harness) -> None:
    # Arrange
    event_id = await _event(app)

    # Act
    text = await app.read(f"event://{event_id}/summary", "George")

    # Assert
    assert text.startswith("# NYE — 2026-12-31\n")
    assert "Money: budget ₪1,500.00 · estimated ₪125.00 · spent ₪0.00 · you're even" in text
    assert "- Dana — vegetarian; doesn't consume: alcohol, meat; notes: arriving late" in text
    assert "1 open, 1 partly claimed, 0 claimed, 0 done" in text
    assert "Secret Santa isn't set up for this event." in text


async def test_summary_hides_other_peoples_notes(app: Harness) -> None:
    # Arrange
    event_id = await _event(app)
    app.add_user("Eli")
    invite = await app.ok("create_invite", "George", event_id=event_id)
    await app.ok("join_event", "Eli", invite_code=invite["code"])

    # Act - Eli is a guest: Dana's note is hers and the host's only
    text = await app.read(f"event://{event_id}/summary", "Eli")

    # Assert
    assert ("Dana — vegetarian" in text, "arriving late" in text) == (True, False)


async def test_shopping_list_resource(app: Harness) -> None:
    # Arrange
    event_id = await _event(app)

    # Act
    text = await app.read(f"event://{event_id}/shopping-list", "Dana")

    # Assert
    assert "## Dana\n- Wine ×1 bottles (partly claimed) — est. ₪40.00 [alcohol]" in text
    assert "## Unclaimed\n- Wine ×1 bottles (partly claimed) — est. ₪40.00 [alcohol]" in text
    assert "Estimated total: ₪125.00. Still needs someone: 2." in text


async def test_strangers_cannot_read_resources(app: Harness) -> None:
    # Arrange
    event_id = await _event(app)

    # Act + Assert - same "not found" as the tools give
    for uri in (f"event://{event_id}/summary", f"event://{event_id}/shopping-list"):
        with pytest.raises(Exception, match="not found"):
            await app.read(uri, "Alex")


async def test_get_event_shows_progress_money_and_santa(app: Harness) -> None:
    # Arrange
    event_id = await _event(app)
    await app.ok("add_expense", "George", event_id=event_id, amount="90", description="Ice")
    await app.ok("santa_setup", "George", event_id=event_id)

    # Act
    details = await app.ok("get_event", "Dana", event_id=event_id)

    # Assert
    assert details["summary"] == (
        "'NYE' on 2026-12-31, hosted by George, 2 people in. "
        "Items: 1 open, 1 partly claimed, 0 claimed, 0 done; "
        "estimated ₪125.00 of ₪1,500.00 budget. "
        "Spent ₪90.00; you owe ₪45.00. "
        "Secret Santa: not drawn yet, 2 taking part. You're in. Heads-up: with this group and "
        "these exclusions, someone can work out another person's pair (often who has them) from "
        "their own target. More people or fewer exclusions avoid that."
    )
    assert (details["items"]["open"], details["my_balance_minor"]) == (1, -4500)


async def test_plan_event_prompt(app: Harness) -> None:
    # Act
    prompt = await app.client.get_prompt("plan_event", {"what": "NYE party", "when": "Dec 31"})

    # Assert
    text = "".join(getattr(m.content, "text", "") for m in prompt.messages)
    assert text.startswith(
        "Help me plan a group event (NYE party on Dec 31) with the eventer tools."
    )
    assert all(
        tool in text
        for tool in ("create_event", "create_invite", "add_item", "santa_setup", "settle_up")
    )


async def test_summary_with_notes_and_a_drawn_santa(app: Harness) -> None:
    # Arrange
    event_id = await _event(app)
    await app.ok("update_event", "George", event_id=event_id, notes="Bring warm clothes")
    await app.ok("santa_setup", "George", event_id=event_id)
    await app.ok("santa_draw", "George", event_id=event_id)

    # Act
    text = await app.read(f"event://{event_id}/summary", "Dana")

    # Assert
    assert ("\nBring warm clothes\n" in text, "Use my_santa_target to see who YOU" in text) == (
        True,
        True,
    )


async def test_shopping_list_resource_shows_what_was_paid(app: Harness) -> None:
    # Arrange - Dana paid ₪95 for the wine she brings
    event_id = await _event(app)
    listed = await app.ok("shopping_list", "Dana", event_id=event_id)
    wine_id = listed["groups"][0]["lines"][0]["item_id"]
    await app.ok("add_expense", "Dana", event_id=event_id, amount="95", item_id=wine_id)

    # Act
    text = await app.read(f"event://{event_id}/shopping-list", "George")

    # Assert
    assert "- Wine ×1 bottles (partly claimed) — est. ₪40.00, paid ₪95.00 [alcohol]" in text


async def test_empty_shopping_list_resource(app: Harness) -> None:
    # Arrange
    app.add_user("George")
    event = await app.ok("create_event", "George", title="Quiet one", date="2026-12-31")

    # Act
    text = await app.read(f"event://{event['event']['id']}/shopping-list", "George")

    # Assert
    assert text == "# Shopping list — Quiet one\n\nNothing on the list yet.\n"


async def test_summary_of_an_empty_event(app: Harness) -> None:
    # Arrange
    app.add_user("George")
    event = await app.ok("create_event", "George", title="Quiet one", date="2026-12-31")

    # Act
    text = await app.read(f"event://{event['event']['id']}/summary", "George")

    # Assert
    assert "## Shopping list\nNothing on the list yet." in text

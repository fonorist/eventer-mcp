"""Item tools as Claude calls them - scenarios 3 and 4 from the brief."""

import pytest

from .harness import Harness, assert_tool_error

pytestmark = pytest.mark.anyio


async def _party(app: Harness) -> str:
    """George hosts; Dana joins as a vegetarian who doesn't drink. Returns the event id."""
    app.add_user("George")
    app.add_user("Dana")
    event = await app.ok("create_event", "George", title="New Year party", date="2026-12-31")
    event_id = event["event"]["id"]
    invite = await app.ok("create_invite", "George", event_id=event_id)
    await app.ok(
        "join_event",
        "Dana",
        invite_code=invite["code"],
        dietary="vegetarian",
        excludes=["meat", "fish", "pork", "alcohol"],
    )
    return event_id


async def test_scenario_3_whats_missing_and_ill_bring_it(app: Harness) -> None:
    """Scenario 3: "What's still missing? I'll bring 2 bottles of wine and the salad." """
    # Arrange
    event_id = await _party(app)
    wine = await app.ok(
        "add_item",
        "George",
        event_id=event_id,
        name="Wine",
        quantity=3,
        unit="bottles",
        category="Drinks",
        est_cost="120",
        contains=["alcohol"],
    )
    salad = await app.ok("add_item", "George", event_id=event_id, name="Salad", est_cost="45")

    # Act
    missing = await app.ok("shopping_list", "Dana", event_id=event_id, only_open=True)
    claimed_wine = await app.ok("claim_item", "Dana", item_id=wine["item"]["id"], quantity=2)
    claimed_salad = await app.ok("claim_item", "Dana", item_id=salad["item"]["id"])

    # Assert
    assert [line["name"] for line in missing["groups"][0]["lines"]] == ["Wine", "Salad"]
    assert claimed_wine["summary"] == "You're bringing 2 bottles of 'Wine'. 1 still unclaimed."
    assert claimed_salad["summary"] == "You're bringing 1 of 'Salad'. It's fully covered now."


async def test_scenario_4_list_by_who_is_buying_with_costs(app: Harness) -> None:
    """Scenario 4: "Show the shopping list grouped by who's buying, with estimated cost." """
    # Arrange
    event_id = await _party(app)
    wine = await app.ok(
        "add_item",
        "George",
        event_id=event_id,
        name="Wine",
        quantity=3,
        unit="bottles",
        est_cost="120",
        contains=["alcohol"],
    )
    await app.ok("add_item", "George", event_id=event_id, name="Plates")
    await app.ok("claim_item", "Dana", item_id=wine["item"]["id"], quantity=1)

    # Act
    result = await app.ok("shopping_list", "George", event_id=event_id)

    # Assert
    groups = [
        (
            g["label"],
            [
                (line["name"], line["quantity"], line["est_cost"], line["contains"])
                for line in g["lines"]
            ],
        )
        for g in result["groups"]
    ]
    assert groups == [
        ("Dana", [("Wine", 1, "₪40.00", ["alcohol"])]),
        ("Unclaimed", [("Wine", 2, "₪80.00", ["alcohol"]), ("Plates", 1, None, [])]),
    ]
    assert result["summary"] == (
        "Estimated total ₪120.00; 1 line(s) without an estimate; 2 item(s) still need someone."
    )


async def test_labels_round_trip_through_the_tools(app: Harness) -> None:
    # Arrange
    event_id = await _party(app)

    # Act
    added = await app.ok("add_item", "George", event_id=event_id, name="Steak", contains=["Meat"])
    updated = await app.ok(
        "update_item", "George", item_id=added["item"]["id"], contains=["meat", "pork"]
    )
    guests = await app.ok("list_guests", "George", event_id=event_id)

    # Assert - item labels, and Dana's excludes visible to the host
    dana = next(g for g in guests["guests"] if g["display_name"] == "Dana")
    assert (added["item"]["contains"], updated["item"]["contains"], dana["excludes"]) == (
        ["meat"],
        ["meat", "pork"],
        ["alcohol", "fish", "meat", "pork"],
    )


async def test_unknown_label_reaches_the_model_with_the_valid_list(app: Harness) -> None:
    # Arrange
    event_id = await _party(app)

    # Act
    result = await app.call("add_item", "George", event_id=event_id, name="Cake", contains=["nuts"])

    # Assert
    assert_tool_error(result, "Use any of: meat, fish, pork, alcohol, dairy")


async def test_same_name_is_mentioned_in_the_summary(app: Harness) -> None:
    # Arrange
    event_id = await _party(app)
    first = await app.ok("add_item", "George", event_id=event_id, name="Ice")

    # Act
    second = await app.ok("add_item", "Dana", event_id=event_id, name="ice")

    # Assert
    assert second["same_name_item_ids"] == [first["item"]["id"]]
    assert "already on the list" in second["summary"]


async def test_unclaim_done_and_delete_flow(app: Harness) -> None:
    # Arrange
    event_id = await _party(app)
    item = await app.ok("add_item", "Dana", event_id=event_id, name="Chips", quantity=2)
    item_id = item["item"]["id"]
    await app.ok("claim_item", "Dana", item_id=item_id)

    # Act
    unclaimed = await app.ok("unclaim_item", "Dana", item_id=item_id)
    await app.ok("claim_item", "George", item_id=item_id)
    done = await app.ok("mark_item_done", "George", item_id=item_id)
    deleted = await app.ok("delete_item", "Dana", item_id=item_id)
    gone = await app.call("claim_item", "George", item_id=item_id)

    # Assert
    assert (unclaimed["item"]["status"], done["item"]["status"], deleted["summary"]) == (
        "open",
        "done",
        "Deleted 'Chips' from the list.",
    )
    assert_tool_error(gone, "not found")


async def test_my_excludes_can_be_changed_later(app: Harness) -> None:
    # Arrange
    event_id = await _party(app)

    # Act - Dana decides she'll have a glass after all
    result = await app.ok(
        "update_my_membership", "Dana", event_id=event_id, excludes=["meat", "fish", "pork"]
    )

    # Assert
    assert result["excludes"] == ["fish", "meat", "pork"]

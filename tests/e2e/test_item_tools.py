"""Item tools as Claude calls them - scenarios 3 and 4 from the brief."""

from typing import Any

import pytest
from pytest_check import check

from .harness import Harness, assert_tool_error

pytestmark = pytest.mark.anyio


async def _party(app: Harness) -> str:
    """George hosts; Dana joins as a vegetarian who doesn't drink. Returns the event id."""
    app.add_user("George")
    app.add_user("Dana")
    event = await app.ok("create_event", "George", title="New Year party", date="2026-12-31")
    event_id: str = event["event"]["id"]
    invite = await app.ok("create_invite", "George", event_id=event_id)
    await app.ok(
        "join_event",
        "Dana",
        invite_code=invite["code"],
        dietary="vegetarian",
        excludes=["meat", "fish", "pork", "alcohol"],
    )
    return event_id


async def _add(app: Harness, user: str, event_id: str, **fields: Any) -> str:
    added = await app.ok("add_item", user, event_id=event_id, **fields)
    item_id: str = added["item"]["id"]
    return item_id


async def test_scenario_3_what_is_still_missing(app: Harness) -> None:
    """Scenario 3a: "What's still missing?" """
    # Arrange
    event_id = await _party(app)
    await _add(
        app,
        "George",
        event_id,
        name="Wine",
        quantity=3,
        unit="bottles",
        est_cost="120",
        contains=["alcohol"],
    )
    await _add(app, "George", event_id, name="Salad", est_cost="45")

    # Act
    missing = await app.ok("shopping_list", "Dana", event_id=event_id, only_open=True)

    # Assert
    assert [line["name"] for line in missing["groups"][0]["lines"]] == ["Wine", "Salad"]


async def test_scenario_3_ill_bring_two_bottles(app: Harness) -> None:
    """Scenario 3b: "I'll bring 2 bottles of wine." """
    # Arrange
    event_id = await _party(app)
    wine = await _add(app, "George", event_id, name="Wine", quantity=3, unit="bottles")

    # Act
    claimed = await app.ok("claim_item", "Dana", item_id=wine, quantity=2)

    # Assert
    assert claimed["summary"] == "You're bringing 2 bottles of 'Wine'. 1 still unclaimed."


async def test_claim_retry_does_not_double_count(app: Harness) -> None:
    # Arrange - the first call went through, then the client retried
    event_id = await _party(app)
    wine = await _add(app, "George", event_id, name="Wine", quantity=3, unit="bottles")
    await app.ok("claim_item", "Dana", item_id=wine, quantity=2)

    # Act
    retried = await app.ok("claim_item", "Dana", item_id=wine, quantity=2)

    # Assert
    assert (retried["item"]["claimed"], retried["item"]["remaining"]) == (2, 1)


async def test_scenario_4_list_by_who_is_buying_with_costs(app: Harness) -> None:
    """Scenario 4: "Show the shopping list grouped by who's buying, with estimated cost." """
    # Arrange
    event_id = await _party(app)
    wine = await _add(
        app,
        "George",
        event_id,
        name="Wine",
        quantity=3,
        unit="bottles",
        est_cost="120",
        contains=["alcohol"],
    )
    await _add(app, "George", event_id, name="Plates")
    await app.ok("claim_item", "Dana", item_id=wine, quantity=1)

    # Act
    result = await app.ok("shopping_list", "George", event_id=event_id)

    # Assert
    groups = [
        (
            g["kind"],
            g["label"],
            [(line["name"], line["quantity"], line["est_cost"]) for line in g["lines"]],
        )
        for g in result["groups"]
    ]
    with check:
        assert groups == [
            ("person", "Dana", [("Wine", 1, "₪40.00")]),
            ("unclaimed", "Unclaimed", [("Wine", 2, "₪80.00"), ("Plates", 1, None)]),
        ]
    with check:
        assert result["summary"] == (
            "Estimated total ₪120.00; 1 line(s) without an estimate; 2 item(s) still need someone."
        )


async def test_pork_label_adds_meat_through_the_tool(app: Harness) -> None:
    # Arrange
    event_id = await _party(app)

    # Act
    added = await app.ok("add_item", "George", event_id=event_id, name="Bacon", contains=["pork"])

    # Assert
    assert added["item"]["contains"] == ["meat", "pork"]


async def test_guest_excludes_are_visible_to_the_host(app: Harness) -> None:
    # Arrange
    event_id = await _party(app)

    # Act
    guests = await app.ok("list_guests", "George", event_id=event_id)

    # Assert
    dana = next(g for g in guests["guests"] if g["display_name"] == "Dana")
    assert dana["excludes"] == ["alcohol", "fish", "meat", "pork"]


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
    first = await _add(app, "George", event_id, name="Ice")

    # Act
    second = await app.ok("add_item", "Dana", event_id=event_id, name="ice")

    # Assert
    with check:
        assert second["same_name_item_ids"] == [first]
    with check:
        assert "already on the list" in second["summary"]


async def test_guest_cannot_close_a_partly_claimed_item(app: Harness) -> None:
    # Arrange
    event_id = await _party(app)
    wine = await _add(app, "George", event_id, name="Wine", quantity=3)
    await app.ok("claim_item", "Dana", item_id=wine, quantity=1)

    # Act
    result = await app.call("mark_item_done", "Dana", item_id=wine)

    # Assert - the model is told what to do instead
    assert_tool_error(result, "Ask the host to close it")


async def test_host_reopens_an_item(app: Harness) -> None:
    # Arrange
    event_id = await _party(app)
    ice = await _add(app, "George", event_id, name="Ice")
    await app.ok("mark_item_done", "George", item_id=ice)

    # Act
    reopened = await app.ok("reopen_item", "George", item_id=ice)

    # Assert
    assert (reopened["summary"], reopened["item"]["status"]) == ("'Ice' is open again.", "claimed")


async def test_guest_cannot_delete_someone_elses_item(app: Harness) -> None:
    # Arrange
    event_id = await _party(app)
    chips = await _add(app, "George", event_id, name="Chips")

    # Act
    result = await app.call("delete_item", "Dana", item_id=chips)

    # Assert
    assert_tool_error(result, "Only the person who added")


async def test_claiming_zero_drops_my_claim(app: Harness) -> None:
    # Arrange
    event_id = await _party(app)
    chips = await _add(app, "Dana", event_id, name="Chips")
    await app.ok("claim_item", "Dana", item_id=chips)

    # Act
    result = await app.ok("claim_item", "Dana", item_id=chips, quantity=0)

    # Assert
    assert (result["summary"], result["item"]["status"]) == (
        "You're no longer bringing 'Chips'. 1 still unclaimed.",
        "open",
    )


async def test_delete_tool(app: Harness) -> None:
    # Arrange
    event_id = await _party(app)
    chips = await _add(app, "Dana", event_id, name="Chips")

    # Act
    deleted = await app.ok("delete_item", "Dana", item_id=chips)

    # Assert
    assert deleted["summary"] == "Deleted 'Chips' from the list."


async def test_update_item_tool(app: Harness) -> None:
    # Arrange
    event_id = await _party(app)
    wine = await _add(app, "George", event_id, name="Wine", quantity=3)

    # Act
    updated = await app.ok("update_item", "George", item_id=wine, quantity=1, est_cost="40")

    # Assert
    assert (updated["item"]["quantity"], updated["item"]["est_cost"]) == (1, "₪40.00")


async def test_my_excludes_can_be_changed_later(app: Harness) -> None:
    # Arrange
    event_id = await _party(app)

    # Act - Dana decides she'll have a glass after all
    result = await app.ok(
        "update_my_membership", "Dana", event_id=event_id, excludes=["meat", "fish", "pork"]
    )

    # Assert
    assert result["excludes"] == ["fish", "meat", "pork"]

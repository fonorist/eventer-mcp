"""The event tools, called the way Claude calls them (in-memory MCP client)."""

import pytest

from .harness import Harness, assert_tool_error

pytestmark = pytest.mark.anyio  # every test in this file is async


async def test_scenarios_1_and_2_host_plans_guest_joins(app: Harness) -> None:
    """Scenario 1: host creates the party + invite. Scenario 2: Dana joins with the code."""
    # Arrange
    app.add_user("George")
    app.add_user("Dana")

    # Act
    created = await app.ok(
        "create_event",
        "George",
        title="New Year party",
        date="2026-12-31",
        location="My place",
        budget="1500",
    )
    event_id = created["event"]["id"]
    invite = await app.ok("create_invite", "George", event_id=event_id)
    joined = await app.ok("join_event", "Dana", invite_code=invite["code"], dietary="vegetarian")
    guest_list = await app.ok("list_guests", "George", event_id=event_id)

    # Assert
    assert (created["event"]["budget"], created["event"]["my_role"]) == ("₪1,500.00", "host")
    assert (joined["already_member"], joined["event"]["my_role"]) == (False, "guest")
    assert [(g["display_name"], g["role"], g["dietary"]) for g in guest_list["guests"]] == [
        ("George", "host", None),
        ("Dana", "guest", "vegetarian"),
    ]
    assert "Dana: vegetarian" in guest_list["summary"]


async def test_every_result_has_a_one_line_summary(app: Harness) -> None:
    # Arrange
    app.add_user("George")

    # Act
    created = await app.ok("create_event", "George", title="Party", date="2026-12-31")
    listed = await app.ok("list_my_events", "George")
    details = await app.ok("get_event", "George", event_id=created["event"]["id"])

    # Assert
    assert (created["summary"][:7], listed["summary"], details["summary"][:7]) == (
        "Created",
        "You're in 1 event(s).",
        "'Party'",
    )


async def test_guest_gets_a_readable_error_when_editing_the_event(app: Harness) -> None:
    # Arrange
    app.add_user("George")
    app.add_user("Dana")
    event = await app.ok("create_event", "George", title="Party", date="2026-12-31")
    invite = await app.ok("create_invite", "George", event_id=event["event"]["id"])
    await app.ok("join_event", "Dana", invite_code=invite["code"])

    # Act
    result = await app.call("update_event", "Dana", event_id=event["event"]["id"], title="Mine")

    # Assert - an error RESULT the model reads, not a crash
    assert_tool_error(result, "Only the host")


async def test_stranger_is_told_the_event_does_not_exist(app: Harness) -> None:
    # Arrange
    app.add_user("George")
    app.add_user("Stranger")
    event = await app.ok("create_event", "George", title="Party", date="2026-12-31")

    # Act
    result = await app.call("get_event", "Stranger", event_id=event["event"]["id"])

    # Assert
    assert_tool_error(result, "not found")


async def test_bad_input_error_tells_the_model_how_to_fix_it(app: Harness) -> None:
    # Arrange
    app.add_user("George")

    # Act
    result = await app.call("create_event", "George", title="Party", date="31/12/2026")

    # Assert
    assert_tool_error(result, "YYYY-MM-DD")


async def test_unknown_token_is_refused(app: Harness) -> None:
    # Arrange
    app.act_as(None, token="etk_not-a-real-token")

    # Act
    result = await app.client.call_tool("list_my_events", {})

    # Assert
    assert_tool_error(result, "user create")


async def test_guest_details_and_removal_flow(app: Harness) -> None:
    # Arrange
    app.add_user("George")
    dana = app.add_user("Dana")
    event = await app.ok("create_event", "George", title="Party", date="2026-12-31")
    event_id = event["event"]["id"]
    invite = await app.ok("create_invite", "George", event_id=event_id)
    await app.ok("join_event", "Dana", invite_code=invite["code"])

    # Act
    mine = await app.ok("update_my_membership", "Dana", event_id=event_id, notes="arrive late")
    await app.ok("remove_guest", "George", event_id=event_id, user_id=dana)
    rejoin = await app.call("join_event", "Dana", invite_code=invite["code"])
    dana_events = await app.ok("list_my_events", "Dana")

    # Assert
    assert mine["notes"] == "arrive late"
    assert_tool_error(rejoin, "removed you")
    assert dana_events["events"] == []


async def test_host_updates_the_event(app: Harness) -> None:
    # Arrange
    app.add_user("George")
    event = await app.ok("create_event", "George", title="Party", date="2026-12-31")

    # Act
    updated = await app.ok(
        "update_event", "George", event_id=event["event"]["id"], title="NYE", budget=2000
    )

    # Assert
    assert (updated["event"]["title"], updated["event"]["budget"]) == ("NYE", "₪2,000.00")


async def test_tool_hints_match_what_the_tools_do(app: Harness) -> None:
    # Act
    tools = (await app.client.list_tools()).tools

    # Assert - one dict: a failure shows exactly which tool has which wrong hint
    hints = {
        t.name: (
            bool(t.annotations and t.annotations.read_only_hint),
            bool(t.annotations and t.annotations.destructive_hint),
            bool(t.annotations and t.annotations.idempotent_hint),
        )
        for t in tools
    }
    #          read-only, destructive, idempotent
    assert hints == {
        "ping": (True, False, False),
        "list_my_events": (True, False, False),
        "get_event": (True, False, False),
        "list_guests": (True, False, False),
        "create_event": (False, False, False),
        "create_invite": (False, False, False),
        "join_event": (False, False, True),
        "update_event": (False, True, True),
        "update_my_membership": (False, False, True),
        "remove_guest": (False, True, False),
        "leave_event": (False, True, False),  # final: can't rejoin
        "add_item": (False, False, False),
        "update_item": (False, True, True),
        "claim_item": (False, False, True),  # sets your total: safe to retry
        "mark_item_done": (False, False, True),
        "reopen_item": (False, False, True),
        "delete_item": (False, True, False),
        "shopping_list": (True, False, False),
        "santa_setup": (False, True, True),  # replaces exclusions
        "santa_status": (True, False, False),
        "set_santa_participation": (False, True, True),  # may redraw others
        "set_santa_wishlist": (False, False, True),
        "santa_draw": (False, False, False),  # works once
        "santa_reset": (False, True, True),
        "my_santa_target": (True, False, False),
        "add_expense": (False, False, False),
        "update_expense": (False, True, True),
        "delete_expense": (False, True, False),
        "list_expenses": (True, False, False),
        "record_payment": (False, False, False),
        "delete_payment": (False, True, False),
        "settle_up": (True, False, False),
    }


async def test_remove_guest_summary_uses_the_name(app: Harness) -> None:
    # Arrange
    app.add_user("George")
    dana = app.add_user("Dana")
    event = await app.ok("create_event", "George", title="Party", date="2026-12-31")
    invite = await app.ok("create_invite", "George", event_id=event["event"]["id"])
    await app.ok("join_event", "Dana", invite_code=invite["code"])

    # Act
    removed = await app.ok("remove_guest", "George", event_id=event["event"]["id"], user_id=dana)

    # Assert
    assert removed["summary"] == "Removed Dana from the event."


async def test_a_guest_leaves_and_hears_what_happens_to_their_money(app: Harness) -> None:
    # Arrange - Dana paid 90 for the two of them, then leaves
    app.add_user("George")
    app.add_user("Dana")
    event = await app.ok("create_event", "George", title="Party", date="2026-12-31")
    event_id = event["event"]["id"]
    invite = await app.ok("create_invite", "George", event_id=event_id)
    await app.ok("join_event", "Dana", invite_code=invite["code"])
    await app.ok("add_expense", "Dana", event_id=event_id, amount="90", description="Cake")

    # Act
    left = await app.ok("leave_event", "Dana", event_id=event_id)
    rejoin = await app.call("join_event", "Dana", invite_code=invite["code"])

    # Assert
    assert (
        left["summary"] == "You left the event. Your money stays in settle_up: you're owed ₪45.00."
    )
    assert_tool_error(rejoin, "You left this event")


async def test_join_event_names_the_host(app: Harness) -> None:
    # Arrange
    george = app.add_user("George")
    app.add_user("Dana")
    event = await app.ok("create_event", "George", title="Party", date="2026-12-31")
    invite = await app.ok("create_invite", "George", event_id=event["event"]["id"])

    # Act
    joined = await app.ok("join_event", "Dana", invite_code=invite["code"])

    # Assert
    assert joined["host_user_id"] == george


@pytest.mark.parametrize(
    ("exclusions", "santa_words"),
    [
        ([], " Secret Santa was drawn again for everyone still taking part."),
        (
            [["George", "Alex"]],
            " The Secret Santa draw was cleared (no new circle was possible); the host can redraw.",
        ),
    ],
    ids=["redrawn", "cleared"],
)
async def test_leaving_a_drawn_round_says_what_happened_to_santa(
    app: Harness, exclusions: list[list[str]], santa_words: str
) -> None:
    # Arrange - four people drawn; with George and Alex excluded from each other, no
    # circle of the three left is possible once Dana leaves
    for name in ("George", "Dana", "Alex", "Maya"):
        app.add_user(name)
    event = await app.ok("create_event", "George", title="Party", date="2026-12-31")
    event_id = event["event"]["id"]
    invite = await app.ok("create_invite", "George", event_id=event_id)
    for name in ("Dana", "Alex", "Maya"):
        await app.ok("join_event", name, invite_code=invite["code"])
    pairs = [[app.ids[a], app.ids[b]] for a, b in exclusions]
    await app.ok("santa_setup", "George", event_id=event_id, exclusions=pairs)
    await app.ok("santa_draw", "George", event_id=event_id)

    # Act
    left = await app.ok("leave_event", "Dana", event_id=event_id)

    # Assert - nothing about money (she had none), only what Santa did
    assert left["summary"] == "You left the event." + santa_words

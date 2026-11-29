"""The event tools, called the way Claude calls them (in-memory MCP client)."""

import pytest
from sqlalchemy.exc import IntegrityError

from eventer_mcp.tools._run import RETRY_MESSAGE, run_tool

from .harness import Harness, error_text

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
    assert (result.is_error, "Only the host" in error_text(result)) == (True, True)


async def test_stranger_is_told_the_event_does_not_exist(app: Harness) -> None:
    # Arrange
    app.add_user("George")
    app.add_user("Stranger")
    event = await app.ok("create_event", "George", title="Party", date="2026-12-31")

    # Act
    result = await app.call("get_event", "Stranger", event_id=event["event"]["id"])

    # Assert
    assert (result.is_error, "not found" in error_text(result)) == (True, True)


async def test_bad_input_error_tells_the_model_how_to_fix_it(app: Harness) -> None:
    # Arrange
    app.add_user("George")

    # Act
    result = await app.call("create_event", "George", title="Party", date="31/12/2026")

    # Assert
    assert (result.is_error, "YYYY-MM-DD" in error_text(result)) == (True, True)


async def test_unknown_token_is_refused(app: Harness) -> None:
    # Arrange
    app.act_as(None, token="etk_not-a-real-token")

    # Act
    result = await app.client.call_tool("list_my_events", {})

    # Assert
    assert (result.is_error, "user create" in error_text(result)) == (True, True)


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
    assert (rejoin.is_error, "removed you" in error_text(rejoin)) == (True, True)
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
    tools = {t.name: t.annotations for t in (await app.client.list_tools()).tools}

    # Assert
    read_only = {name for name, a in tools.items() if a and a.read_only_hint}
    destructive = {name for name, a in tools.items() if a and a.destructive_hint}
    assert read_only == {"ping", "list_my_events", "get_event", "list_guests"}
    assert destructive == {"update_event", "update_my_membership", "remove_guest"}


def test_database_clash_becomes_a_retry_message(engine: object) -> None:
    # Arrange - an action that hits a uniqueness clash, like two identical joins at once
    from mcp.server.mcpserver.exceptions import ToolError

    from eventer_mcp import runtime
    from eventer_mcp.config import Settings

    runtime.set_runtime(
        runtime.Runtime(
            settings=Settings(database_url="sqlite://", token=None, admin_key=None),
            transport="stdio",
            engine=engine,  # type: ignore[arg-type]
        )
    )

    def clash(session: object, actor_id: str) -> None:
        raise IntegrityError("INSERT ...", {}, Exception("UNIQUE constraint failed"))

    # Act + Assert
    with pytest.raises(ToolError, match="try again") as raised:
        run_tool(clash)
    assert str(raised.value) == RETRY_MESSAGE

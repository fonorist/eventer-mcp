from collections.abc import Callable
from datetime import date

import pytest
from sqlmodel import Session, select

from eventer_mcp.errors import Conflict, Forbidden, InvalidInput, NotFound
from eventer_mcp.models import Event, Membership, Role
from eventer_mcp.services import events, items, santa

NewUser = Callable[[str], str]
AddGuest = Callable[[str, str], None]


def party(session: Session, host_id: str, **overrides: object) -> Event:
    fields: dict[str, object] = {"title": "New Year party", "event_date": "2026-12-31"}
    fields.update(overrides)
    return events.create_event(session, host_id, **fields)  # type: ignore[arg-type]


# --- create_event ---------------------------------------------------------------


def test_create_event_parses_inputs_and_makes_caller_host(
    session: Session, new_user: NewUser
) -> None:
    # Arrange
    george = new_user("George")

    # Act
    event = events.create_event(
        session,
        george,
        title="  New Year   party ",
        event_date="2026-12-31",
        location="My place",
        budget="1,500",
    )

    # Assert
    assert (event.title, event.event_date, event.budget_minor, event.currency) == (
        "New Year party",
        date(2026, 12, 31),
        150000,
        "ILS",
    )
    membership = session.exec(select(Membership)).one()
    assert (membership.user_id, membership.role) == (george, Role.HOST)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"title": "  "}, "Title can't be empty"),
        ({"event_date": "31/12/2026"}, "Use YYYY-MM-DD"),
        ({"budget": "-5"}, "negative"),
        ({"currency": "BTC"}, "Use one of"),
        ({"location": "x" * 201}, "Location is too long"),
    ],
    ids=["empty_title", "bad_date", "negative_budget", "bad_currency", "long_location"],
)
def test_create_event_rejects_bad_input(
    session: Session, new_user: NewUser, overrides: dict[str, object], message: str
) -> None:
    # Arrange
    george = new_user("George")

    # Act + Assert
    with pytest.raises(InvalidInput, match=message):
        party(session, george, **overrides)


def test_blank_optional_fields_are_stored_as_not_set(session: Session, new_user: NewUser) -> None:
    # Arrange
    george = new_user("George")

    # Act
    event = party(session, george, location="   ", notes="")

    # Assert
    assert (event.location, event.notes) == (None, None)


# --- list_my_events -------------------------------------------------------------


def test_list_my_events_shows_only_mine_soonest_first(
    session: Session, new_user: NewUser, add_guest: AddGuest
) -> None:
    # Arrange
    george, dana = new_user("George"), new_user("Dana")
    new_year = party(session, george, event_date="2026-12-31")
    birthday = party(session, dana, title="Dana's birthday", event_date="2026-12-10")
    party(session, dana, title="Not George's", event_date="2026-12-01")
    add_guest(birthday.id, george)

    # Act
    mine = events.list_my_events(session, george)

    # Assert
    assert [(e.event.id, e.role) for e in mine] == [
        (birthday.id, Role.GUEST),
        (new_year.id, Role.HOST),
    ]


def test_list_my_events_is_empty_for_a_new_user(session: Session, new_user: NewUser) -> None:
    # Arrange
    alex = new_user("Alex")

    # Act
    mine = events.list_my_events(session, alex)

    # Assert
    assert mine == []


# --- get_event ------------------------------------------------------------------


def test_get_event_summary_for_a_guest(
    session: Session, new_user: NewUser, add_guest: AddGuest
) -> None:
    # Arrange
    george, dana = new_user("George"), new_user("Dana")
    event = party(session, george)
    add_guest(event.id, dana)

    # Act
    summary = events.get_event(session, dana, event.id)

    # Assert
    assert (summary.event.id, summary.my_role, summary.host_name, summary.member_count) == (
        event.id,
        Role.GUEST,
        "George",
        2,
    )


def test_non_member_and_missing_event_get_the_same_not_found(
    session: Session, new_user: NewUser
) -> None:
    # Arrange
    george, stranger = new_user("George"), new_user("Stranger")
    event = party(session, george)

    # Act
    with pytest.raises(NotFound) as not_member:
        events.get_event(session, stranger, event.id)
    with pytest.raises(NotFound) as missing:
        events.get_event(session, stranger, "evt_doesnt")

    # Assert - same wording, so IDs can't be probed (only the id differs)
    assert str(not_member.value).replace(event.id, "X") == str(missing.value).replace(
        "evt_doesnt", "X"
    )


# --- update_event ---------------------------------------------------------------


def test_host_updates_fields_and_empty_string_clears(session: Session, new_user: NewUser) -> None:
    # Arrange
    george = new_user("George")
    event = party(session, george, location="My place", budget="1500")

    # Act
    updated = events.update_event(
        session, george, event.id, title="NYE 2027", budget="2000", location=""
    )

    # Assert - unspecified fields keep their values
    assert (updated.title, updated.budget_minor, updated.location, updated.event_date) == (
        "NYE 2027",
        200000,
        None,
        date(2026, 12, 31),
    )


def test_host_can_update_every_field(session: Session, new_user: NewUser) -> None:
    # Arrange
    george = new_user("George")
    event = party(session, george)

    # Act - a real date object is accepted as well as "YYYY-MM-DD"
    updated = events.update_event(
        session,
        george,
        event.id,
        event_date=date(2027, 1, 1),
        location="Tel Aviv",
        currency="usd",
        notes="Bring warm clothes",
    )

    # Assert
    assert (updated.event_date, updated.location, updated.currency, updated.notes) == (
        date(2027, 1, 1),
        "Tel Aviv",
        "USD",
        "Bring warm clothes",
    )


# --- currency (decided 2026-12-01): only while there are no amounts ---------------------


@pytest.mark.parametrize("amount_in", ["event budget", "item estimate", "santa budget"])
def test_currency_cannot_change_once_amounts_exist(
    session: Session, new_user: NewUser, amount_in: str
) -> None:
    # Arrange - one amount somewhere in the event
    george = new_user("George")
    event = party(session, george, budget="1500" if amount_in == "event budget" else None)
    if amount_in == "item estimate":
        items.add_item(session, george, event.id, name="Wine", est_cost="120")
    if amount_in == "santa budget":
        santa.santa_setup(session, george, event.id, budget="100")

    # Act + Assert - ₪ amounts must never silently become $ amounts
    with pytest.raises(Conflict, match="Set the currency before adding prices"):
        events.update_event(session, george, event.id, currency="USD")


def test_currency_can_change_when_only_unpriced_items_exist(
    session: Session, new_user: NewUser
) -> None:
    # Arrange
    george = new_user("George")
    event = party(session, george)
    items.add_item(session, george, event.id, name="Salad")

    # Act
    updated = events.update_event(session, george, event.id, currency="USD")

    # Assert
    assert updated.currency == "USD"


def test_setting_the_same_currency_again_is_fine_with_amounts(
    session: Session, new_user: NewUser
) -> None:
    # Arrange
    george = new_user("George")
    event = party(session, george, budget="1500")

    # Act
    updated = events.update_event(session, george, event.id, currency="ils")

    # Assert
    assert updated.currency == "ILS"


def test_currency_can_change_when_the_same_update_removes_the_only_amount(
    session: Session, new_user: NewUser
) -> None:
    """Review E: the budget being removed in the same call doesn't block the change."""
    # Arrange
    george = new_user("George")
    event = party(session, george, budget="1500")

    # Act
    updated = events.update_event(session, george, event.id, budget="", currency="USD")

    # Assert
    assert (updated.currency, updated.budget_minor) == ("USD", None)


def test_event_budget_can_be_removed(session: Session, new_user: NewUser) -> None:
    # Arrange
    george = new_user("George")
    event = party(session, george, budget="1500")

    # Act
    updated = events.update_event(session, george, event.id, budget="")

    # Assert
    assert updated.budget_minor is None


def test_guest_cannot_update(session: Session, new_user: NewUser, add_guest: AddGuest) -> None:
    # Arrange
    george, dana = new_user("George"), new_user("Dana")
    event = party(session, george)
    add_guest(event.id, dana)

    # Act + Assert
    with pytest.raises(Forbidden, match="Only the host"):
        events.update_event(session, dana, event.id, title="Dana's party now")


def test_non_member_cannot_update(session: Session, new_user: NewUser) -> None:
    # Arrange
    george, stranger = new_user("George"), new_user("Stranger")
    event = party(session, george)

    # Act + Assert - NotFound, not Forbidden: strangers don't learn the event exists
    with pytest.raises(NotFound):
        events.update_event(session, stranger, event.id, title="Hacked")


def test_update_with_nothing_to_change_is_rejected(session: Session, new_user: NewUser) -> None:
    # Arrange
    george = new_user("George")
    event = party(session, george)

    # Act + Assert
    with pytest.raises(InvalidInput, match="Nothing to update"):
        events.update_event(session, george, event.id)


# --- get_event at a glance (M5 task 5.1) --------------------------------------------------


def test_get_event_counts_items_and_money(
    session: Session, new_user: NewUser, add_guest: AddGuest
) -> None:
    # Arrange - 4 items in every state; one without an estimate; George paid ₪100
    from eventer_mcp.services import expenses, items

    george, dana = new_user("George"), new_user("Dana")
    event = party(session, george)
    add_guest(event.id, dana)
    ids = [
        items.add_item(session, george, event.id, name=n, quantity=2, est_cost=c).view.item.id
        for n, c in (("A", "10"), ("B", "20"), ("C", "30"), ("D", None))
    ]
    items.claim_item(session, dana, ids[1], 1)  # partly claimed
    items.claim_item(session, dana, ids[2], 2)  # claimed
    items.mark_item_done(session, george, ids[3])  # done (host closes it)
    expenses.add_expense(session, george, event.id, amount="100", description="Ice")

    # Act
    summary = events.get_event(session, dana, event.id)

    # Assert
    assert summary.items == events.ItemStats(
        by_status={"open": 1, "partly_claimed": 1, "claimed": 1, "done": 1},
        est_total_minor=6000,
        unknown_costs=1,
    )
    assert (summary.spent_minor, summary.my_net_minor, summary.santa.set_up) == (
        10000,
        -5000,
        False,
    )

"""update_item, and consumption labels on items and members (fair splitting comes in M4)."""

from collections.abc import Callable

import pytest
from sqlmodel import Session

from eventer_mcp.errors import Conflict, Forbidden, InvalidInput
from eventer_mcp.labels import Label
from eventer_mcp.services import guests, invites, items

NewUser = Callable[[str], str]
NewEvent = Callable[[str], str]
AddGuest = Callable[[str, str], None]


@pytest.fixture
def party(
    session: Session, new_user: NewUser, new_event: NewEvent, add_guest: AddGuest
) -> dict[str, str]:
    george, dana, alex = new_user("George"), new_user("Dana"), new_user("Alex")
    event_id = new_event(george)
    add_guest(event_id, dana)
    add_guest(event_id, alex)
    return {"george": george, "dana": dana, "alex": alex, "event": event_id}


def test_item_labels_are_stored_and_shown(session: Session, party: dict[str, str]) -> None:
    # Arrange
    item_id = items.add_item(
        session, party["dana"], party["event"], name="Wine", contains=["Alcohol"]
    ).item.id

    # Act
    view = items.update_item(session, party["dana"], item_id, name="Red wine")

    # Assert - labels survive other updates
    assert (view.item.name, view.contains) == ("Red wine", {Label.ALCOHOL})


def test_update_every_field_and_clear(session: Session, party: dict[str, str]) -> None:
    # Arrange
    item_id = items.add_item(
        session,
        party["dana"],
        party["event"],
        name="Steak",
        unit="kg",
        category="Food",
        contains=["meat"],
        est_cost="200",
    ).item.id

    # Act
    view = items.update_item(
        session,
        party["dana"],
        item_id,
        quantity=3,
        unit="",
        category="BBQ",
        est_cost="250.50",
        contains=[],
    )

    # Assert
    item = view.item
    assert (item.quantity, item.unit, item.category, item.est_cost_minor, view.contains) == (
        3,
        None,
        "bbq",
        25050,
        frozenset(),
    )


def test_quantity_cannot_drop_below_claimed(session: Session, party: dict[str, str]) -> None:
    # Arrange
    item_id = items.add_item(
        session, party["george"], party["event"], name="Wine", quantity=4
    ).item.id
    items.claim_item(session, party["dana"], item_id, 3)

    # Act + Assert
    with pytest.raises(Conflict, match="3 of 'Wine' are already claimed"):
        items.update_item(session, party["george"], item_id, quantity=2)


def test_other_guest_cannot_update(session: Session, party: dict[str, str]) -> None:
    # Arrange
    item_id = items.add_item(session, party["dana"], party["event"], name="Chips").item.id

    # Act + Assert
    with pytest.raises(Forbidden, match="can change it"):
        items.update_item(session, party["alex"], item_id, name="Crisps")


def test_host_can_update_anyones_item(session: Session, party: dict[str, str]) -> None:
    # Arrange
    item_id = items.add_item(session, party["dana"], party["event"], name="Chips").item.id

    # Act
    view = items.update_item(session, party["george"], item_id, name="Crisps")

    # Assert
    assert view.item.name == "Crisps"


def test_update_item_needs_a_field(session: Session, party: dict[str, str]) -> None:
    # Arrange
    item_id = items.add_item(session, party["dana"], party["event"], name="Chips").item.id

    # Act + Assert
    with pytest.raises(InvalidInput, match="Nothing to update"):
        items.update_item(session, party["dana"], item_id)


def test_unknown_item_label_is_refused(session: Session, party: dict[str, str]) -> None:
    # Act + Assert
    with pytest.raises(InvalidInput, match="Unknown label 'nuts'"):
        items.add_item(session, party["dana"], party["event"], name="Cake", contains=["nuts"])


def test_member_excludes_set_on_join_and_updated(
    session: Session, party: dict[str, str], new_user: NewUser
) -> None:
    # Arrange
    maya = new_user("Maya")
    code = invites.create_invite(session, party["george"], party["event"]).invite.code
    invites.join_event(session, maya, code, dietary="vegetarian", excludes=["meat", "fish", "pork"])

    # Act - she starts eating fish
    guests.update_my_membership(session, maya, party["event"], excludes=["meat", "pork"])

    # Assert - visible to other members, next to the free-text dietary
    seen = {
        g.display_name: (g.dietary, g.excludes)
        for g in guests.list_guests(session, party["alex"], party["event"])
    }
    assert seen["Maya"] == ("vegetarian", {Label.MEAT, Label.PORK})


def test_rejoining_can_update_excludes(session: Session, party: dict[str, str]) -> None:
    # Arrange
    code = invites.create_invite(session, party["george"], party["event"]).invite.code
    invites.join_event(session, party["dana"], code)  # already a member (add_guest)

    # Act
    outcome = invites.join_event(session, party["dana"], code, excludes=["alcohol"])

    # Assert
    assert (outcome.already_member, outcome.membership.excludes) == (True, "alcohol")

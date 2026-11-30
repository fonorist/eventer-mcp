"""update_item, and consumption labels on items and members (fair splitting comes in M4)."""

import pytest
from sqlmodel import Session

from eventer_mcp.errors import Conflict, Forbidden, InvalidInput, NotFound
from eventer_mcp.labels import Label
from eventer_mcp.services import guests, invites, items

from .helpers import NewUser, Party


def test_item_labels_survive_other_updates(session: Session, party: Party) -> None:
    # Arrange
    item_id = items.add_item(
        session, party["dana"], party["event"], name="Wine", contains=["Alcohol"]
    ).view.item.id

    # Act
    view = items.update_item(session, party["dana"], item_id, name="Red wine")

    # Assert
    assert (view.item.name, view.contains) == ("Red wine", {Label.ALCOHOL})


def test_pork_also_counts_as_meat(session: Session, party: Party) -> None:
    # Act - so a vegetarian (excludes meat) never pays for bacon
    added = items.add_item(session, party["dana"], party["event"], name="Bacon", contains=["pork"])

    # Assert
    assert added.view.contains == {Label.PORK, Label.MEAT}


def test_update_every_field_and_clear(session: Session, party: Party) -> None:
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
    ).view.item.id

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


def test_quantity_cannot_drop_below_claimed(session: Session, party: Party) -> None:
    # Arrange
    item_id = items.add_item(
        session, party["george"], party["event"], name="Wine", quantity=4
    ).view.item.id
    items.claim_item(session, party["dana"], item_id, 3)

    # Act + Assert
    with pytest.raises(Conflict, match="3 of 'Wine' are already claimed"):
        items.update_item(session, party["george"], item_id, quantity=2)


def test_quantity_of_a_done_item_needs_reopening_first(session: Session, party: Party) -> None:
    # Arrange
    item_id = items.add_item(session, party["george"], party["event"], name="Ice").view.item.id
    items.mark_item_done(session, party["george"], item_id)

    # Act + Assert
    with pytest.raises(Conflict, match="reopen it before"):
        items.update_item(session, party["george"], item_id, quantity=3)


def test_other_guest_cannot_update(session: Session, party: Party) -> None:
    # Arrange
    item_id = items.add_item(session, party["dana"], party["event"], name="Chips").view.item.id

    # Act + Assert
    with pytest.raises(Forbidden, match="can change it"):
        items.update_item(session, party["alex"], item_id, name="Crisps")


def test_non_member_cannot_update(session: Session, party: Party, new_user: NewUser) -> None:
    # Arrange
    item_id = items.add_item(session, party["dana"], party["event"], name="Chips").view.item.id
    stranger = new_user("Stranger")

    # Act + Assert
    with pytest.raises(NotFound):
        items.update_item(session, stranger, item_id, name="Mine")


def test_host_can_update_anyones_item(session: Session, party: Party) -> None:
    # Arrange
    item_id = items.add_item(session, party["dana"], party["event"], name="Chips").view.item.id

    # Act
    view = items.update_item(session, party["george"], item_id, name="Crisps")

    # Assert
    assert view.item.name == "Crisps"


def test_every_update_bumps_updated_at(session: Session, party: Party) -> None:
    # Arrange
    item = items.add_item(session, party["dana"], party["event"], name="Chips").view.item
    before = item.updated_at

    # Act
    view = items.update_item(session, party["dana"], item.id, est_cost="10")

    # Assert
    assert view.item.updated_at >= before


def test_update_item_needs_a_field(session: Session, party: Party) -> None:
    # Arrange
    item_id = items.add_item(session, party["dana"], party["event"], name="Chips").view.item.id

    # Act + Assert
    with pytest.raises(InvalidInput, match="Nothing to update"):
        items.update_item(session, party["dana"], item_id)


def test_unknown_item_label_is_refused(session: Session, party: Party) -> None:
    # Act + Assert
    with pytest.raises(InvalidInput, match="Unknown label 'nuts'"):
        items.add_item(session, party["dana"], party["event"], name="Cake", contains=["nuts"])


def test_member_excludes_set_on_join_and_updated(
    session: Session, party: Party, new_user: NewUser
) -> None:
    # Arrange
    maya = new_user("Maya")
    code = invites.create_invite(session, party["george"], party["event"]).invite.code
    invites.join_event(session, maya, code, dietary="vegetarian", excludes=["meat", "fish", "pork"])
    guests.update_my_membership(session, maya, party["event"], excludes=["meat", "pork"])

    # Act
    seen = {
        g.display_name: (g.dietary, g.excludes)
        for g in guests.list_guests(session, party["alex"], party["event"])
    }

    # Assert - visible to other members (decided), next to the free-text dietary
    assert seen["Maya"] == ("vegetarian", {Label.MEAT, Label.PORK})


def test_people_who_avoid_pork_are_not_assumed_vegetarian(session: Session, party: Party) -> None:
    # Act - the pork -> meat rule applies to ITEMS only
    membership = guests.update_my_membership(
        session, party["dana"], party["event"], excludes=["pork"]
    )

    # Assert
    assert membership.excludes == "pork"


def test_rejoining_can_update_excludes(session: Session, party: Party) -> None:
    # Arrange
    code = invites.create_invite(session, party["george"], party["event"]).invite.code

    # Act - Dana is already a member (party fixture)
    outcome = invites.join_event(session, party["dana"], code, excludes=["alcohol"])

    # Assert
    assert (outcome.already_member, outcome.membership.excludes) == (True, "alcohol")

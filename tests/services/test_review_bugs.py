"""The three bugs from the M2 review, reproduced first (they fail before the fix)."""

from pathlib import Path

import pytest
from sqlmodel import Session

from eventer_mcp.db import init_db, make_engine, session_scope
from eventer_mcp.errors import Conflict
from eventer_mcp.models import Item, Membership, Role
from eventer_mcp.services import items, shopping
from eventer_mcp.services.events import create_event
from eventer_mcp.services.users import create_user

from .helpers import AddGuest, NewUser, Party


def test_claim_sees_a_quantity_change_committed_after_it_loaded_the_item(tmp_path: Path) -> None:
    """Bug 1: the claim loaded Wine x3, the host lowered it to 1 and committed, then the
    claim went on with its stale '3' and claimed 3 of 1."""
    # Arrange
    engine = make_engine(f"sqlite:///{(tmp_path / 'stale.db').as_posix()}")
    init_db(engine)
    with session_scope(engine) as s:
        george, dana = (create_user(s, n).user.id for n in ("George", "Dana"))
        event_id = create_event(s, george, title="Party", event_date="2026-12-31").id
        s.add(Membership(event_id=event_id, user_id=dana, role=Role.GUEST))
        item_id = items.add_item(s, george, event_id, name="Wine", quantity=3).view.item.id

    with Session(engine) as dana_session:
        stale_copy = dana_session.get(Item, item_id)  # noqa: F841 - keep it cached (quantity 3)
        with session_scope(engine) as host_session:
            items.update_item(host_session, george, item_id, quantity=1)

        # Act + Assert - the claim must use the fresh quantity (1), not the cached 3
        with pytest.raises(Conflict, match="Only 1 of 'Wine'"):
            items.claim_item(dana_session, dana, item_id, 3)


def test_people_with_the_same_name_get_separate_groups(
    session: Session, party: Party, new_user: NewUser, add_guest: AddGuest
) -> None:
    """Bug 2: two users both called "Dana" were merged into one group."""
    # Arrange
    other_dana = new_user("Dana")
    add_guest(party["event"], other_dana)
    item_id = items.add_item(
        session, party["george"], party["event"], name="Wine", quantity=2
    ).view.item.id
    items.claim_item(session, party["dana"], item_id, 1)
    items.claim_item(session, other_dana, item_id, 1)

    # Act
    result = shopping.shopping_list(session, party["george"], party["event"])

    # Assert - two person groups, told apart by user id
    people = [(g.kind, g.user_id) for g in result.groups if g.kind == "person"]
    assert sorted(people) == sorted([("person", party["dana"]), ("person", other_dana)])


def test_a_user_called_unclaimed_is_not_the_unclaimed_group(
    session: Session, party: Party, new_user: NewUser, add_guest: AddGuest
) -> None:
    """Bug 2b: a user named "Unclaimed" was counted as the unclaimed group."""
    # Arrange
    trickster = new_user("Unclaimed")
    add_guest(party["event"], trickster)
    item_id = items.add_item(session, party["george"], party["event"], name="Ice").view.item.id
    items.claim_item(session, trickster, item_id)

    # Act
    result = shopping.shopping_list(session, party["george"], party["event"])

    # Assert - nothing actually needs anyone
    assert ([g.kind for g in result.groups], result.open_items) == (["person"], 0)


def test_a_done_item_never_shows_as_still_needed(session: Session, party: Party) -> None:
    """Bug 3: done-but-not-fully-claimed items appeared under Unclaimed."""
    # Arrange - nobody claimed the ice; the host bought it himself and closes it
    item_id = items.add_item(
        session, party["dana"], party["event"], name="Ice", quantity=2
    ).view.item.id
    items.mark_item_done(session, party["george"], item_id)

    # Act
    result = shopping.shopping_list(session, party["george"], party["event"])

    # Assert - George is recorded as bringing it; nothing is open
    groups = [
        (g.kind, g.user_id, [(line.name, line.quantity) for line in g.lines]) for g in result.groups
    ]
    assert (groups, result.open_items) == ([("person", party["george"], [("Ice", 2)])], 0)

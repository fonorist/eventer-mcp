"""Regression tests: bugs found in code review, each reproduced BEFORE its fix.

Stale item after the lock, grouping by display name, done items shown as missing,
invite expiry vs event moves, estimate after closing, removing guests, safe retries.
"""

from datetime import timedelta
from pathlib import Path

import pytest
from sqlmodel import Session, select

from eventer_mcp.db import init_db, make_engine, session_scope
from eventer_mcp.errors import Conflict, NotFound
from eventer_mcp.models import Claim, Invite, Item, Membership, Role, utcnow
from eventer_mcp.services import invites, items, shopping
from eventer_mcp.services.events import create_event, update_event
from eventer_mcp.services.guests import remove_guest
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


def test_n1_moving_the_event_keeps_an_explicit_short_expiry(
    session: Session, new_user: NewUser
) -> None:
    # Arrange - the host deliberately made a 2-day code
    george = new_user("George")
    soon = (utcnow() + timedelta(days=10)).date().isoformat()
    event_id = create_event(session, george, title="Party", event_date=soon).id
    invite = invites.create_invite(session, george, event_id, expires_in_days=2).invite
    before = invite.expires_at

    # Act
    update_event(
        session, george, event_id, event_date=(utcnow() + timedelta(days=90)).date().isoformat()
    )

    # Assert - untouched
    assert invite.expires_at == before


def test_n2_closing_a_partly_claimed_item_shrinks_its_estimate(
    session: Session, party: Party
) -> None:
    # Arrange - Wine x3 for ₪120; only Dana's 1 bottle is needed in the end
    item_id = items.add_item(
        session, party["george"], party["event"], name="Wine", quantity=3, est_cost="120"
    ).view.item.id
    items.claim_item(session, party["dana"], item_id, 1)

    # Act
    view = items.mark_item_done(session, party["george"], item_id)

    # Assert - ₪40 for the one bottle, not ₪120
    assert (view.item.quantity, view.item.est_cost_minor) == (1, 4000)


def test_n3_removing_a_guest_drops_all_their_open_claims(session: Session, party: Party) -> None:
    # Arrange - claims on several items
    ids = [
        items.add_item(session, party["george"], party["event"], name=n).view.item.id
        for n in ("Ice", "Chips", "Cups")
    ]
    for item_id in ids:
        items.claim_item(session, party["dana"], item_id)

    # Act
    remove_guest(session, party["george"], party["event"], party["dana"])

    # Assert
    left = session.exec(select(Claim).where(Claim.user_id == party["dana"])).all()
    assert left == []


def test_n4_a_done_item_without_claims_does_not_break_the_list(
    session: Session, party: Party
) -> None:
    # Arrange - a state the services can't create today, but old data might hold
    item = items.add_item(
        session, party["george"], party["event"], name="Ice", est_cost="20"
    ).view.item
    item.done_at = utcnow()
    session.add(item)
    session.flush()

    # Act
    result = shopping.shopping_list(session, party["george"], party["event"])

    # Assert - the list still loads; the item needs nobody
    assert result.open_items == 0


def test_n5_retrying_take_everything_when_i_already_have_it_is_harmless(
    session: Session, party: Party
) -> None:
    # Arrange
    item_id = items.add_item(
        session, party["george"], party["event"], name="Ice", quantity=2
    ).view.item.id
    items.claim_item(session, party["dana"], item_id)

    # Act - the retry
    outcome = items.claim_item(session, party["dana"], item_id)

    # Assert
    assert (outcome.my_quantity, outcome.view.remaining) == (2, 0)


def test_n6_dropping_a_claim_i_never_had_is_harmless(session: Session, party: Party) -> None:
    # Arrange
    item_id = items.add_item(session, party["george"], party["event"], name="Ice").view.item.id

    # Act
    outcome = items.claim_item(session, party["dana"], item_id, 0)

    # Assert
    assert outcome.my_quantity == 0


def test_n7_guest_is_told_who_can_reduce_the_quantity(session: Session, party: Party) -> None:
    # Arrange
    item_id = items.add_item(
        session, party["george"], party["event"], name="Wine", quantity=3
    ).view.item.id
    items.claim_item(session, party["dana"], item_id, 1)

    # Act + Assert
    with pytest.raises(Conflict, match="the host or whoever added it"):
        items.mark_item_done(session, party["dana"], item_id)


def test_n8_a_done_item_must_be_reopened_before_deleting(session: Session, party: Party) -> None:
    # Arrange
    item_id = items.add_item(session, party["george"], party["event"], name="Ice").view.item.id
    items.mark_item_done(session, party["george"], item_id)

    # Act + Assert
    with pytest.raises(Conflict, match="reopen it first"):
        items.delete_item(session, party["george"], item_id)


def test_n1_default_expiry_invites_still_follow_the_event(
    session: Session, new_user: NewUser
) -> None:
    # Arrange
    george = new_user("George")
    soon = (utcnow() + timedelta(days=31)).date().isoformat()
    event_id = create_event(session, george, title="Party", event_date=soon).id
    invite = invites.create_invite(session, george, event_id).invite
    new_date = (utcnow() + timedelta(days=60)).date()

    # Act
    update_event(session, george, event_id, event_date=new_date.isoformat())

    # Assert
    stored = session.get(Invite, invite.code)
    assert stored is not None and stored.expires_at.date() == new_date + timedelta(days=2)


def test_reopening_drops_claims_of_people_no_longer_in_the_event(
    session: Session, party: Party
) -> None:
    # Arrange - Dana brought the wine, then was removed (her claim on the done item stays)
    item_id = items.add_item(session, party["george"], party["event"], name="Wine").view.item.id
    items.claim_item(session, party["dana"], item_id)
    items.mark_item_done(session, party["dana"], item_id)
    remove_guest(session, party["george"], party["event"], party["dana"])

    # Act
    view = items.reopen_item(session, party["george"], item_id)

    # Assert - her unit is open again; nobody is stuck with an ex-guest's claim
    assert (view.claims, view.remaining) == ([], 1)


def test_dropping_a_claim_i_never_had_says_so(session: Session, party: Party) -> None:
    # Arrange
    item_id = items.add_item(session, party["george"], party["event"], name="Ice").view.item.id

    # Act
    outcome = items.claim_item(session, party["dana"], item_id, 0)

    # Assert - harmless, and the caller can tell nothing changed
    assert (outcome.my_quantity, outcome.had_claim) == (0, False)


def test_claim_made_while_the_guest_is_being_removed_leaves_nothing_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Race (PLAN 6.1): Dana's claim checked "is Dana a member?", then the host removed
    her (dropping her claims) and committed, then the claim was written - a claim by
    someone no longer in the event. The claim must re-check membership under a lock."""
    # Arrange - real database file, two sessions, like two requests at once
    engine = make_engine(f"sqlite:///{(tmp_path / 'race.db').as_posix()}")
    init_db(engine)
    with session_scope(engine) as s:
        george, dana = (create_user(s, n).user.id for n in ("George", "Dana"))
        event_id = create_event(s, george, title="Party", event_date="2026-12-31").id
        s.add(Membership(event_id=event_id, user_id=dana, role=Role.GUEST))
        item_id = items.add_item(s, george, event_id, name="Wine", quantity=2).view.item.id

    real_get_item = items._get_item  # pyright: ignore[reportPrivateUsage]

    def removed_right_after_the_check(
        session: Session, actor_id: str, item: str
    ) -> tuple[Item, Membership]:
        found = real_get_item(session, actor_id, item)  # Dana passes the membership check...
        with session_scope(engine) as host_session:  # ...then the host removes her
            remove_guest(host_session, george, event_id, dana)
        return found

    monkeypatch.setattr(items, "_get_item", removed_right_after_the_check)

    # Act + Assert - the claim notices she's gone
    with Session(engine) as dana_session, pytest.raises(NotFound):
        items.claim_item(dana_session, dana, item_id, 1)
        dana_session.commit()

    # Assert - and no claim of hers was left behind
    with Session(engine) as check_session:
        assert check_session.exec(select(Claim).where(Claim.user_id == dana)).all() == []

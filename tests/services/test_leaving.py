"""Leaving an event (guests.leave_event) and the admin "forget": users.end_access (the
token dies, committed first) then guests.leave_all (out of every guest event).

Decided 2026-12-22 (George): leaving is FINAL like a removal; a drawn Santa round gets
a fresh circle; forgetting someone who hosts an event is refused with nothing changed;
a forgotten user's name stays in the books.
"""

import pytest
from pytest_check import check
from sqlmodel import Session, select

from eventer_mcp.errors import Conflict, Forbidden, InvalidInput, NotFound
from eventer_mcp.models import Claim, Membership, RemovedGuest, SantaPair
from eventer_mcp.services import balances, expenses, guests, invites, items, santa
from eventer_mcp.services.events import list_my_events
from eventer_mcp.services.users import (
    create_user,
    end_access,
    find_user_by_token,
    list_users,
    rotate_token,
)

from .helpers import AddGuest, NewEvent, NewUser, Party


def _pairs(session: Session, event_id: str) -> dict[str, str]:
    rows = session.exec(select(SantaPair).where(SantaPair.event_id == event_id)).all()
    return {p.giver_id: p.receiver_id for p in rows}


def test_a_guest_leaves_and_the_event_is_gone_for_them(session: Session, party: Party) -> None:
    # Act
    guests.leave_event(session, party["dana"], party["event"])

    # Assert - gone from her list, gone from the host's guest list
    seen_by_host = [g.user_id for g in guests.list_guests(session, party["george"], party["event"])]
    with check:
        assert list_my_events(session, party["dana"]) == []
    with check:
        assert seen_by_host == [party["george"], party["alex"]]


def test_leaving_drops_my_claims_so_the_item_is_open_again(session: Session, party: Party) -> None:
    # Arrange
    item = items.add_item(session, party["george"], party["event"], name="Wine", quantity=2)
    items.claim_item(session, party["dana"], item.view.item.id, 2)

    # Act
    guests.leave_event(session, party["dana"], party["event"])

    # Assert
    assert session.exec(select(Claim).where(Claim.user_id == party["dana"])).all() == []


def test_leaving_is_final_and_join_says_why(session: Session, party: Party) -> None:
    # Arrange
    code = invites.create_invite(session, party["george"], party["event"]).invite.code
    guests.leave_event(session, party["dana"], party["event"])

    # Act + Assert - not "the host removed you": she left herself
    with pytest.raises(Forbidden, match="You left this event"):
        invites.join_event(session, party["dana"], code)


def test_a_removal_still_says_the_host_removed_you(session: Session, party: Party) -> None:
    """Project 2 matches this exact text (front.REFUSALS) - it must not change."""
    # Arrange
    code = invites.create_invite(session, party["george"], party["event"]).invite.code
    guests.remove_guest(session, party["george"], party["event"], party["dana"])

    # Act + Assert
    with pytest.raises(Forbidden) as refused:
        invites.join_event(session, party["dana"], code)
    assert str(refused.value) == "The host removed you from this event, so you can't rejoin it."


def test_leaving_is_recorded_as_left_and_removal_as_removed(session: Session, party: Party) -> None:
    # Act
    guests.leave_event(session, party["dana"], party["event"])
    guests.remove_guest(session, party["george"], party["event"], party["alex"])

    # Assert
    rows = session.exec(select(RemovedGuest).where(RemovedGuest.event_id == party["event"])).all()
    assert {r.user_id: r.left_themselves for r in rows} == {
        party["dana"]: True,
        party["alex"]: False,
    }


def test_the_host_cannot_leave(session: Session, party: Party) -> None:
    # Act + Assert
    with pytest.raises(InvalidInput, match="host can't leave"):
        guests.leave_event(session, party["george"], party["event"])
    assert [e.event.id for e in list_my_events(session, party["george"])] == [party["event"]]


def test_someone_not_in_the_event_cannot_leave_it(
    session: Session, party: Party, new_user: NewUser
) -> None:
    # Arrange
    stranger = new_user("Stranger")

    # Act + Assert - the usual "not found": no probing of event ids
    with pytest.raises(NotFound, match="not found"):
        guests.leave_event(session, stranger, party["event"])


def test_leaving_twice_says_not_found(session: Session, party: Party) -> None:
    # Arrange
    guests.leave_event(session, party["dana"], party["event"])

    # Act + Assert
    with pytest.raises(NotFound):
        guests.leave_event(session, party["dana"], party["event"])


def test_my_money_stays_in_the_books_after_leaving(session: Session, party: Party) -> None:
    # Arrange - Dana paid 90 for all three
    expenses.add_expense(session, party["dana"], party["event"], amount="90", description="Cake")

    # Act
    left = guests.leave_event(session, party["dana"], party["event"])

    # Assert - she's still owed 60, and settle-up still shows her (not in the event)
    books = balances.settle_up(session, party["george"], party["event"])
    dana = next(b for b in books.balances if b.user_id == party["dana"])
    with check:
        assert left.net_minor == 6000
    with check:
        assert (dana.net_minor, dana.in_event) == (6000, False)


def test_leaving_a_drawn_round_gives_everyone_else_a_fresh_circle(
    session: Session, party: Party, new_user: NewUser, add_guest: AddGuest
) -> None:
    # Arrange - four people drawn
    maya = new_user("Maya")
    add_guest(party["event"], maya)
    santa.santa_setup(session, party["george"], party["event"])
    santa.santa_draw(session, party["george"], party["event"])

    # Act
    left = guests.leave_event(session, party["dana"], party["event"])

    # Assert - a full circle of the three still taking part, Dana nowhere in it
    pairs = _pairs(session, party["event"])
    still_in = {party["george"], party["alex"], maya}
    with check:
        assert left.santa_redraw == "redrawn"
    with check:
        assert (set(pairs), set(pairs.values())) == (still_in, still_in)


# --- the admin "forget": end_access + leave_all -------------------------------------


def test_forget_takes_the_user_out_of_every_event_and_kills_the_token(
    session: Session, new_user: NewUser, new_event: NewEvent, add_guest: AddGuest
) -> None:
    # Arrange - Dana is a guest at two parties
    dana_new = create_user(session, "Dana")
    dana = dana_new.user.id
    events = sorted([new_event(new_user("George")), new_event(new_user("Maya"))])
    for event_id in events:
        add_guest(event_id, dana)

    # Act
    end_access(session, dana)
    left = guests.leave_all(session, dana)

    # Assert
    with check:
        assert [d.event_id for d in left] == events
    with check:
        assert list_my_events(session, dana) == []
    with check:
        assert find_user_by_token(session, dana_new.token) is None


def test_forget_refuses_a_host_and_changes_nothing(
    session: Session, new_user: NewUser, new_event: NewEvent, add_guest: AddGuest
) -> None:
    # Arrange - Dana hosts one party and is a guest at another
    dana_new = create_user(session, "Dana")
    dana = dana_new.user.id
    hers = new_event(dana)
    other = new_event(new_user("George"))
    add_guest(other, dana)

    # Act + Assert
    with pytest.raises(Conflict) as refused:
        end_access(session, dana)

    # Assert - names her event; still in both; her token still works; not marked
    memberships = session.exec(select(Membership.event_id).where(Membership.user_id == dana)).all()
    with check:
        assert hers in str(refused.value)
    with check:
        assert sorted(memberships) == sorted([hers, other])
    with check:
        assert find_user_by_token(session, dana_new.token) is not None
    with check:
        assert dana_new.user.forgotten_at is None


def test_forget_twice_is_harmless(session: Session, party: Party) -> None:
    # Arrange
    end_access(session, party["dana"])
    guests.leave_all(session, party["dana"])

    # Act
    end_access(session, party["dana"])
    again = guests.leave_all(session, party["dana"])

    # Assert
    assert again == []


def test_forget_an_unknown_user_says_not_found(session: Session) -> None:
    # Act + Assert
    with pytest.raises(NotFound):
        end_access(session, "usr_nobody")


def test_a_forgotten_users_access_cannot_come_back(session: Session, party: Party) -> None:
    """Review of PR #9: rotate-token used to hand a forgotten user a working token."""
    # Arrange
    end_access(session, party["dana"])

    # Act + Assert
    with pytest.raises(Conflict, match="was forgotten"):
        rotate_token(session, party["dana"])


def test_user_list_marks_forgotten_users(session: Session, party: Party) -> None:
    # Arrange
    end_access(session, party["dana"])

    # Act
    rows = {row.id: row.forgotten for row in list_users(session)}

    # Assert
    assert rows == {party["george"]: False, party["dana"]: True, party["alex"]: False}


def test_forget_keeps_the_name_in_the_books(session: Session, party: Party) -> None:
    """Decided 2026-12-22: the others still need to see who owes whom."""
    # Arrange - Dana paid 90 for the three of them
    expenses.add_expense(session, party["dana"], party["event"], amount="90", description="Cake")

    # Act
    end_access(session, party["dana"])
    guests.leave_all(session, party["dana"])

    # Assert
    books = balances.settle_up(session, party["george"], party["event"])
    assert [(b.name, b.in_event) for b in books.balances if b.user_id == party["dana"]] == [
        ("Dana", False)
    ]


def test_join_tells_who_the_host_is(session: Session, party: Party, new_user: NewUser) -> None:
    # Arrange
    code = invites.create_invite(session, party["george"], party["event"]).invite.code
    eli = new_user("Eli")

    # Act
    joined = invites.join_event(session, eli, code)

    # Assert
    assert joined.host_user_id == party["george"]


def test_join_again_tells_who_the_host_is_too(session: Session, party: Party) -> None:
    # Arrange
    code = invites.create_invite(session, party["george"], party["event"]).invite.code

    # Act - Dana is already in
    again = invites.join_event(session, party["dana"], code)

    # Assert
    assert (again.already_member, again.host_user_id) == (True, party["george"])

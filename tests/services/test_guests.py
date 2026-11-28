from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from sqlmodel import Session

from eventer_mcp.errors import Forbidden, InvalidInput, NotFound
from eventer_mcp.models import Membership
from eventer_mcp.services import guests
from eventer_mcp.services.events import list_my_events

NewUser = Callable[[str], str]
NewEvent = Callable[[str], str]
AddGuest = Callable[[str, str], None]


def test_list_guests_host_first_then_joining_order(
    session: Session, new_user: NewUser, new_event: NewEvent
) -> None:
    # Arrange - explicit join times: two guests joining in the SAME instant must still
    # come back in a stable order (Windows clocks often repeat the same microsecond)
    george, dana, alex, maya = (new_user(n) for n in ("George", "Dana", "Alex", "Maya"))
    event_id = new_event(george)
    same_moment = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)
    for user_id, joined in [(dana, same_moment), (maya, same_moment + timedelta(hours=1))]:
        session.add(Membership(event_id=event_id, user_id=user_id, joined_at=joined))
    session.add(Membership(event_id=event_id, user_id=alex, joined_at=same_moment))
    session.flush()

    # Act - asked 5 times: the answer must never change
    orders = [[g.user_id for g in guests.list_guests(session, alex, event_id)] for _ in range(5)]

    # Assert - host, then the two same-moment guests by id, then Maya
    tied = sorted([dana, alex])
    assert orders == [[george, *tied, maya]] * 5


def test_non_member_cannot_list_guests(
    session: Session, new_user: NewUser, new_event: NewEvent
) -> None:
    # Arrange
    george, stranger = new_user("George"), new_user("Stranger")
    event_id = new_event(george)

    # Act + Assert
    with pytest.raises(NotFound):
        guests.list_guests(session, stranger, event_id)


def test_update_my_membership_sets_and_clears(
    session: Session, new_user: NewUser, new_event: NewEvent, add_guest: AddGuest
) -> None:
    # Arrange
    george, dana = new_user("George"), new_user("Dana")
    event_id = new_event(george)
    add_guest(event_id, dana)
    guests.update_my_membership(session, dana, event_id, dietary="vegetarian", notes="late")

    # Act
    membership = guests.update_my_membership(session, dana, event_id, notes="")

    # Assert - dietary untouched, notes cleared
    assert (membership.dietary, membership.notes) == ("vegetarian", None)


def test_update_my_membership_needs_a_field(
    session: Session, new_user: NewUser, new_event: NewEvent
) -> None:
    # Arrange
    george = new_user("George")
    event_id = new_event(george)

    # Act + Assert
    with pytest.raises(InvalidInput, match="Nothing to update"):
        guests.update_my_membership(session, george, event_id)


def test_host_removes_a_guest(
    session: Session, new_user: NewUser, new_event: NewEvent, add_guest: AddGuest
) -> None:
    # Arrange
    george, dana = new_user("George"), new_user("Dana")
    event_id = new_event(george)
    add_guest(event_id, dana)

    # Act
    guests.remove_guest(session, george, event_id, dana)

    # Assert
    assert list_my_events(session, dana) == []


def test_removed_guest_can_no_longer_see_the_event(
    session: Session, new_user: NewUser, new_event: NewEvent, add_guest: AddGuest
) -> None:
    # Arrange
    george, dana = new_user("George"), new_user("Dana")
    event_id = new_event(george)
    add_guest(event_id, dana)
    guests.remove_guest(session, george, event_id, dana)

    # Act + Assert
    with pytest.raises(NotFound):
        guests.list_guests(session, dana, event_id)


def test_guest_cannot_remove_others(
    session: Session, new_user: NewUser, new_event: NewEvent, add_guest: AddGuest
) -> None:
    # Arrange
    george, dana, alex = new_user("George"), new_user("Dana"), new_user("Alex")
    event_id = new_event(george)
    add_guest(event_id, dana)
    add_guest(event_id, alex)

    # Act + Assert
    with pytest.raises(Forbidden):
        guests.remove_guest(session, dana, event_id, alex)


def test_host_cannot_remove_themselves(
    session: Session, new_user: NewUser, new_event: NewEvent
) -> None:
    # Arrange
    george = new_user("George")
    event_id = new_event(george)

    # Act + Assert
    with pytest.raises(InvalidInput, match="can't remove themselves"):
        guests.remove_guest(session, george, event_id, george)


def test_removing_someone_not_in_the_event(
    session: Session, new_user: NewUser, new_event: NewEvent
) -> None:
    # Arrange
    george, stranger = new_user("George"), new_user("Stranger")
    event_id = new_event(george)

    # Act + Assert
    with pytest.raises(NotFound, match="list_guests"):
        guests.remove_guest(session, george, event_id, stranger)


def test_notes_are_visible_only_to_host_and_the_guest(
    session: Session, new_user: NewUser, new_event: NewEvent, add_guest: AddGuest
) -> None:
    # Arrange
    george, dana, alex = new_user("George"), new_user("Dana"), new_user("Alex")
    event_id = new_event(george)
    add_guest(event_id, dana)
    add_guest(event_id, alex)
    guests.update_my_membership(session, dana, event_id, dietary="vegan", notes="allergic")

    # Act
    seen_by = {
        viewer: {
            g.user_id: (g.dietary, g.notes) for g in guests.list_guests(session, viewer, event_id)
        }[dana]
        for viewer in (george, dana, alex)
    }

    # Assert - dietary for everyone, notes only for the host and Dana herself
    assert seen_by == {
        george: ("vegan", "allergic"),
        dana: ("vegan", "allergic"),
        alex: ("vegan", None),
    }


def test_non_member_cannot_update_membership(
    session: Session, new_user: NewUser, new_event: NewEvent
) -> None:
    # Arrange
    george, stranger = new_user("George"), new_user("Stranger")
    event_id = new_event(george)

    # Act + Assert
    with pytest.raises(NotFound):
        guests.update_my_membership(session, stranger, event_id, dietary="vegan")


def test_non_member_cannot_remove_guests(
    session: Session, new_user: NewUser, new_event: NewEvent
) -> None:
    # Arrange
    george, stranger = new_user("George"), new_user("Stranger")
    event_id = new_event(george)

    # Act + Assert - NotFound: strangers don't learn the event exists
    with pytest.raises(NotFound):
        guests.remove_guest(session, stranger, event_id, george)


def test_update_my_membership_rejects_too_long_dietary(
    session: Session, new_user: NewUser, new_event: NewEvent
) -> None:
    # Arrange
    george = new_user("George")
    event_id = new_event(george)

    # Act + Assert
    with pytest.raises(InvalidInput, match="Dietary is too long"):
        guests.update_my_membership(session, george, event_id, dietary="x" * 201)

from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import pytest
from sqlmodel import Session

from eventer_mcp.db import init_db, make_engine, session_scope
from eventer_mcp.errors import Conflict, Forbidden, InvalidInput, NotFound
from eventer_mcp.models import Invite, Role, utcnow
from eventer_mcp.ratelimit import FailureLimiter
from eventer_mcp.services import invites
from eventer_mcp.services.events import create_event, list_my_events, update_event
from eventer_mcp.services.guests import remove_guest
from eventer_mcp.services.users import create_user

NewUser = Callable[[str], str]
NewEvent = Callable[[str], str]
AddGuest = Callable[[str, str], None]


# --- create_invite --------------------------------------------------------------


def test_host_creates_invite_with_limits(
    session: Session, new_user: NewUser, new_event: NewEvent
) -> None:
    # Arrange
    george = new_user("George")
    event_id = new_event(george)

    # Act
    invite = invites.create_invite(session, george, event_id, max_uses=10, expires_in_days=7).invite

    # Assert - "about 7 days": a range, because the clock may not have moved at all since
    # the invite was created (common on Windows) or may have moved a little
    expires_in = invite.expires_at - utcnow()
    about_7_days = timedelta(days=7) - timedelta(minutes=1) < expires_in <= timedelta(days=7)
    assert (len(invite.code), invite.event_id, invite.max_uses, invite.uses, about_7_days) == (
        8,
        event_id,
        10,
        0,
        True,
    )


def test_create_invite_returns_the_event_title(
    session: Session, new_user: NewUser, new_event: NewEvent
) -> None:
    # Arrange
    george = new_user("George")
    event_id = new_event(george)

    # Act
    created = invites.create_invite(session, george, event_id)

    # Assert - callers (tools, Project 2) need no second lookup
    assert created.event_title == "New Year party"


def _event_in(session: Session, host: str, days: int) -> str:
    """An event `days` from today - relative, so these tests never age."""
    when = (utcnow() + timedelta(days=days)).date().isoformat()
    return create_event(session, host, title="Party", event_date=when).id


def _valid_for(invite: Invite) -> timedelta:
    return invite.expires_at - utcnow()


def test_default_invite_stays_valid_through_a_later_event(
    session: Session, new_user: NewUser
) -> None:
    # Arrange - the real case: party in 31 days; 30 days would expire the day before
    george = new_user("George")
    event_id = _event_in(session, george, days=31)

    # Act
    invite = invites.create_invite(session, george, event_id).invite

    # Assert - valid until the end of the day AFTER the event (guests join late)
    event_end = invite.expires_at.date()
    assert event_end == (utcnow() + timedelta(days=31 + 2)).date()


def test_default_invite_for_a_soon_event_still_lasts_30_days(
    session: Session, new_user: NewUser
) -> None:
    # Arrange
    george = new_user("George")
    event_id = _event_in(session, george, days=3)

    # Act
    invite = invites.create_invite(session, george, event_id).invite

    # Assert - range, not .days: the clock may not have moved (Windows)
    assert timedelta(days=30) - timedelta(minutes=1) < _valid_for(invite) <= timedelta(days=30)


def test_default_invite_never_exceeds_the_maximum(session: Session, new_user: NewUser) -> None:
    # Arrange - an event two years away
    george = new_user("George")
    event_id = _event_in(session, george, days=730)

    # Act
    invite = invites.create_invite(session, george, event_id).invite

    # Assert
    assert _valid_for(invite) <= timedelta(days=365)


def test_explicit_expiry_wins_over_the_default(session: Session, new_user: NewUser) -> None:
    # Arrange
    george = new_user("George")
    event_id = _event_in(session, george, days=60)

    # Act
    invite = invites.create_invite(session, george, event_id, expires_in_days=2).invite

    # Assert
    assert timedelta(days=2) - timedelta(minutes=1) < _valid_for(invite) <= timedelta(days=2)


def test_guest_cannot_create_invite(
    session: Session, new_user: NewUser, new_event: NewEvent, add_guest: AddGuest
) -> None:
    # Arrange
    george, dana = new_user("George"), new_user("Dana")
    event_id = new_event(george)
    add_guest(event_id, dana)

    # Act + Assert
    with pytest.raises(Forbidden):
        invites.create_invite(session, dana, event_id)


@pytest.mark.parametrize(
    ("max_uses", "expires_in_days", "message"),
    [(0, 30, "max_uses"), (None, 0, "expires_in_days"), (None, 366, "expires_in_days")],
)
def test_create_invite_rejects_bad_limits(
    session: Session,
    new_user: NewUser,
    new_event: NewEvent,
    max_uses: int | None,
    expires_in_days: int,
    message: str,
) -> None:
    # Arrange
    george = new_user("George")
    event_id = new_event(george)

    # Act + Assert
    with pytest.raises(InvalidInput, match=message):
        invites.create_invite(
            session, george, event_id, max_uses=max_uses, expires_in_days=expires_in_days
        )


# --- join_event -----------------------------------------------------------------


def test_guest_joins_with_code_typed_loosely(
    session: Session, new_user: NewUser, new_event: NewEvent
) -> None:
    # Arrange
    george, dana = new_user("George"), new_user("Dana")
    event_id = new_event(george)
    code = invites.create_invite(session, george, event_id).invite.code
    typed = f" {code[:4].lower()}-{code[4:].lower()} "  # e.g. " x7k2-p9ab "

    # Act
    result = invites.join_event(session, dana, typed, dietary="vegetarian")

    # Assert
    my_events = [e.event.id for e in list_my_events(session, dana)]
    assert (
        result.event.id,
        result.already_member,
        result.membership.role,
        result.membership.dietary,
        my_events,
    ) == (event_id, False, Role.GUEST, "vegetarian", [event_id])


def test_joining_twice_is_harmless_and_spends_no_use(
    session: Session, new_user: NewUser, new_event: NewEvent
) -> None:
    # Arrange
    george, dana = new_user("George"), new_user("Dana")
    event_id = new_event(george)
    code = invites.create_invite(session, george, event_id, max_uses=1).invite.code
    invites.join_event(session, dana, code)

    # Act - the invite is now full, but Dana is already in
    result = invites.join_event(session, dana, code, dietary="vegan")

    # Assert
    invite = session.get(Invite, code)
    assert invite is not None
    assert (result.already_member, result.membership.dietary, invite.uses) == (True, "vegan", 1)


def test_existing_member_with_expired_code_is_still_harmless(
    session: Session, new_user: NewUser, new_event: NewEvent
) -> None:
    # Arrange
    george, dana = new_user("George"), new_user("Dana")
    invite = invites.create_invite(session, george, new_event(george), expires_in_days=1).invite
    invites.join_event(session, dana, invite.code)
    invite.expires_at = utcnow() - timedelta(minutes=1)
    session.add(invite)
    session.flush()

    # Act
    result = invites.join_event(session, dana, invite.code)

    # Assert - "already in", not "expired"
    assert result.already_member is True


def test_removed_guest_cannot_rejoin_with_the_same_code(
    session: Session, new_user: NewUser, new_event: NewEvent
) -> None:
    # Arrange
    george, dana = new_user("George"), new_user("Dana")
    event_id = new_event(george)
    code = invites.create_invite(session, george, event_id).invite.code
    invites.join_event(session, dana, code)
    remove_guest(session, george, event_id, dana)

    # Act + Assert
    with pytest.raises(Forbidden, match="removed you"):
        invites.join_event(session, dana, code)


def test_too_long_dietary_is_rejected(
    session: Session, new_user: NewUser, new_event: NewEvent
) -> None:
    # Arrange
    george, dana = new_user("George"), new_user("Dana")
    code = invites.create_invite(session, george, new_event(george)).invite.code

    # Act + Assert
    with pytest.raises(InvalidInput, match="Dietary is too long"):
        invites.join_event(session, dana, code, dietary="x" * 201)


def test_unknown_code_is_rejected(session: Session, new_user: NewUser) -> None:
    # Arrange
    dana = new_user("Dana")

    # Act + Assert
    with pytest.raises(NotFound, match="isn't valid"):
        invites.join_event(session, dana, "ZZZZZZZZ")


def test_expired_code_is_rejected(session: Session, new_user: NewUser, new_event: NewEvent) -> None:
    # Arrange
    george, dana = new_user("George"), new_user("Dana")
    invite = invites.create_invite(session, george, new_event(george), expires_in_days=1).invite
    invite.expires_at = utcnow() - timedelta(minutes=1)  # pretend a day has passed
    session.add(invite)
    session.flush()

    # Act + Assert
    with pytest.raises(Conflict, match="expired"):
        invites.join_event(session, dana, invite.code)


def test_used_up_code_is_rejected(session: Session, new_user: NewUser, new_event: NewEvent) -> None:
    # Arrange
    george, dana, alex = new_user("George"), new_user("Dana"), new_user("Alex")
    code = invites.create_invite(session, george, new_event(george), max_uses=1).invite.code
    invites.join_event(session, dana, code)

    # Act + Assert
    with pytest.raises(Conflict, match="used up"):
        invites.join_event(session, alex, code)


def test_last_spot_cannot_be_taken_twice_at_the_same_time(tmp_path: Path) -> None:
    """The race from the design: two guests both see '1 spot left'.

    Two separate sessions (= two connections, like two simultaneous requests) on a
    real database file. Alex's session loads the invite while it still has a spot,
    then Dana joins and commits first. Alex's stale copy says '0 uses', but the
    atomic UPDATE checks the real count in the database and refuses.
    """
    # Arrange
    engine = make_engine(f"sqlite:///{(tmp_path / 'race.db').as_posix()}")
    init_db(engine)
    with session_scope(engine) as s:
        george = create_user(s, "George").user.id
        dana = create_user(s, "Dana").user.id
        alex = create_user(s, "Alex").user.id
        event_id = create_event(s, george, title="Party", event_date="2026-12-31").id
        code = invites.create_invite(s, george, event_id, max_uses=1).invite.code

    with Session(engine) as alex_session:
        # Alex's session loads the invite (1 spot left). Keep the reference: the session
        # only holds objects weakly, and without it the stale copy would be dropped
        # and silently reloaded - and the race would never happen.
        stale_copy = alex_session.get(Invite, code)  # noqa: F841
        with session_scope(engine) as dana_session:
            invites.join_event(dana_session, dana, code)  # Dana takes it and commits

        # Act + Assert
        with pytest.raises(Conflict, match="used up"):
            invites.join_event(alex_session, alex, code)


def test_moving_the_event_later_extends_active_invites(session: Session, new_user: NewUser) -> None:
    # Arrange - invite made for a party in 31 days
    george = new_user("George")
    event_id = _event_in(session, george, days=31)
    invite = invites.create_invite(session, george, event_id).invite
    new_date = (utcnow() + timedelta(days=60)).date()

    # Act
    update_event(session, george, event_id, event_date=new_date.isoformat())

    # Assert - still valid through the day after the NEW date
    assert invite.expires_at.date() == new_date + timedelta(days=2)


def test_moving_the_event_never_shortens_or_revives_invites(
    session: Session, new_user: NewUser
) -> None:
    # Arrange - one long invite, one already expired
    george = new_user("George")
    event_id = _event_in(session, george, days=31)
    long_one = invites.create_invite(session, george, event_id, expires_in_days=300).invite
    expired = invites.create_invite(session, george, event_id, expires_in_days=1).invite
    expired.expires_at = utcnow() - timedelta(days=1)
    session.add(expired)
    session.flush()
    long_before, expired_before = long_one.expires_at, expired.expires_at

    # Act
    update_event(
        session, george, event_id, event_date=(utcnow() + timedelta(days=40)).date().isoformat()
    )

    # Assert
    assert (long_one.expires_at, expired.expires_at) == (long_before, expired_before)


# --- wrong invite codes are limited (PLAN 6.1) -------------------------------------------


@pytest.fixture
def fresh_limit(monkeypatch: pytest.MonkeyPatch) -> FailureLimiter:
    """A fresh counter per test (the real one lives for the whole process), on a clock
    that stands still - so "try again in 60 minutes" is exact on every machine."""
    limiter = FailureLimiter(invites.WRONG_CODES_PER_HOUR, window_seconds=3600, clock=lambda: 0.0)
    monkeypatch.setattr(invites, "wrong_codes", limiter)
    return limiter


def test_after_ten_wrong_codes_even_a_right_one_must_wait(
    session: Session, new_user: NewUser, new_event: NewEvent, fresh_limit: FailureLimiter
) -> None:
    # Arrange - Dana types 10 made-up codes
    george, dana = new_user("George"), new_user("Dana")
    code = invites.create_invite(session, george, new_event(george)).invite.code
    for _ in range(invites.WRONG_CODES_PER_HOUR):
        with pytest.raises(NotFound):
            invites.join_event(session, dana, "WRONGCOD")

    # Act + Assert - the 11th try is refused before the code is even looked at
    with pytest.raises(Conflict, match=r"Too many wrong invite codes\. Try again in 60 minute"):
        invites.join_event(session, dana, code)


def test_expired_codes_do_not_count_as_guesses(
    session: Session, new_user: NewUser, new_event: NewEvent, fresh_limit: FailureLimiter
) -> None:
    # Arrange - 10 tries with a REAL code that has expired
    george, dana = new_user("George"), new_user("Dana")
    old = invites.create_invite(session, george, new_event(george), expires_in_days=1).invite
    old.expires_at = utcnow() - timedelta(minutes=1)
    session.add(old)
    session.flush()
    for _ in range(invites.WRONG_CODES_PER_HOUR):
        with pytest.raises(Conflict, match="expired"):
            invites.join_event(session, dana, old.code)

    # Act - the host sends a new code
    fresh = invites.create_invite(session, george, old.event_id).invite.code
    result = invites.join_event(session, dana, fresh)

    # Assert
    assert result.already_member is False


def test_one_persons_wrong_codes_do_not_block_another(
    session: Session, new_user: NewUser, new_event: NewEvent, fresh_limit: FailureLimiter
) -> None:
    # Arrange
    george, dana, alex = new_user("George"), new_user("Dana"), new_user("Alex")
    code = invites.create_invite(session, george, new_event(george)).invite.code
    for _ in range(invites.WRONG_CODES_PER_HOUR):
        fresh_limit.record_failure(dana)

    # Act
    result = invites.join_event(session, alex, code)

    # Assert
    assert result.already_member is False

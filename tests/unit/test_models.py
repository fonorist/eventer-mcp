"""Storage-level tests: tables, keys, constraints and timestamps (no business rules)."""

from datetime import UTC, date, datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, StatementError
from sqlmodel import Session, select

from eventer_mcp.models import Event, Invite, Membership, Role, User, UTCDateTime, utcnow


def make_user(session: Session, name: str = "George", token_hash: str | None = None) -> User:
    user = User(display_name=name, token_hash=token_hash or f"hash-{name}")
    session.add(user)
    session.flush()  # send the INSERT now so constraint errors appear here
    return user


def make_event(session: Session, host: User) -> Event:
    event = Event(title="New Year party", event_date=date(2026, 12, 31))
    session.add(event)
    session.add(Membership(event_id=event.id, user_id=host.id, role=Role.HOST))
    session.flush()
    return event


def test_user_gets_prefixed_id_and_utc_timestamp(session: Session) -> None:
    # Act
    user = make_user(session)

    # Assert
    assert (user.id[:4], user.created_at.tzinfo) == ("usr_", UTC)


def test_event_round_trips_with_defaults(session: Session) -> None:
    # Arrange
    host = make_user(session)
    event_id = make_event(session, host).id
    session.commit()
    session.expunge_all()  # forget cached objects so the next read really hits the DB

    # Act
    loaded = session.get(Event, event_id)

    # Assert
    assert loaded is not None
    assert (loaded.title, loaded.event_date, loaded.currency, loaded.budget_minor) == (
        "New Year party",
        date(2026, 12, 31),
        "ILS",
        None,
    )


def test_timestamps_come_back_timezone_aware_from_sqlite(session: Session) -> None:
    # Arrange - SQLite would normally return a naive datetime here
    host = make_user(session)
    event = make_event(session, host)
    expires = utcnow() + timedelta(days=7)
    session.add(Invite(code="X7K2P9", event_id=event.id, created_by=host.id, expires_at=expires))
    session.commit()
    session.expunge_all()

    # Act
    invite = session.get(Invite, "X7K2P9")

    # Assert - aware, so comparing with utcnow() works instead of raising TypeError
    assert invite is not None and invite.expires_at is not None
    assert (invite.expires_at.tzinfo, invite.expires_at > utcnow()) == (UTC, True)


def test_other_timezones_are_stored_as_utc(session: Session) -> None:
    # Arrange - 02:00 in Israel (UTC+2) is 00:00 UTC
    host = make_user(session)
    event = make_event(session, host)
    israel_time = datetime(2026, 12, 31, 2, 0, tzinfo=timezone(timedelta(hours=2)))
    session.add(
        Invite(code="ABC234", event_id=event.id, created_by=host.id, expires_at=israel_time)
    )
    session.commit()
    session.expunge_all()

    # Act
    invite = session.get(Invite, "ABC234")

    # Assert
    assert invite is not None
    assert invite.expires_at == datetime(2026, 12, 31, 0, 0, tzinfo=UTC)


def test_naive_datetimes_are_refused(session: Session) -> None:
    # Arrange
    host = make_user(session)
    event = make_event(session, host)
    session.add(
        Invite(
            code="NAIVE2", event_id=event.id, created_by=host.id, expires_at=datetime(2026, 1, 1)
        )
    )

    # Act + Assert
    with pytest.raises(StatementError, match="timezone-aware"):
        session.flush()


def test_token_hash_must_be_unique(session: Session) -> None:
    # Arrange
    make_user(session, "George", token_hash="same")

    # Act + Assert
    with pytest.raises(IntegrityError):
        make_user(session, "Dana", token_hash="same")


def test_membership_needs_an_existing_user(session: Session) -> None:
    # Arrange
    event = make_event(session, make_user(session))
    session.add(Membership(event_id=event.id, user_id="usr_nobody"))

    # Act + Assert - foreign keys are enforced (db.py turns them on for SQLite)
    with pytest.raises(IntegrityError):
        session.flush()


def test_only_one_host_per_event(session: Session) -> None:
    # Arrange
    event = make_event(session, make_user(session))
    dana = make_user(session, "Dana")
    session.add(Membership(event_id=event.id, user_id=dana.id, role=Role.HOST))

    # Act + Assert - partial unique index "one_host_per_event"
    with pytest.raises(IntegrityError):
        session.flush()


def test_only_one_local_user(session: Session) -> None:
    # Arrange
    session.add(User(display_name="Me", token_hash="a", is_local=True))
    session.flush()
    session.add(User(display_name="Me", token_hash="b", is_local=True))

    # Act + Assert - partial unique index "one_local_user"
    with pytest.raises(IntegrityError):
        session.flush()


def test_role_is_stored_as_its_plain_value(session: Session) -> None:
    # Arrange
    event = make_event(session, make_user(session))
    session.commit()

    # Act
    stored = session.connection().execute(text("SELECT role FROM membership")).scalar()

    # Assert - 'host', not the Python name 'HOST' (the index condition relies on it)
    assert (stored, event.id[:4]) == ("host", "evt_")


def test_user_cannot_join_the_same_event_twice(session: Session) -> None:
    # Arrange
    host = make_user(session)
    event = make_event(session, host)  # host is already a member
    event_id, host_id = event.id, host.id
    session.expunge_all()
    session.add(Membership(event_id=event_id, user_id=host_id))

    # Act + Assert - the primary key is the (event_id, user_id) pair
    with pytest.raises(IntegrityError):
        session.flush()


def test_membership_role_is_stored_and_loaded(session: Session) -> None:
    # Arrange
    host = make_user(session)
    dana = make_user(session, "Dana")
    event = make_event(session, host)  # adds George as host
    session.add(Membership(event_id=event.id, user_id=dana.id, dietary="vegetarian"))
    session.commit()
    session.expunge_all()

    # Act
    rows = session.exec(select(Membership).order_by(Membership.role)).all()

    # Assert - default role is guest
    assert [(m.role, m.dietary) for m in rows] == [(Role.GUEST, "vegetarian"), (Role.HOST, None)]


@pytest.mark.parametrize(
    ("max_uses", "uses"),
    [(0, 0), (None, -1)],
    ids=["max_uses_zero", "negative_uses"],
)
def test_database_rejects_impossible_invite_numbers(
    session: Session, max_uses: int | None, uses: int
) -> None:
    # Arrange
    host = make_user(session)
    event = make_event(session, host)
    session.add(
        Invite(
            code="BAD234",
            event_id=event.id,
            created_by=host.id,
            expires_at=utcnow(),
            max_uses=max_uses,
            uses=uses,
        )
    )

    # Act + Assert - CheckConstraint: the second line of defence after the services
    with pytest.raises(IntegrityError):
        session.flush()


def test_database_rejects_negative_budget(session: Session) -> None:
    # Arrange
    session.add(Event(title="X", event_date=date(2026, 12, 31), budget_minor=-1))

    # Act + Assert
    with pytest.raises(IntegrityError):
        session.flush()


def test_aware_values_from_postgres_are_converted_to_utc() -> None:
    # Arrange - Postgres returns aware datetimes, possibly in the server's timezone
    from_db = datetime(2026, 12, 31, 2, 0, tzinfo=timezone(timedelta(hours=2)))

    # Act
    result = UTCDateTime().process_result_value(from_db, dialect=None)

    # Assert
    assert result is not None
    assert (result, result.tzinfo) == (datetime(2026, 12, 31, 0, 0, tzinfo=UTC), UTC)

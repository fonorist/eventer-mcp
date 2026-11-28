"""Database tables (SQLModel: each class = one table, each field = one column).

Kept deliberately plain: no ORM relationship magic. Services write explicit queries,
which are easier to read, test and explain.
Validation of user input (lengths, dates, money) happens in the service layer:
SQLModel does NOT validate `table=True` classes when you create them. So the rules
that must never break are also enforced by the database itself (CheckConstraint),
as a second line of defence. `max_length` sets the column size (VARCHAR(n)).
"""

from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, TypeDecorator
from sqlmodel import Field, SQLModel

from eventer_mcp import ids
from eventer_mcp.money import DEFAULT_CURRENCY


def utcnow() -> datetime:
    """Current time, timezone-aware, in UTC. Every timestamp we store is UTC."""
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator[datetime]):
    """A timestamp column that always gives back timezone-aware UTC datetimes.

    Why: Postgres keeps the timezone, SQLite drops it and returns "naive" datetimes.
    Comparing naive and aware datetimes raises TypeError, so without this, code
    like `invite.expires_at < utcnow()` would work on one database and crash on
    the other.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("Store timezone-aware datetimes only (use models.utcnow()).")
        return value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        # SQLite: naive value that we know is UTC -> attach the timezone.
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _timestamp(**kwargs: Any) -> Any:
    """A UTC timestamp field that defaults to now."""
    return Field(default_factory=utcnow, sa_type=UTCDateTime, **kwargs)


class Role(StrEnum):
    """A user's role in one event. StrEnum: stored and shown as plain text."""

    HOST = "host"
    GUEST = "guest"


class User(SQLModel, table=True):
    id: str = Field(default_factory=lambda: ids.new_id(ids.USER), primary_key=True)
    display_name: str = Field(max_length=60)
    # Only the SHA-256 hash of the user's bearer token is stored (task 1.3), never the
    # token itself: a leaked database doesn't leak working tokens. Unique + indexed:
    # it's how every request finds its user.
    token_hash: str = Field(unique=True, index=True, max_length=64)
    # True for the one auto-created local user in stdio mode ("Me").
    is_local: bool = Field(default=False)
    created_at: datetime = _timestamp()


class Event(SQLModel, table=True):
    __table_args__ = (CheckConstraint("budget_minor >= 0", name="budget_not_negative"),)

    id: str = Field(default_factory=lambda: ids.new_id(ids.EVENT), primary_key=True)
    title: str = Field(max_length=120)
    # Named event_date, not date: a field called `date` would shadow the `date` type.
    event_date: date
    location: str | None = Field(default=None, max_length=200)
    # Money in minor units (agorot). None = no budget set.
    budget_minor: int | None = Field(default=None)
    currency: str = Field(default=DEFAULT_CURRENCY, max_length=3)
    notes: str | None = Field(default=None, max_length=2000)
    # Indexed: "events I host" is a common lookup.
    host_user_id: str = Field(foreign_key="user.id", index=True)
    created_at: datetime = _timestamp()


class Invite(SQLModel, table=True):
    __table_args__ = (
        CheckConstraint("max_uses IS NULL OR max_uses >= 1", name="max_uses_positive"),
        CheckConstraint("uses >= 0", name="uses_not_negative"),
    )

    code: str = Field(primary_key=True, max_length=12)  # e.g. "X7K2P9"
    event_id: str = Field(foreign_key="event.id", index=True)
    created_by: str = Field(foreign_key="user.id")
    created_at: datetime = _timestamp()
    expires_at: datetime | None = Field(default=None, sa_type=UTCDateTime)  # None = never
    max_uses: int | None = Field(default=None)  # None = unlimited
    uses: int = Field(default=0)


class Membership(SQLModel, table=True):
    """Link table: which user is in which event, and as what (host/guest).

    The primary key is the PAIR (event_id, user_id), so a user can't join the same
    event twice.
    """

    event_id: str = Field(foreign_key="event.id", primary_key=True)
    # Indexed separately: "all events I'm in" looks up by user_id alone.
    user_id: str = Field(foreign_key="user.id", primary_key=True, index=True)
    role: Role = Field(default=Role.GUEST)
    dietary: str | None = Field(default=None, max_length=200)  # e.g. "vegetarian"
    notes: str | None = Field(default=None, max_length=500)
    joined_at: datetime = _timestamp()

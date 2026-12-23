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

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Index, TypeDecorator, false, text
from sqlalchemy import Enum as SAEnum
from sqlmodel import Field, SQLModel

from eventer_mcp import ids
from eventer_mcp.money import DEFAULT_CURRENCY

# Length limits, defined ONCE: used for the column sizes here and for the input
# checks in the services, so the two can never drift apart.
NAME_MAX = 60
TITLE_MAX = 120
LOCATION_MAX = 200
EVENT_NOTES_MAX = 2000
DIETARY_MAX = 200
MEMBER_NOTES_MAX = 500
ITEM_NAME_MAX = 100
UNIT_MAX = 20
CATEGORY_MAX = 40
LABELS_MAX = 200  # comma-separated labels, see labels.py
WISHLIST_MAX = 500
EXPENSE_DESCRIPTION_MAX = 120
INVITE_CODE_MAX = 12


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
    __table_args__ = (
        # At most ONE local user, even if two server processes start at the same moment.
        # A "partial" unique index: it only covers rows where is_local is true.
        Index(
            "one_local_user",
            "is_local",
            unique=True,
            sqlite_where=text("is_local = 1"),
            postgresql_where=text("is_local"),
        ),
    )

    id: str = Field(default_factory=lambda: ids.new_id(ids.USER), primary_key=True)
    display_name: str = Field(max_length=NAME_MAX)
    # Only the SHA-256 hash of the user's bearer token is stored (task 1.3), never the
    # token itself: a leaked database doesn't leak working tokens. Unique + indexed:
    # it's how every request finds its user.
    token_hash: str = Field(unique=True, index=True, max_length=64)
    # True for the one auto-created local user in stdio mode ("Me").
    is_local: bool = Field(default=False)
    created_at: datetime = _timestamp()
    # Set by the admin "forget" (users.end_access): their token is dead and can never be
    # replaced (rotate_token refuses). The row stays - the books still need the name.
    forgotten_at: datetime | None = Field(default=None, sa_type=UTCDateTime)


class Event(SQLModel, table=True):
    __table_args__ = (CheckConstraint("budget_minor >= 0", name="budget_not_negative"),)

    id: str = Field(default_factory=lambda: ids.new_id(ids.EVENT), primary_key=True)
    title: str = Field(max_length=TITLE_MAX)
    # Named event_date, not date: a field called `date` would shadow the `date` type.
    event_date: date
    location: str | None = Field(default=None, max_length=LOCATION_MAX)
    # Money in minor units (agorot). None = no budget set. BigInteger = 64-bit: a plain
    # INTEGER on Postgres is 32-bit and overflows at ~21 million shekels.
    budget_minor: int | None = Field(default=None, sa_type=BigInteger)
    currency: str = Field(default=DEFAULT_CURRENCY, max_length=3)
    notes: str | None = Field(default=None, max_length=EVENT_NOTES_MAX)
    # No host_user_id column: who hosts an event is stored ONLY in Membership.role,
    # so there's a single source of truth that can't drift.
    created_at: datetime = _timestamp()


class Invite(SQLModel, table=True):
    __table_args__ = (
        CheckConstraint("max_uses IS NULL OR max_uses >= 1", name="max_uses_positive"),
        CheckConstraint("uses >= 0", name="uses_not_negative"),
    )

    code: str = Field(primary_key=True, max_length=INVITE_CODE_MAX)  # e.g. "X7K2P9AB"
    event_id: str = Field(foreign_key="event.id", index=True)
    created_by: str = Field(foreign_key="user.id")
    created_at: datetime = _timestamp()
    expires_at: datetime = Field(sa_type=UTCDateTime)  # every invite expires
    # True = expiry was chosen automatically (covers the event), so moving the event
    # later may extend it. False = the host chose it: never changed for them.
    auto_expiry: bool = Field(default=False, sa_column_kwargs={"server_default": false()})
    max_uses: int | None = Field(default=None)  # None = unlimited
    uses: int = Field(default=0)


class Membership(SQLModel, table=True):
    """Link table: which user is in which event, and as what (host/guest).

    The primary key is the PAIR (event_id, user_id), so a user can't join the same
    event twice. A partial unique index allows only ONE host per event.
    """

    __table_args__ = (
        Index(
            "one_host_per_event",
            "event_id",
            unique=True,
            sqlite_where=text("role = 'host'"),
            postgresql_where=text("role = 'host'"),
        ),
    )

    event_id: str = Field(foreign_key="event.id", primary_key=True)
    # Indexed separately: "all events I'm in" looks up by user_id alone.
    user_id: str = Field(foreign_key="user.id", primary_key=True, index=True)
    # Stored as the plain values 'host'/'guest' (not the Python names, not a native
    # Postgres ENUM type - which would need a migration for every new role).
    role: Role = Field(
        default=Role.GUEST,
        sa_type=SAEnum(
            Role, native_enum=False, length=10, values_callable=lambda e: [m.value for m in e]
        ),
    )
    # Dietary needs are visible to every member (needed to plan food).
    dietary: str | None = Field(default=None, max_length=DIETARY_MAX)  # e.g. "vegetarian"
    # Labels this person doesn't consume, e.g. "fish,meat,pork" (labels.py). Used for
    # fair splitting: they don't pay for items/expenses containing these.
    # server_default: an ALTER TABLE adding this column to existing rows fills in "" (migrations).
    excludes: str = Field(
        default="", max_length=LABELS_MAX, sa_column_kwargs={"server_default": ""}
    )
    # Notes are visible only to the host and the guest themselves (see guests.py).
    notes: str | None = Field(default=None, max_length=MEMBER_NOTES_MAX)
    joined_at: datetime = _timestamp()


class RemovedGuest(SQLModel, table=True):
    """People who are no longer in an event: the host removed them, or they left.

    join_event refuses them either way, so nobody simply comes back with an invite code
    everyone else still uses. Their money stays in the books (expenses.py reads this table).
    """

    event_id: str = Field(foreign_key="event.id", primary_key=True)
    user_id: str = Field(foreign_key="user.id", primary_key=True)
    removed_at: datetime = _timestamp()
    # True = they left themselves (leave_event, or the admin "forget"); False = the host
    # removed them. Only changes what join_event says (migration 0002).
    left_themselves: bool = Field(default=False, sa_column_kwargs={"server_default": false()})


class Item(SQLModel, table=True):
    """Something the event needs: "wine x2 bottles", "salad", "plates".

    Its state is DERIVED, never stored twice: claimed = sum of its claims,
    done = done_at is set. (Same lesson as the host: one source of truth.)
    """

    __table_args__ = (
        CheckConstraint("quantity >= 1", name="item_quantity_positive"),
        CheckConstraint("est_cost_minor >= 0", name="item_cost_not_negative"),
    )

    id: str = Field(default_factory=lambda: ids.new_id(ids.ITEM), primary_key=True)
    event_id: str = Field(foreign_key="event.id", index=True)
    name: str = Field(max_length=ITEM_NAME_MAX)
    quantity: int = Field(default=1)
    unit: str | None = Field(default=None, max_length=UNIT_MAX)  # "bottles", "kg"
    category: str | None = Field(default=None, max_length=CATEGORY_MAX)  # "drinks"
    # Estimated cost for the WHOLE quantity, in minor units. None = unknown.
    est_cost_minor: int | None = Field(default=None, sa_type=BigInteger)
    # What it contains, e.g. "alcohol" (labels.py): who shares its cost depends on it.
    contains: str = Field(
        default="", max_length=LABELS_MAX, sa_column_kwargs={"server_default": ""}
    )
    created_by: str = Field(foreign_key="user.id")
    created_at: datetime = _timestamp()
    # Bumped by EVERY change to the item or its claims: updating it is how a change takes
    # the item's write lock first (services/items.py, "lock, then read").
    updated_at: datetime = _timestamp()
    done_at: datetime | None = Field(default=None, sa_type=UTCDateTime)  # bought/brought


class Claim(SQLModel, table=True):
    """ "I'll bring N of this item." One row per (item, user); partial claims allowed."""

    __table_args__ = (CheckConstraint("quantity >= 1", name="claim_quantity_positive"),)

    item_id: str = Field(foreign_key="item.id", primary_key=True)
    user_id: str = Field(foreign_key="user.id", primary_key=True, index=True)
    quantity: int
    created_at: datetime = _timestamp()


# --- Secret Santa ----------------------------------------------------------------
# Optional per event: these rows exist only after the host runs santa_setup.


class SantaConfig(SQLModel, table=True):
    """Santa settings for one event. "Drawn" = drawn_at is set (one source of truth)."""

    __table_args__ = (CheckConstraint("budget_minor >= 0", name="santa_budget_not_negative"),)

    event_id: str = Field(foreign_key="event.id", primary_key=True)
    budget_minor: int | None = Field(default=None, sa_type=BigInteger)  # per gift; None = no limit
    drawn_at: datetime | None = Field(default=None, sa_type=UTCDateTime)
    created_at: datetime = _timestamp()
    # Bumped by every Santa change: updating it is how a change takes the Santa lock
    # first (services/santa.py, "lock, then read").
    updated_at: datetime = _timestamp()


class SantaParticipant(SQLModel, table=True):
    """OPTIONAL row per member: only exists once they opt out or write a wishlist.
    No row = taking part, no wishlist. "Taking part" is computed as members minus
    opt-outs, so there's no second list of people to keep in step with Membership."""

    event_id: str = Field(foreign_key="event.id", primary_key=True)
    user_id: str = Field(foreign_key="user.id", primary_key=True)
    active: bool = Field(default=True)
    # Optional: with none, their Santa sees "no wishlist - surprise them".
    # Visible ONLY to this person's Santa.
    wishlist: str | None = Field(default=None, max_length=WISHLIST_MAX)


class SantaExclusion(SQLModel, table=True):
    """Two people who must not draw each other (e.g. a couple). Stored once, with
    user_a < user_b, and applied in both directions."""

    __table_args__ = (CheckConstraint("user_a < user_b", name="santa_exclusion_ordered"),)

    event_id: str = Field(foreign_key="event.id", primary_key=True)
    user_a: str = Field(foreign_key="user.id", primary_key=True)
    user_b: str = Field(foreign_key="user.id", primary_key=True)


class SantaPair(SQLModel, table=True):
    """giver -> receiver. SECRET: only ever returned to the giver, about their own
    receiver. Never to the receiver, other members, or the host."""

    __table_args__ = (
        Index("one_giver_per_receiver", "event_id", "receiver_id", unique=True),
        CheckConstraint("giver_id <> receiver_id", name="santa_no_self_gift"),
    )

    event_id: str = Field(foreign_key="event.id", primary_key=True)
    giver_id: str = Field(foreign_key="user.id", primary_key=True)
    receiver_id: str = Field(foreign_key="user.id")


# --- Expenses (M4) ------------------------------------------------------------------
# Shares are FIXED when an expense is added or edited, and stored (ExpenseShare) -
# decided 2026-12-02 after review, like Splitwise: what you saw stays true. Someone
# joining later doesn't share earlier costs; a removed guest stays in the books.
# services/expenses.py has the rules.


class Expense(SQLModel, table=True):
    """Money someone paid for the group: "Anna paid ₪340 for the meat"."""

    __table_args__ = (CheckConstraint("amount_minor > 0", name="expense_amount_positive"),)

    id: str = Field(default_factory=lambda: ids.new_id(ids.EXPENSE), primary_key=True)
    event_id: str = Field(foreign_key="event.id", index=True)
    paid_by: str = Field(foreign_key="user.id")  # always the caller who recorded it
    amount_minor: int = Field(sa_type=BigInteger)
    description: str = Field(max_length=EXPENSE_DESCRIPTION_MAX)
    # Optional link to the item this paid for ("my 2 bottles of the wine").
    item_id: str | None = Field(default=None, foreign_key="item.id", index=True)
    # Labels like the item's (labels.py): people who don't consume them don't share it.
    contains: str = Field(
        default="", max_length=LABELS_MAX, sa_column_kwargs={"server_default": ""}
    )
    created_at: datetime = _timestamp()
    updated_at: datetime = _timestamp()  # when it was last changed


class ExpenseSplit(SQLModel, table=True):
    """The choice made about who shares an expense (kept so edits can re-apply it).
    shares=True rows: ONLY these people share it ("split between me and Dana").
    shares=False rows: everyone EXCEPT these people ("everyone except Dana").
    No rows: everyone who consumes it (by labels)."""

    expense_id: str = Field(foreign_key="expense.id", primary_key=True)
    user_id: str = Field(foreign_key="user.id", primary_key=True)
    shares: bool


class ExpenseShare(SQLModel, table=True):
    """Who pays how much of an expense - fixed when it was added or last edited.
    The shares of one expense add up to its amount exactly (algorithms/split.py)."""

    __table_args__ = (CheckConstraint("amount_minor >= 0", name="expense_share_not_negative"),)

    expense_id: str = Field(foreign_key="expense.id", primary_key=True)
    user_id: str = Field(foreign_key="user.id", primary_key=True, index=True)
    amount_minor: int = Field(sa_type=BigInteger)


class Payment(SQLModel, table=True):
    """Money sent back between two people: "Ben paid Anna ₪100"."""

    __table_args__ = (
        CheckConstraint("amount_minor > 0", name="payment_amount_positive"),
        CheckConstraint("from_user <> to_user", name="payment_not_to_self"),
    )

    id: str = Field(default_factory=lambda: ids.new_id(ids.PAYMENT), primary_key=True)
    event_id: str = Field(foreign_key="event.id", index=True)
    from_user: str = Field(foreign_key="user.id")  # always the caller who recorded it
    to_user: str = Field(foreign_key="user.id")
    amount_minor: int = Field(sa_type=BigInteger)
    created_at: datetime = _timestamp()

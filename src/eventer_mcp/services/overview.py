"""The event at a glance: one read that gathers what several services own.

Why a module of its own: the overview needs items, money, Santa and guests. Putting it
in events.py made the core events service depend on almost every other service (one
step from an import cycle). Here it's a read model at the top: it imports the others,
and nothing imports it except the tools.
"""

from dataclasses import dataclass

from sqlmodel import Session, func, select

from eventer_mcp.models import Expense
from eventer_mcp.services import balances, events, guests, items, santa
from eventer_mcp.services.events import EventDetails
from eventer_mcp.services.guests import Guest
from eventer_mcp.services.items import ItemStats
from eventer_mcp.services.santa import SantaStatus


@dataclass(frozen=True)
class EventOverview:
    """What get_event shows: the event at a glance, as seen by the caller."""

    # Types imported by name: a field called `items` typed `items.ItemStats` would
    # hide the module inside the class body (and break as soon as it got a default).
    details: EventDetails
    items: ItemStats
    spent_minor: int  # sum of all expenses
    my_net_minor: int  # the caller's balance: > 0 owed money, < 0 owes
    santa: SantaStatus  # never pairs


@dataclass(frozen=True)
class EventSummary:
    """What the event://{id}/summary resource shows: the overview plus the guest list."""

    overview: EventOverview
    guests: list[Guest]  # others' notes already hidden by list_guests


def get_overview(session: Session, actor_id: str, event_id: str) -> EventOverview:
    """The event at a glance (members only; non-members get NotFound)."""
    details = events.get_event(session, actor_id, event_id)  # membership check FIRST
    # int(): Postgres returns SUM of a BIGINT as an exact decimal (SQLite as int); money
    # is always whole agorot here, so this only fixes the type.
    spent = int(
        session.exec(
            select(func.coalesce(func.sum(Expense.amount_minor), 0)).where(
                Expense.event_id == event_id
            )
        ).one()
    )

    return EventOverview(
        details=details,
        items=items.item_stats(session, event_id),
        spent_minor=spent,
        my_net_minor=balances.net_of(session, event_id, actor_id),
        santa=santa.santa_status(session, actor_id, event_id),
    )


def event_summary(session: Session, actor_id: str, event_id: str) -> EventSummary:
    """The overview and the guests, for the summary resource (members only)."""
    return EventSummary(
        overview=get_overview(session, actor_id, event_id),
        guests=guests.list_guests(session, actor_id, event_id),
    )

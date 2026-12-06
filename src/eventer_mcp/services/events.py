"""Events: create, list, view, update.

Every function takes `actor_id` = the caller (from identity.py, never from the model).
Services only flush(); the caller's session_scope commits (one action = one transaction).
"""

from collections import Counter
from dataclasses import dataclass
from datetime import date

from sqlmodel import Session, col, func, select

from eventer_mcp.errors import Conflict, InvalidInput
from eventer_mcp.models import (
    EVENT_NOTES_MAX,
    LOCATION_MAX,
    TITLE_MAX,
    Claim,
    Event,
    Expense,
    Item,
    Membership,
    Payment,
    Role,
    SantaConfig,
    User,
)
from eventer_mcp.money import AmountInput, normalize_currency, parse_amount
from eventer_mcp.services import balances, santa
from eventer_mcp.services._perms import require_host, require_member
from eventer_mcp.services._validate import clean_optional_text, clean_text, parse_date
from eventer_mcp.services.invites import extend_invites_for_new_date
from eventer_mcp.services.items import ItemStatus, derive_status


@dataclass(frozen=True)
class MyEvent:
    """One row of list_my_events: the event and my role in it."""

    event: Event
    role: Role


@dataclass(frozen=True)
class ItemStats:
    """How the shopping list is doing."""

    by_status: dict[ItemStatus, int]  # open / partly_claimed / claimed / done -> count
    est_total_minor: int  # sum of known estimates
    unknown_costs: int  # items without an estimate


@dataclass(frozen=True)
class EventSummary:
    """What get_event returns: the event at a glance, as seen by the caller."""

    event: Event
    my_role: Role
    host_name: str
    member_count: int
    items: ItemStats
    spent_minor: int  # sum of all expenses
    my_net_minor: int  # the caller's balance: > 0 owed money, < 0 owes
    santa: santa.SantaStatus  # never pairs


def create_event(
    session: Session,
    actor_id: str,
    *,
    title: str,
    event_date: date | str,
    location: str | None = None,
    budget: AmountInput | None = None,
    currency: str | None = None,
    notes: str | None = None,
) -> Event:
    """Create an event. The caller becomes its host (a Membership with role=host)."""
    event = Event(
        title=clean_text(title, "Title", TITLE_MAX),
        event_date=parse_date(event_date, "Event date"),
        location=clean_optional_text(location, "Location", LOCATION_MAX),
        budget_minor=None if budget is None else parse_amount(budget, allow_zero=True),
        currency=normalize_currency(currency),
        notes=clean_optional_text(notes, "Notes", EVENT_NOTES_MAX),
    )
    session.add(event)
    # Same transaction: there is never an event without its host membership.
    session.add(Membership(event_id=event.id, user_id=actor_id, role=Role.HOST))
    session.flush()
    return event


def list_my_events(session: Session, actor_id: str) -> list[MyEvent]:
    """Every event the caller is a member of, soonest first."""
    rows = session.exec(
        select(Event, Membership)
        .join(Membership, col(Membership.event_id) == col(Event.id))
        .where(Membership.user_id == actor_id)
        .order_by(col(Event.event_date), col(Event.title))
    ).all()
    return [MyEvent(event=event, role=membership.role) for event, membership in rows]


def get_event(session: Session, actor_id: str, event_id: str) -> EventSummary:
    """Event details for members. Non-members get NotFound."""
    event, membership = require_member(session, event_id, actor_id)
    host_name = session.exec(
        select(User.display_name)
        .join(Membership, col(Membership.user_id) == col(User.id))
        .where(Membership.event_id == event_id, Membership.role == Role.HOST)
    ).one()
    member_count = session.exec(
        select(func.count()).select_from(Membership).where(Membership.event_id == event_id)
    ).one()
    spent = session.exec(
        select(func.coalesce(func.sum(Expense.amount_minor), 0)).where(Expense.event_id == event_id)
    ).one()
    return EventSummary(
        event=event,
        my_role=membership.role,
        host_name=host_name,
        member_count=member_count,
        items=_item_stats(session, event_id),
        spent_minor=spent,
        my_net_minor=balances.net_of(session, event_id, actor_id),
        santa=santa.santa_status(session, actor_id, event_id),
    )


def _item_stats(session: Session, event_id: str) -> ItemStats:
    """Counts per status and the estimated total, in two queries."""
    items = session.exec(select(Item).where(Item.event_id == event_id)).all()
    claimed = dict(
        session.exec(
            select(Claim.item_id, func.sum(Claim.quantity))
            .join(Item, col(Item.id) == col(Claim.item_id))
            .where(Item.event_id == event_id)
            .group_by(col(Claim.item_id))
        ).all()
    )
    statuses = Counter(derive_status(i.quantity, claimed.get(i.id, 0), i.done_at) for i in items)
    return ItemStats(
        by_status={s: statuses.get(s, 0) for s in ("open", "partly_claimed", "claimed", "done")},
        est_total_minor=sum(i.est_cost_minor for i in items if i.est_cost_minor is not None),
        unknown_costs=sum(1 for i in items if i.est_cost_minor is None),
    )


def _has_amounts(session: Session, event: Event, *, ignore_event_budget: bool = False) -> bool:
    """Does the event hold any money amount (in its current currency)?
    ignore_event_budget: the same update replaces or clears the event budget anyway.
    Expenses and payments count too."""
    if event.budget_minor is not None and not ignore_event_budget:
        return True
    santa = session.get(SantaConfig, event.id)
    if santa is not None and santa.budget_minor is not None:
        return True
    priced = select(Item.id).where(Item.event_id == event.id, col(Item.est_cost_minor).is_not(None))

    if session.exec(priced.limit(1)).first() is not None:
        return True

    spent = select(Expense.id).where(Expense.event_id == event.id).limit(1)
    sent = select(Payment.id).where(Payment.event_id == event.id).limit(1)

    return session.exec(spent).first() is not None or session.exec(sent).first() is not None


def update_event(
    session: Session,
    actor_id: str,
    event_id: str,
    *,
    title: str | None = None,
    event_date: date | str | None = None,
    location: str | None = None,
    budget: AmountInput | None = None,
    currency: str | None = None,
    notes: str | None = None,
) -> Event:
    """Change event fields (host only).

    None = leave unchanged. For location and notes, an empty string "" clears the value.
    """
    event = require_host(session, event_id, actor_id)
    if all(v is None for v in (title, event_date, location, budget, currency, notes)):
        raise InvalidInput("Nothing to update. Pass at least one field to change.")

    if title is not None:
        event.title = clean_text(title, "Title", TITLE_MAX)
    if event_date is not None:
        event.event_date = parse_date(event_date, "Event date")
        extend_invites_for_new_date(session, event.id, event.event_date)
    if location is not None:
        event.location = clean_optional_text(location, "Location", LOCATION_MAX)
    if currency is not None and normalize_currency(currency) != event.currency:
        # Decided 2026-12-01: amounts are never converted, so a currency change is only
        # allowed while the event has no amounts (else ₪100 would silently become $100).
        if _has_amounts(session, event, ignore_event_budget=budget is not None):
            raise Conflict(
                "Set the currency before adding prices: this event already has amounts "
                "(budget, item estimates or a Secret Santa budget) in "
                f"{event.currency}, and they would not be converted."
            )
        event.currency = normalize_currency(currency)
    if budget == "":
        event.budget_minor = None
    elif budget is not None:
        event.budget_minor = parse_amount(budget, allow_zero=True)
    if notes is not None:
        event.notes = clean_optional_text(notes, "Notes", EVENT_NOTES_MAX)

    session.add(event)
    session.flush()
    return event

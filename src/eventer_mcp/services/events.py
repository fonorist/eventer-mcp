"""Events: create, list, view, update.

Plain create/read/update on purpose. The "event at a glance" (items, money, Santa,
guests) lives in overview.py, so this core service doesn't depend on the others.

Every function takes `actor_id` = the caller (from identity.py, never from the model).
Services only flush(); the caller's session_scope commits (one action = one transaction).
"""

from dataclasses import dataclass
from datetime import date

from sqlmodel import Session, col, func, select

from eventer_mcp.errors import Conflict, InvalidInput
from eventer_mcp.models import (
    EVENT_NOTES_MAX,
    LOCATION_MAX,
    TITLE_MAX,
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
from eventer_mcp.services._perms import require_host, require_member
from eventer_mcp.services._validate import clean_optional_text, clean_text, parse_date
from eventer_mcp.services.invites import extend_invites_for_new_date


@dataclass(frozen=True)
class MyEvent:
    """One row of list_my_events: the event and my role in it."""

    event: Event
    role: Role


@dataclass(frozen=True)
class EventDetails:
    """What get_event returns: the event and the caller's place in it."""

    event: Event
    my_role: Role
    host_name: str
    member_count: int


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


def get_event(session: Session, actor_id: str, event_id: str) -> EventDetails:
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
    return EventDetails(
        event=event, my_role=membership.role, host_name=host_name, member_count=member_count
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

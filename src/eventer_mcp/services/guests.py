"""Guests: who's coming, my own details, leaving, and removing someone (host only)."""

from dataclasses import dataclass
from datetime import datetime
from typing import overload

from sqlmodel import Session, col, select

from eventer_mcp import labels
from eventer_mcp.errors import InvalidInput, NotFound
from eventer_mcp.models import (
    DIETARY_MAX,
    MEMBER_NOTES_MAX,
    Event,
    Membership,
    RemovedGuest,
    Role,
    User,
)
from eventer_mcp.services import balances, santa
from eventer_mcp.services._perms import (
    get_membership,
    lock_membership,
    require_host,
    require_member,
    require_member_locked,
)
from eventer_mcp.services._validate import clean_optional_text
from eventer_mcp.services.items import delete_claims_of_user


@dataclass(frozen=True)
class Guest:
    user_id: str
    display_name: str
    role: Role
    dietary: str | None  # visible to every member: needed to plan food
    excludes: labels.Labels  # what they don't consume (fair splitting); visible to members
    notes: str | None  # only filled in for the host and for the guest themselves
    joined_at: datetime


def list_guests(session: Session, actor_id: str, event_id: str) -> list[Guest]:
    """Everyone in the event (members only): host first, then in order of joining.

    Privacy: dietary needs are shown to all members; a guest's notes only to the host
    and to that guest.
    """
    _, me = require_member(session, event_id, actor_id)
    i_am_host = me.role == Role.HOST
    rows = session.exec(
        select(Membership, User)
        .join(User, col(User.id) == col(Membership.user_id))
        .where(Membership.event_id == event_id)
        # user_id breaks ties: two guests joining in the same instant keep a fixed order.
        .order_by(col(Membership.joined_at), col(Membership.user_id))
    ).all()
    guests = [
        Guest(
            user_id=user.id,
            display_name=user.display_name,
            role=membership.role,
            dietary=membership.dietary,
            excludes=labels.from_db(membership.excludes),
            notes=membership.notes if i_am_host or user.id == actor_id else None,
            joined_at=membership.joined_at,
        )
        for membership, user in rows
    ]
    # Stable sort: the host moves to the front, everyone else keeps joining order.
    return sorted(guests, key=lambda g: g.role != Role.HOST)


def update_my_membership(
    session: Session,
    actor_id: str,
    event_id: str,
    *,
    dietary: str | None = None,
    notes: str | None = None,
    excludes: list[str] | None = None,
) -> Membership:
    """Change MY details for this event. None = unchanged, "" / [] = clear.

    `excludes`: labels I don't consume, e.g. ["meat", "fish", "pork"] (labels.py).
    """
    if dietary is None and notes is None and excludes is None:
        require_member(session, event_id, actor_id)  # non-members still get NotFound first
        raise InvalidInput("Nothing to update. Pass dietary, notes and/or excludes.")
    # Locked: the host may be removing me right now - wait, then get NotFound instead of
    # updating a row that's being deleted (a raw database error).
    membership = require_member_locked(session, event_id, actor_id)
    if excludes is not None:
        membership.excludes = labels.to_db(labels.parse_labels(excludes))
    if dietary is not None:
        membership.dietary = clean_optional_text(dietary, "Dietary", DIETARY_MAX)
    if notes is not None:
        membership.notes = clean_optional_text(notes, "Notes", MEMBER_NOTES_MAX)
    session.add(membership)
    session.flush()
    return membership


@dataclass(frozen=True)
class Removal:
    """What happened when someone stopped being in an event (removed, or left)."""

    name: str  # the person's display name
    santa_redraw: santa.Redraw | None  # Santa circle: 'redrawn', 'cleared', or untouched
    # Their money stays in the books (decided 2026-12-02): > 0 they're still owed this,
    # < 0 they still owe it; settle-up keeps showing them by name.
    net_minor: int
    currency: str


def remove_guest(session: Session, actor_id: str, event_id: str, user_id: str) -> Removal:
    """Remove a guest from the event (host only).

    FINAL in v1: the guest goes on the event's removed list, so join_event refuses them
    with any invite code, and there is no way to undo it (see PLAN "maybe later").
    Their item claims are dropped, so those items show as open again.
    Their Secret Santa data goes too; if they were in the draw, everyone else gets a fresh circle.
    Their expenses, shares and payments STAY: money they spent or owe doesn't vanish.
    The host can't remove themselves.
    """
    event = require_host(session, event_id, actor_id)
    if user_id == actor_id:
        raise InvalidInput("The host can't remove themselves from the event.")
    not_there = NotFound(f"No guest '{user_id}' in this event. Use list_guests to see who's in.")
    if get_membership(session, event_id, user_id) is None:
        raise not_there
    return _drop_member(session, event, user_id, left_themselves=False, gone=not_there)


def leave_event(session: Session, actor_id: str, event_id: str) -> Removal:
    """The caller leaves the event (any guest; decided 2026-12-22).

    Exactly like being removed, and just as FINAL: join_event refuses them afterwards
    (it says they left). Claims dropped, Santa data gone (a fresh circle for everyone if
    they were in a drawn round), money stays in the books. The host can't leave: an
    event always has its host.
    """
    event, membership = require_member(session, event_id, actor_id)
    if membership.role == Role.HOST:
        raise InvalidInput(
            "The host can't leave their own event. Guests can leave; the host stays."
        )
    return _drop_member(
        session,
        event,
        actor_id,
        left_themselves=True,
        gone=NotFound(f"Event '{event_id}' not found. Use list_my_events to see your events."),
    )


@dataclass(frozen=True)
class Departure:
    """One event someone was taken out of by leave_all."""

    event_id: str
    title: str
    santa_redraw: santa.Redraw | None  # 'redrawn' / 'cleared' if they were in a drawn round


def leave_all(session: Session, user_id: str) -> list[Departure]:
    """Take `user_id` out of every event they're a GUEST in (the admin "forget",
    users.forget_user, which first refuses hosts). Same steps and the same finality as
    leave_event, one event at a time in event-id order: two of these touching the same
    events take the per-event locks in the same order, so they can't deadlock.

    An event they stop being in meanwhile (the host removes them at this very moment)
    is skipped, not an error: either way they're out of it.
    """
    rows = session.exec(
        select(Membership, Event)
        .join(Event, col(Event.id) == col(Membership.event_id))
        .where(Membership.user_id == user_id, Membership.role == Role.GUEST)
        .order_by(col(Membership.event_id))
    ).all()
    departures = []
    for _, event in rows:
        removal = _drop_member(session, event, user_id, left_themselves=True, gone=None)
        if removal is not None:
            departures.append(Departure(event.id, event.title, removal.santa_redraw))
    return departures


@overload
def _drop_member(
    session: Session, event: Event, user_id: str, *, left_themselves: bool, gone: NotFound
) -> Removal: ...
@overload
def _drop_member(
    session: Session, event: Event, user_id: str, *, left_themselves: bool, gone: None
) -> Removal | None: ...
def _drop_member(
    session: Session,
    event: Event,
    user_id: str,
    *,
    left_themselves: bool,
    gone: NotFound | None,
) -> Removal | None:
    """Take `user_id` out of the event (remove_guest, leave_event and leave_all share this).

    Lock order Santa -> membership -> items, as everywhere. The membership is checked
    again UNDER its lock: if the person is removed / leaves at this very moment from
    another request, this one waits, then raises `gone` (None: returns None, nothing
    done) instead of deleting a row that's already gone (a raw database error) or adding
    a second removed-list entry.

    The Santa step runs BEFORE that check (Santa lock first, by the lock order): the
    losing request in such a race may redraw the circle and only then find the person
    gone. That's harmless: raising rolls its whole transaction back, redraw included -
    and in the None case the winner already took them out of the round, so this one
    sees nothing to redraw.
    """
    user = session.get(User, user_id)
    name = user.display_name if user else user_id
    redraw = santa.on_member_removed(session, event.id, user_id)  # before the membership goes
    if not lock_membership(session, event.id, user_id):
        if gone is None:
            return None
        raise gone
    membership = get_membership(session, event.id, user_id)
    if membership is None:  # pragma: no cover - can't happen while we hold the lock
        if gone is None:
            return None
        raise gone
    # Membership FIRST, claims after: deleting the row locks it, so a claim being made at
    # this moment either finishes first (and its claim is dropped below) or waits and then
    # finds the person gone (items.claim_item -> lock_membership). Same lock order as a
    # claim (membership, then items): the two can't deadlock.
    session.delete(membership)
    session.flush()
    delete_claims_of_user(session, event.id, user_id)
    session.add(RemovedGuest(event_id=event.id, user_id=user_id, left_themselves=left_themselves))
    session.flush()

    return Removal(
        name=name,
        santa_redraw=redraw,
        net_minor=balances.net_of(session, event.id, user_id),
        currency=event.currency,
    )

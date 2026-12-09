"""Guests: who's coming, my own details, and removing someone (host only)."""

from dataclasses import dataclass
from datetime import datetime

from sqlmodel import Session, col, select

from eventer_mcp import labels
from eventer_mcp.errors import InvalidInput, NotFound
from eventer_mcp.models import DIETARY_MAX, MEMBER_NOTES_MAX, Membership, RemovedGuest, Role, User
from eventer_mcp.services import balances, santa
from eventer_mcp.services._perms import (
    get_membership,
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
    name: str  # the removed guest's display name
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

    membership = get_membership(session, event_id, user_id)
    if membership is None:
        raise NotFound(f"No guest '{user_id}' in this event. Use list_guests to see who's in.")

    user = session.get(User, user_id)
    name = user.display_name if user else user_id
    redraw = santa.on_member_removed(session, event_id, user_id)  # before the membership goes
    # Membership FIRST, claims after: deleting the row locks it, so a claim being made at
    # this moment either finishes first (and its claim is dropped below) or waits and then
    # finds the person gone (items.claim_item -> lock_membership). Same lock order as a
    # claim (membership, then items): the two can't deadlock.
    session.delete(membership)
    session.flush()
    delete_claims_of_user(session, event_id, user_id)
    session.add(RemovedGuest(event_id=event_id, user_id=user_id))
    session.flush()

    return Removal(
        name=name,
        santa_redraw=redraw,
        net_minor=balances.net_of(session, event_id, user_id),
        currency=event.currency,
    )

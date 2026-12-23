"""Invites: the host creates a code, guests join the event with it."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import or_, update
from sqlmodel import Session, col, select

from eventer_mcp import ids, labels
from eventer_mcp.errors import Conflict, Forbidden, InvalidInput, NotFound, RateLimited
from eventer_mcp.models import DIETARY_MAX, Event, Invite, Membership, RemovedGuest, Role, utcnow
from eventer_mcp.ratelimit import FailureLimiter
from eventer_mcp.services._perms import get_membership, require_host
from eventer_mcp.services._validate import clean_optional_text

DEFAULT_EXPIRY_DAYS = 30
MAX_EXPIRY_DAYS = 365
_CODE_ATTEMPTS = 5


def default_expiry(event_date: date) -> datetime:
    """When an invite expires if the host doesn't say: through the day AFTER the event
    (guests still join on the night), but at least 30 days and at most 365 from now.

    Without this, a code made 30 days before a party expires the day before it.
    """
    now = utcnow()
    after_event = datetime.combine(event_date + timedelta(days=2), time.min, tzinfo=UTC)
    at_least = now + timedelta(days=DEFAULT_EXPIRY_DAYS)
    at_most = now + timedelta(days=MAX_EXPIRY_DAYS)
    return min(max(after_event, at_least), at_most)


def extend_invites_for_new_date(session: Session, event_id: str, new_date: date) -> None:
    """The event moved: stretch still-valid AUTOMATIC invites so they cover the new date.
    Never shortens one, never revives an expired one, and never touches an expiry the
    host chose explicitly (a deliberately short code stays short)."""
    now = utcnow()
    target = default_expiry(new_date)
    for invite in session.exec(select(Invite).where(Invite.event_id == event_id)).all():
        if invite.auto_expiry and now < invite.expires_at < target:
            invite.expires_at = target
            session.add(invite)
    session.flush()


@dataclass(frozen=True)
class CreatedInvite:
    """The new invite plus what callers need to show it (no second lookup)."""

    invite: Invite
    event_title: str


@dataclass(frozen=True)
class JoinOutcome:
    event: Event
    membership: Membership
    already_member: bool  # True = was already in; nothing changed, no invite use spent
    host_user_id: str  # who hosts it (Project 2 tells the host who joined)


def create_invite(
    session: Session,
    actor_id: str,
    event_id: str,
    *,
    max_uses: int | None = None,
    expires_in_days: int | None = None,
) -> CreatedInvite:
    """New invite code for an event (host only).

    max_uses None = unlimited. Codes always expire - a code that lives forever is a
    code that leaks forever. expires_in_days None = default_expiry() (covers the event).
    """
    event = require_host(session, event_id, actor_id)
    if max_uses is not None and max_uses < 1:
        raise InvalidInput("max_uses must be at least 1 (or leave it empty for unlimited).")
    if expires_in_days is not None and not 1 <= expires_in_days <= MAX_EXPIRY_DAYS:
        raise InvalidInput(f"expires_in_days must be between 1 and {MAX_EXPIRY_DAYS}.")

    # ~10**12 possible codes, so a clash is very unlikely - but cheap to handle.
    for _ in range(_CODE_ATTEMPTS):
        code = ids.new_invite_code()
        if session.get(Invite, code) is None:
            break
    else:  # pragma: no cover - would need 5 clashes in a row
        raise Conflict("Couldn't generate a unique invite code. Please try again.")

    invite = Invite(
        code=code,
        event_id=event_id,
        created_by=actor_id,
        max_uses=max_uses,
        auto_expiry=expires_in_days is None,
        expires_at=(
            default_expiry(event.event_date)
            if expires_in_days is None
            else utcnow() + timedelta(days=expires_in_days)
        ),
    )
    session.add(invite)
    session.flush()
    return CreatedInvite(invite=invite, event_title=event.title)


# Wrong invite codes per user: 10 an hour, then wait (see ratelimit.py for why in memory).
WRONG_CODES_PER_HOUR = 10
wrong_codes = FailureLimiter(WRONG_CODES_PER_HOUR, window_seconds=3600)


def join_event(
    session: Session,
    actor_id: str,
    invite_code: str,
    *,
    dietary: str | None = None,
    excludes: list[str] | None = None,
) -> JoinOutcome:
    """Join the event behind `invite_code` as a guest.

    Order of checks matters:
    0. too many wrong codes     -> RateLimited "try again in N minutes" (nothing else checked)
    1. unknown code             -> NotFound, and it counts as a wrong code
    2. removed by the host / left -> Forbidden (both are final in v1)
    3. already a member         -> harmless: no use spent, even if the code expired/is full
    4. expired / used up        -> Conflict
    """
    # Counted as a wrong code until the code turns out real (one step: see ratelimit.py).
    attempt = wrong_codes.attempt(actor_id)
    if attempt.wait:
        minutes = -(-attempt.wait // 60)  # round up: "1 minute", never "0 minutes"
        raise RateLimited(
            f"Too many wrong invite codes. Try again in {minutes} minute(s), "
            "and check the code with the host first."
        )
    code = ids.normalize_invite_code(invite_code)
    invite = session.get(Invite, code)
    if invite is None:  # stays counted
        raise NotFound(f"Invite code '{invite_code}' isn't valid. Check the code with the host.")
    # Only UNKNOWN codes count: an expired or used-up code is a real one, not a guess.
    # A successful join doesn't reset the earlier ones (else re-joining an event you're
    # already in would let you guess forever).
    attempt.succeeded()

    event = session.get(Event, invite.event_id)
    if event is None:  # pragma: no cover - impossible: the foreign key guarantees it
        raise NotFound(f"Invite code '{invite_code}' isn't valid. Check the code with the host.")

    gone = session.get(RemovedGuest, {"event_id": event.id, "user_id": actor_id})
    if gone is not None:
        if gone.left_themselves:
            raise Forbidden("You left this event, and leaving is final, so you can't rejoin it.")
        # Project 2 matches this exact text (front.REFUSALS): change it only together.
        raise Forbidden("The host removed you from this event, so you can't rejoin it.")

    parsed_excludes = None if excludes is None else labels.to_db(labels.parse_labels(excludes))
    existing = get_membership(session, event.id, actor_id)
    if existing is not None:
        if dietary is not None or parsed_excludes is not None:
            if dietary is not None:
                existing.dietary = clean_optional_text(dietary, "Dietary", DIETARY_MAX)
            if parsed_excludes is not None:
                existing.excludes = parsed_excludes
            session.add(existing)
            session.flush()
        return JoinOutcome(
            event=event,
            membership=existing,
            already_member=True,
            host_user_id=_host_of(session, event.id),
        )

    if invite.expires_at <= utcnow():
        raise Conflict("This invite code has expired. Ask the host for a new one.")
    _use_invite(session, invite)

    membership = Membership(
        event_id=event.id,
        user_id=actor_id,
        role=Role.GUEST,
        dietary=clean_optional_text(dietary, "Dietary", DIETARY_MAX),
        excludes=parsed_excludes or "",
    )
    session.add(membership)
    session.flush()
    return JoinOutcome(
        event=event,
        membership=membership,
        already_member=False,
        host_user_id=_host_of(session, event.id),
    )


def _host_of(session: Session, event_id: str) -> str:
    """The user id of the event's host (one indexed lookup; every event has exactly one:
    one_host_per_event). Returned by join_event so an agent can tell the host who joined."""
    found = session.exec(
        select(Membership.user_id).where(
            Membership.event_id == event_id, Membership.role == Role.HOST
        )
    ).first()
    if found is None:  # pragma: no cover - impossible: create_event adds the host
        raise NotFound(f"Event '{event_id}' has no host.")
    return found


def _use_invite(session: Session, invite: Invite) -> None:
    """Spend one use of the invite - safely, even if two guests join at the same moment.

    Naive version: `if invite.uses < invite.max_uses: invite.uses += 1`. Two guests can
    both read "1 left" before either saves, and both get in. Instead, check and count
    in ONE SQL statement; the database runs it atomically:

        UPDATE invite SET uses = uses + 1
        WHERE code = :code AND (max_uses IS NULL OR uses < max_uses)

    If it changed 0 rows, the invite was already full.
    """
    statement = (
        update(Invite)
        .where(col(Invite.code) == invite.code)
        .where(or_(col(Invite.max_uses).is_(None), col(Invite.uses) < col(Invite.max_uses)))
        .values(uses=col(Invite.uses) + 1)
    )
    result = session.connection().execute(statement)
    if result.rowcount == 0:
        raise Conflict("This invite code has been used up. Ask the host for a new one.")
    session.expire(invite)  # our in-memory copy is now stale; reload on next access

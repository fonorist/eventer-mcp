"""Permission checks used by every event-related service.

Privacy rule: if you're not a member, an event does not exist for you. Missing and
"not yours" give the SAME NotFound message, so nobody can probe which IDs exist.
"""

from sqlalchemy import update
from sqlmodel import Session, col

from eventer_mcp.errors import Forbidden, NotFound
from eventer_mcp.models import Event, Membership, Role


def get_membership(session: Session, event_id: str, user_id: str) -> Membership | None:
    # Membership's primary key is the (event_id, user_id) pair.
    return session.get(Membership, {"event_id": event_id, "user_id": user_id})


def require_member(session: Session, event_id: str, actor_id: str) -> tuple[Event, Membership]:
    """The event and the caller's membership - or NotFound."""
    event = session.get(Event, event_id)
    membership = get_membership(session, event_id, actor_id) if event else None
    if event is None or membership is None:
        raise NotFound(f"Event '{event_id}' not found. Use list_my_events to see your events.")
    return event, membership


def require_host(session: Session, event_id: str, actor_id: str) -> Event:
    """The event, if the caller is its host. Members who aren't get Forbidden."""
    event, membership = require_member(session, event_id, actor_id)
    if membership.role != Role.HOST:
        raise Forbidden("Only the host can do this. Ask the host to make the change.")
    return event


def lock_membership(session: Session, event_id: str, user_id: str) -> bool:
    """Lock the person's membership row and say whether it still exists.

    A no-op UPDATE is the lock (the same trick as items._lock: it works on SQLite and
    Postgres alike). On Postgres it WAITS for a removal that's in progress, then sees
    the row gone (rowcount 0). Use it right before changing something that a removal
    cleans up, like claims, so the change can't land after the removal.
    Lock order everywhere: membership first, then items - so removal and claim never
    wait on each other in a circle (no deadlock).
    """
    result = session.connection().execute(
        update(Membership)
        .where(col(Membership.event_id) == event_id, col(Membership.user_id) == user_id)
        .values(user_id=user_id)
    )
    return result.rowcount > 0

"""Users: create them, find them by token, replace a token, forget them, and the local user.

These are admin actions (the CLI, and Project 2's admin endpoints under /admin/users), not
tools: no model can create users, change anyone's token or forget anyone.
"""

from dataclasses import dataclass

from sqlmodel import Session, col, select

from eventer_mcp.errors import Conflict, NotFound
from eventer_mcp.models import NAME_MAX, Event, Membership, Role, User
from eventer_mcp.services import guests
from eventer_mcp.services._validate import clean_text
from eventer_mcp.services.santa import Redraw
from eventer_mcp.tokens import hash_token, new_token

LOCAL_USER_NAME = "Me"


@dataclass(frozen=True)
class NewUser:
    """Returned once at creation: the only moment the plain token is available."""

    user: User
    token: str


def clean_display_name(name: str) -> str:
    """Trim spaces and enforce 1-60 characters, with a message the model can act on."""
    return clean_text(name, "Display name", NAME_MAX)


def create_user(session: Session, display_name: str) -> NewUser:
    """Create a user with a fresh token. Store the hash; hand back the token once."""
    token = new_token()
    user = User(display_name=clean_display_name(display_name), token_hash=hash_token(token))
    session.add(user)
    session.flush()  # assigns/validates now, so errors surface inside this call
    return NewUser(user=user, token=token)


def rotate_token(session: Session, user_id: str) -> NewUser:
    """Give the user a NEW token; the old one stops working at once (its hash is gone).
    Use it when a token leaked (pasted in a chat, committed by mistake)."""
    user = session.get(User, user_id)
    if user is None:
        raise NotFound(f"No user '{user_id}'. `eventer-mcp user list` shows the ids.")
    token = new_token()
    user.token_hash = hash_token(token)
    session.add(user)
    session.flush()
    return NewUser(user=user, token=token)


@dataclass(frozen=True)
class LeftEvent:
    """One event a forgotten user was taken out of."""

    event_id: str
    title: str
    santa_redraw: Redraw | None  # 'redrawn' / 'cleared' if they were in a drawn round


def forget_user(session: Session, user_id: str) -> list[LeftEvent]:
    """Project 2's /forget: the user leaves every event they're a guest in, and their
    token stops working. FINAL (decided 2026-12-22): leaving works as in leave_event
    (claims dropped, Santa data gone, money stays in the books by name), and nothing
    can bring the token back. The user row stays: the books still need the name.

    Refused, with nothing changed, while they HOST an event (an event can't lose its
    host): Conflict naming those events. Calling it again is harmless (nothing left
    to leave; the token was already dead).
    """
    user = session.get(User, user_id)
    if user is None:
        raise NotFound(f"No user '{user_id}'.")
    rows = session.exec(
        select(Membership, Event)
        .join(Event, col(Event.id) == col(Membership.event_id))
        .where(Membership.user_id == user_id)
        # One fixed order: two forgets touching the same events take the per-event
        # (Santa, membership) locks in the same order, so they can't deadlock.
        .order_by(col(Membership.event_id))
    ).all()
    hosted = [f"'{event.title}' ({event.id})" for m, event in rows if m.role == Role.HOST]
    if hosted:
        raise Conflict(
            f"This user hosts {', '.join(hosted)}. An event can't lose its host, "
            "so nothing was changed."
        )
    left = []
    for _, event in rows:
        removal = guests.leave_event(session, user_id, event.id)
        left.append(LeftEvent(event.id, event.title, removal.santa_redraw))
    # A fresh random token nobody ever sees: the old one stops matching at once.
    user.token_hash = hash_token(new_token())
    session.add(user)
    session.flush()
    return left


def list_users(session: Session) -> list[User]:
    """Every user, oldest first (for the CLI: ids and names, never tokens)."""
    return list(session.exec(select(User).order_by(col(User.created_at), col(User.id))).all())


def find_user_by_token(session: Session, token: str) -> User | None:
    """The user who owns `token`, or None. Looked up by hash (indexed column)."""
    return session.exec(select(User).where(User.token_hash == hash_token(token))).first()


def get_or_create_local_user(session: Session) -> User:
    """The single local user for stdio mode without EVENTER_TOKEN (zero setup).

    It gets a random token too (the column is required), but nobody ever sees it:
    locally, "whoever launched the process" is the user.
    """
    # col(...).is_(True) builds SQL `is_local IS true` (a plain `== True` trips the linter).
    existing = session.exec(select(User).where(col(User.is_local).is_(True))).first()
    if existing is not None:
        return existing
    user = User(display_name=LOCAL_USER_NAME, token_hash=hash_token(new_token()), is_local=True)
    session.add(user)
    session.flush()
    return user

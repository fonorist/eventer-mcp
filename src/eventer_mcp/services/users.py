"""Users: create them, find them by token, replace a token, forget them, and the local user.

These are admin actions (the CLI, and Project 2's admin endpoints under /admin/users), not
tools: no model can create users, change anyone's token or forget anyone.
"""

from dataclasses import dataclass

from sqlalchemy import inspect
from sqlmodel import Session, col, select

from eventer_mcp.errors import Conflict, NotFound
from eventer_mcp.models import NAME_MAX, Event, Membership, Role, User, utcnow
from eventer_mcp.services._validate import clean_text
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
    Use it when a token leaked (pasted in a chat, committed by mistake). Refused for a
    forgotten user (end_access): their access never comes back."""
    user = session.get(User, user_id)
    if user is None:
        raise NotFound(f"No user '{user_id}'. `eventer-mcp user list` shows the ids.")
    if user.forgotten_at is not None:
        raise Conflict(
            f"{user.display_name} ({user_id}) was forgotten (they asked to leave everything): "
            "their access can't come back. Create a new user instead."
        )
    token = new_token()
    user.token_hash = hash_token(token)
    session.add(user)
    session.flush()
    return NewUser(user=user, token=token)


def end_access(session: Session, user_id: str) -> User:
    """Step 1 of the admin "forget" (Project 2's /forget): the user's token dies NOW and
    can never be replaced. Commit this BEFORE step 2 (guests.leave_all), so no new
    request with the old token can start while the user is being taken out of events.
    (A request already past the token check can still land - about one request long;
    accepted: Project 2 handles each person's messages one at a time.)

    Refused, with nothing changed, while they HOST an event (an event can't lose its
    host): Conflict naming those events. Repeating it is harmless.
    Their display name stays (decided 2026-12-22): the books still need it.
    """
    user = session.get(User, user_id)
    if user is None:
        raise NotFound(f"No user '{user_id}'.")
    hosted = session.exec(
        select(Event)
        .join(Membership, col(Membership.event_id) == col(Event.id))
        .where(Membership.user_id == user_id, Membership.role == Role.HOST)
        .order_by(col(Event.id))
    ).all()
    if hosted:
        names = ", ".join(f"'{event.title}' ({event.id})" for event in hosted)
        raise Conflict(
            f"This user hosts {names}. An event can't lose its host, so nothing was changed."
        )
    # A fresh random token nobody ever sees: the old one stops matching at once.
    user.token_hash = hash_token(new_token())
    if user.forgotten_at is None:
        user.forgotten_at = utcnow()
    session.add(user)
    session.flush()
    return user


@dataclass(frozen=True)
class UserRow:
    """One line of `eventer-mcp user list` (never a token)."""

    id: str
    display_name: str
    is_local: bool
    forgotten: bool


def list_users(session: Session) -> list[UserRow]:
    """Every user, oldest first (for the CLI: ids and names, never tokens).

    `user list` never migrates (it may point at the hosted database), so the table can
    be older than models.py: only columns that exist are read (forgotten_at: 0003).
    """
    columns = {c["name"] for c in inspect(session.connection()).get_columns("user")}
    has_forgotten = "forgotten_at" in columns
    picked = [col(User.id), col(User.display_name), col(User.is_local)]
    if has_forgotten:
        picked.append(col(User.forgotten_at))
    rows = session.exec(select(*picked).order_by(col(User.created_at), col(User.id))).all()
    return [UserRow(r[0], r[1], bool(r[2]), has_forgotten and r[3] is not None) for r in rows]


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

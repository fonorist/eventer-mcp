"""Users: create them, find them by token, and the auto-created local user."""

from dataclasses import dataclass

from sqlmodel import Session, col, select

from eventer_mcp.errors import InvalidInput
from eventer_mcp.models import User
from eventer_mcp.tokens import hash_token, new_token

MAX_NAME_LENGTH = 60
LOCAL_USER_NAME = "Me"


@dataclass(frozen=True)
class NewUser:
    """Returned once at creation: the only moment the plain token is available."""

    user: User
    token: str


def clean_display_name(name: str) -> str:
    """Trim spaces and enforce 1-60 characters, with a message the model can act on."""
    cleaned = " ".join(name.split())  # also collapses inner runs of spaces
    if not cleaned:
        raise InvalidInput("Display name can't be empty.")
    if len(cleaned) > MAX_NAME_LENGTH:
        raise InvalidInput(f"Display name is too long (max {MAX_NAME_LENGTH} characters).")
    return cleaned


def create_user(session: Session, display_name: str) -> NewUser:
    """Create a user with a fresh token. Store the hash; hand back the token once."""
    token = new_token()
    user = User(display_name=clean_display_name(display_name), token_hash=hash_token(token))
    session.add(user)
    session.flush()  # assigns/validates now, so errors surface inside this call
    return NewUser(user=user, token=token)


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

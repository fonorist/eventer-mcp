"""Helpers for service tests: create users and add people to events quickly."""

from collections.abc import Callable

import pytest
from sqlmodel import Session

from eventer_mcp.models import Membership, Role
from eventer_mcp.services.events import create_event
from eventer_mcp.services.users import create_user


@pytest.fixture
def new_user(session: Session) -> Callable[[str], str]:
    """`new_user("Dana")` -> Dana's user id."""

    def make(name: str) -> str:
        return create_user(session, name).user.id

    return make


@pytest.fixture
def add_guest(session: Session) -> Callable[[str, str], None]:
    """`add_guest(event_id, user_id)` - joins directly (invites arrive in task 1.5)."""

    def add(event_id: str, user_id: str) -> None:
        session.add(Membership(event_id=event_id, user_id=user_id, role=Role.GUEST))
        session.flush()

    return add


@pytest.fixture
def new_event(session: Session) -> Callable[[str], str]:
    """`new_event(host_id)` -> id of a New Year party hosted by that user."""

    def make(host_id: str) -> str:
        return create_event(session, host_id, title="New Year party", event_date="2026-12-31").id

    return make


@pytest.fixture
def party(
    new_user: Callable[[str], str],
    new_event: Callable[[str], str],
    add_guest: Callable[[str, str], None],
) -> dict[str, str]:
    """George hosts; Dana and Alex are guests. Returns their ids and the event id."""
    george, dana, alex = new_user("George"), new_user("Dana"), new_user("Alex")
    event_id = new_event(george)
    add_guest(event_id, dana)
    add_guest(event_id, alex)
    return {"george": george, "dana": dana, "alex": alex, "event": event_id}

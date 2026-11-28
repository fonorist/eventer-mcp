"""Helpers for service tests: create users and add people to events quickly."""

from collections.abc import Callable

import pytest
from sqlmodel import Session

from eventer_mcp.models import Membership, Role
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

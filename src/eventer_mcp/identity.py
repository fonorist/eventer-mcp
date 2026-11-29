"""Who is calling? Turns the connection's credentials into a user id.

Rule #1 of this project: identity comes from HOW you connected, never from a tool
argument. If a tool took `user_id`, the model could simply act as anyone.

Modes:
- tests:  `with override(user_id):` forces the caller (the in-memory test client has no auth)
- stdio:  EVENTER_TOKEN env var -> its user; not set -> the auto-created local user
- HTTP:   bearer token from the request. The SDK's TokenVerifier (milestone M6) checks
          it and records the user id; we read it with get_access_token().
          NO fallback here: a request without a valid token is refused, never "Me".
          (Fail closed: if in doubt, deny.)
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Literal

from mcp.server.auth.middleware.auth_context import get_access_token
from sqlmodel import Session

from eventer_mcp.config import Settings
from eventer_mcp.errors import Unauthenticated
from eventer_mcp.services.users import find_user_by_token, get_or_create_local_user

# A ContextVar is like a global variable, but each async task / thread sees its own
# value. So an override in one test (or request) can never leak into another.
_override: ContextVar[str | None] = ContextVar("eventer_identity_override", default=None)

Transport = Literal["stdio", "http"]


@contextmanager
def override(user_id: str) -> Iterator[None]:
    """TESTS ONLY: act as `user_id` inside the `with` block."""
    reset_token = _override.set(user_id)
    try:
        yield
    finally:
        _override.reset(reset_token)  # restore the previous value, even on errors


def current_user_id(session: Session, settings: Settings, *, transport: Transport) -> str:
    """The id of the user making the current call. Raises Unauthenticated if unknown.

    `transport` is required on purpose: the caller must say which rules apply, so
    HTTP can never accidentally get the stdio "local user" fallback.
    """
    if transport == "http":
        # The test override is deliberately NOT honoured here: over HTTP the only way
        # to be someone is a verified bearer token. (M6: also check the user exists.)
        access = get_access_token()
        if access is None:
            raise Unauthenticated("Missing or invalid bearer token.")
        return access.client_id  # our TokenVerifier stores the user id here (M6)

    forced = _override.get()
    if forced is not None:
        return forced

    if settings.token is not None:
        user = find_user_by_token(session, settings.token)
        if user is None:
            raise Unauthenticated(
                "EVENTER_TOKEN doesn't match any user. Create one with "
                "`eventer-mcp user create --name <name>` and put its token in the config."
            )
        return user.id

    return get_or_create_local_user(session).id

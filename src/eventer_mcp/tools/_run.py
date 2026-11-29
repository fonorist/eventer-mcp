"""One helper every tool uses: who is calling + one transaction + friendly errors."""

from collections.abc import Callable

from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from eventer_mcp import identity
from eventer_mcp.db import session_scope
from eventer_mcp.errors import DomainError
from eventer_mcp.runtime import get_runtime

RETRY_MESSAGE = "That clashed with another change made at the same moment. Please try again."


def run_tool[T](action: Callable[[Session, str], T]) -> T:  # [T] = generic (Python 3.12)
    """Run `action(session, actor_id)` as ONE transaction and return its result.

    - The caller's identity comes from the connection (identity.py), never from args.
    - `action` must build its output model inside this call, while the session is open.
    - DomainError -> ToolError with the same message: the model reads it and can fix the
      call. IntegrityError (e.g. two identical joins at the same instant) -> a retry hint
      instead of a raw database error.
    """
    runtime = get_runtime()
    try:
        with session_scope(runtime.engine) as session:
            actor_id = identity.current_user_id(
                session, runtime.settings, transport=runtime.transport
            )
            return action(session, actor_id)
    except DomainError as error:
        raise ToolError(str(error)) from error
    except IntegrityError as error:
        raise ToolError(RETRY_MESSAGE) from error

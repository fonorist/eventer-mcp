"""One helper every tool uses: who is calling + one transaction + friendly errors."""

import logging
from collections.abc import Callable

from mcp.server.mcpserver.exceptions import MCPServerError, ResourceError, ToolError
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError
from sqlmodel import Session

from eventer_mcp import identity
from eventer_mcp.db import session_scope
from eventer_mcp.errors import DomainError
from eventer_mcp.runtime import get_runtime

logger = logging.getLogger(__name__)

RETRY_MESSAGE = "That clashed with another change made at the same moment. Please try again."


def is_race(error: DBAPIError) -> bool:
    """True only for errors that a retry can fix:

    - a UNIQUE clash (two identical inserts at the same instant). Postgres reports it as
      SQLSTATE 23505; SQLite as "UNIQUE constraint failed".
    - "database is locked" (SQLite: another writer held the file longer than 5 s), or a
      Postgres deadlock / serialization failure.

    Everything else - a foreign-key or CHECK failure, a missing table - is a BUG: it
    fails the same way every time, so it must not be disguised as "try again".
    """
    driver_error = error.orig
    if isinstance(error, IntegrityError):
        sqlstate = getattr(driver_error, "sqlstate", None)
        return sqlstate == "23505" or "UNIQUE constraint failed" in str(driver_error)
    if isinstance(error, OperationalError):
        # SQLite: the 5 s lock wait ran out. Postgres: deadlock (40P01) or a serialization
        # failure (40001) - the database aborted one of two clashing transactions.
        sqlstate = getattr(driver_error, "sqlstate", None)
        return "database is locked" in str(driver_error) or sqlstate in ("40P01", "40001")
    return False  # pragma: no cover - only Integrity/Operational errors are passed in


def run_tool[T](action: Callable[[Session, str], T]) -> T:  # [T] = generic (Python 3.12)
    """Run a TOOL's `action(session, actor_id)`; errors become ToolError (see _run)."""
    return _run(action, ToolError)


def run_resource[T](action: Callable[[Session, str], T]) -> T:
    """Same as run_tool for a RESOURCE read; errors become ResourceError."""
    return _run(action, ResourceError)


def _run[T](action: Callable[[Session, str], T], error_type: type[MCPServerError]) -> T:
    """Run `action(session, actor_id)` as ONE transaction and return its result.

    - The caller's identity comes from the connection (identity.py), never from args.
    - `action` must build its output model inside this call, while the session is open.
    - DomainError -> `error_type` (ToolError / ResourceError) with the same message: the
      model reads it and can fix the call.
    - A real race -> a retry hint (logged with its traceback). Any other database error
      propagates: the SDK logs it in full and returns a generic error.
    """
    runtime = get_runtime()
    try:
        with session_scope(runtime.engine) as session:
            actor_id = identity.current_user_id(
                session, runtime.settings, transport=runtime.transport
            )
            return action(session, actor_id)
    except DomainError as error:
        raise error_type(str(error)) from error
    except (IntegrityError, OperationalError) as error:
        if not is_race(error):
            raise
        logger.warning("Retryable database clash", exc_info=error)
        raise error_type(RETRY_MESSAGE) from error

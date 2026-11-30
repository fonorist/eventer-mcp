"""run_tool: which database errors become a friendly 'try again' - and which must not."""

import sqlite3

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy import Engine
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError
from sqlmodel import Session

from eventer_mcp import runtime
from eventer_mcp.config import Settings
from eventer_mcp.tools._run import RETRY_MESSAGE, is_race, run_tool


@pytest.fixture(autouse=True)
def _runtime(engine: Engine) -> None:
    settings = Settings(database_url="sqlite://", token=None, admin_key=None)
    runtime.set_runtime(runtime.Runtime(settings=settings, transport="stdio", engine=engine))


def failing_with(error: Exception):  # type: ignore[no-untyped-def]
    def action(session: Session, actor_id: str) -> None:
        raise error

    return action


def db_error(kind: type[Exception], message: str) -> Exception:
    """An SQLAlchemy error wrapping a real driver error, like the database raises."""
    return kind("INSERT ...", {}, sqlite3.IntegrityError(message))  # type: ignore[call-arg]


def test_unique_clash_becomes_a_retry_message() -> None:
    # Arrange - e.g. the same user joining twice at the same instant
    action = failing_with(db_error(IntegrityError, "UNIQUE constraint failed: membership.event_id"))

    # Act + Assert
    with pytest.raises(ToolError) as raised:
        run_tool(action)
    assert str(raised.value) == RETRY_MESSAGE


def test_foreign_key_failure_is_a_bug_not_a_retry() -> None:
    # Arrange - retrying would fail the same way forever, so it must crash loudly
    action = failing_with(db_error(IntegrityError, "FOREIGN KEY constraint failed"))

    # Act + Assert - the original error propagates (the SDK logs it with a traceback)
    with pytest.raises(IntegrityError):
        run_tool(action)


def test_locked_database_becomes_a_retry_message() -> None:
    # Arrange - two writers on one SQLite file, the 5 s wait ran out
    action = failing_with(db_error(OperationalError, "database is locked"))

    # Act + Assert
    with pytest.raises(ToolError) as raised:
        run_tool(action)
    assert str(raised.value) == RETRY_MESSAGE


def test_other_operational_errors_are_not_hidden() -> None:
    # Arrange
    action = failing_with(db_error(OperationalError, "no such table: event"))

    # Act + Assert
    with pytest.raises(OperationalError):
        run_tool(action)


class FakeDriverError(Exception):
    """Like psycopg 3's errors: carries the Postgres SQLSTATE code in `.sqlstate`."""

    def __init__(self, sqlstate: str) -> None:
        super().__init__(f"postgres error {sqlstate}")
        self.sqlstate = sqlstate


@pytest.mark.parametrize(
    ("kind", "sqlstate", "retryable"),
    [
        (IntegrityError, "23505", True),  # unique_violation: two identical inserts at once
        (IntegrityError, "23503", False),  # foreign_key_violation: a bug
        (IntegrityError, "23514", False),  # check_violation: a bug
        (OperationalError, "40P01", True),  # deadlock_detected
        (OperationalError, "40001", True),  # serialization_failure
        (OperationalError, "57014", False),  # query_canceled
    ],
)
def test_postgres_errors_are_classified_by_sqlstate(
    kind: type[DBAPIError], sqlstate: str, retryable: bool
) -> None:
    # Arrange
    error = kind("SQL ...", {}, FakeDriverError(sqlstate))  # type: ignore[call-arg]

    # Act
    result = is_race(error)

    # Assert
    assert result is retryable

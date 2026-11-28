"""Database engine and sessions (SQLModel = SQLAlchemy + Pydantic).

- engine  = the connection factory for one database (created once at startup)
- session = one unit of work; changes are saved together on commit, or not at all
"""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine


def make_engine(database_url: str) -> Engine:
    """Create an engine for SQLite (file or in-memory) or Postgres."""
    url = make_url(database_url)
    kwargs: dict[str, Any] = {}

    if url.get_backend_name() == "sqlite":
        # The MCP server may touch the DB from more than one thread.
        kwargs["connect_args"] = {"check_same_thread": False}
        if url.database in (None, "", ":memory:"):
            # In-memory DB (tests): every connection would otherwise get its own empty
            # database. StaticPool makes them all share one connection.
            kwargs["poolclass"] = StaticPool
        else:
            # Create the folder for the DB file on first run (~/.eventer-mcp/).
            Path(url.database).parent.mkdir(parents=True, exist_ok=True)
    is_sqlite_file = url.get_backend_name() == "sqlite" and url.database not in (
        None,
        "",
        ":memory:",
    )

    engine = create_engine(url, **kwargs)

    if url.get_backend_name() == "sqlite":
        # SQLite ignores foreign keys unless asked, per connection. Postgres always
        # enforces them; turning them on here keeps local behaviour the same.
        @event.listens_for(engine, "connect")
        def _configure_sqlite(dbapi_connection: Any, _record: Any) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            if is_sqlite_file:
                # WAL ("write-ahead log"): readers no longer wait while someone writes.
                # Matters once several users hit one SQLite file (hosted fallback plan).
                # Writers still queue; Python's driver waits up to 5 s for the lock
                # before "database is locked".
                cursor.execute("PRAGMA journal_mode=WAL")
            cursor.close()

    return engine


def init_db(engine: Engine) -> None:
    """Create any missing tables. Replaced by Alembic migrations in M6 (task 6.3)."""
    import eventer_mcp.models  # noqa: F401  - registers all tables on SQLModel.metadata

    SQLModel.metadata.create_all(engine)


@contextmanager
def session_scope(engine: Engine) -> Iterator[Session]:
    """`with session_scope(engine) as s:` - commit if the block succeeds, roll back if not.

    So a service call either fully happens or leaves the DB untouched.

    expire_on_commit=False: objects keep their values after commit instead of being
    reloaded on next access - so results can still be read after the block ends.
    """
    with Session(engine, expire_on_commit=False) as session:
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise

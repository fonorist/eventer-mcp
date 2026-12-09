"""Database engine and sessions (SQLModel = SQLAlchemy + Pydantic).

- engine  = the connection factory for one database (created once at startup)
- session = one unit of work; changes are saved together on commit, or not at all
"""

from collections.abc import Iterator
from contextlib import contextmanager
from importlib.resources import files
from pathlib import Path
from typing import Any, TypedDict

from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, Engine, event, inspect, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine

# The first migration (migrations/versions/0001_initial_tables.py) = the schema that
# create_all made before migrations existed.
BASELINE_REVISION = "0001"
# Any fixed number: Postgres "advisory lock" id that only our migrations use.
MIGRATION_LOCK_ID = 7_315_002


def _with_our_driver(url: URL) -> URL:
    """Hosts hand out Postgres URLs without a driver: Neon's "postgresql://...", or the
    older "postgres://...". SQLAlchemy would then look for psycopg2, which we don't
    install - so use our driver, psycopg 3. A URL that names a driver is left alone."""
    if url.drivername in ("postgresql", "postgres"):
        return url.set(drivername="postgresql+psycopg")
    return url


def make_engine(database_url: str) -> Engine:
    """Create an engine for SQLite (file or in-memory) or Postgres."""
    url = _with_our_driver(make_url(database_url))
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

    if url.get_backend_name() == "postgresql":
        # Hosted Postgres (Neon) closes idle connections and sleeps when unused: test a
        # pooled connection before handing it out, instead of failing the request.
        kwargs["pool_pre_ping"] = True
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
    """Bring the tables up to date: run every Alembic migration not applied yet.

    Called at every startup (CLI, server); when nothing is new it only reads one row.
    Two processes may start at the same moment (Claude Desktop launches several
    eventer servers at once; a redeploy overlaps old and new) - see _migrate_once.
    """
    try:
        _migrate_once(engine)
    except OperationalError as error:
        # SQLite only (Postgres waits on the lock instead): the other process created
        # the tables between our check and our CREATE. It has finished or holds the
        # write lock now, so a second pass finds the database up to date (or waits).
        if engine.dialect.name != "sqlite" or not _lost_a_race(error):
            raise
        _migrate_once(engine)


def _migrate_once(engine: Engine) -> None:
    """One transaction: lock (Postgres), adopt an old database, then upgrade."""
    with engine.begin() as connection:
        if connection.dialect.name == "postgresql":
            # Held until this transaction ends: a second server waits here, then sees
            # the migrations already done.
            connection.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": MIGRATION_LOCK_ID})
        config = alembic_config(connection)
        tables = set(inspect(connection).get_table_names())
        if "user" in tables and "alembic_version" not in tables:
            # Made by create_all before migrations existed (up to task 6.2): its tables
            # ARE the first migration, so record that instead of creating them again.
            command.stamp(config, BASELINE_REVISION)
        command.upgrade(config, "head")


def _lost_a_race(error: OperationalError) -> bool:
    message = str(error.orig)
    return "already exists" in message or "database is locked" in message


class MigrationOptions(TypedDict):
    """Keyword arguments for Alembic's context.configure (typed, so `**` checks them)."""

    render_as_batch: bool
    compare_server_default: bool


def migration_options(dialect_name: str) -> MigrationOptions:
    """How migrations/env.py sets up Alembic for this database (tests use the same).

    render_as_batch: SQLite can't ALTER most things in place, so "batch" mode copies the
    table instead (works on Postgres too).
    compare_server_default: let `alembic revision --autogenerate` notice changed column
    defaults - on Postgres ONLY. SQLite reports defaults in another format ('' vs "''"),
    so on SQLite every generated migration would get fake "default changed" steps, each
    one a hidden table rebuild in batch mode.
    """
    return MigrationOptions(
        render_as_batch=True, compare_server_default=dialect_name == "postgresql"
    )


def alembic_config(connection: Connection) -> Config:
    """Alembic set up in code (no alembic.ini needed at runtime): our migrations folder
    inside the installed package, and the caller's connection (migrations/env.py)."""
    config = Config()
    config.set_main_option("script_location", str(files("eventer_mcp") / "migrations"))
    config.attributes["connection"] = connection
    return config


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

"""Database engine and sessions (SQLModel = SQLAlchemy + Pydantic).

- engine  = the connection factory for one database (created once at startup)
- session = one unit of work; changes are saved together on commit, or not at all
"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from importlib.resources import files
from pathlib import Path
from typing import Any, TypedDict

from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, Engine, event, inspect, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine

from eventer_mcp.errors import DatabaseTooOld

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
                _use_wal(cursor)
            cursor.close()

    return engine


def _use_wal(cursor: Any) -> None:
    """Switch a SQLite file to WAL ("write-ahead log"): readers no longer wait while
    someone writes. Writers still queue (Python's driver waits up to 5 s for the lock).

    WAL is stored in the file, so this only really changes something once. That first
    switch needs the file to itself: when another process is already writing (Claude
    Desktop starts 4 servers at once on a new file), SQLite answers "database is locked"
    at once instead of waiting. WAL is only about speed, so carry on without it - the
    next connection switches the file over.
    """
    try:
        cursor.execute("PRAGMA journal_mode=WAL")
    except sqlite3.OperationalError as error:
        if "locked" not in str(error):
            raise


# SQLite waits this long (ms) for another process's migration to finish before giving up.
SQLITE_MIGRATION_WAIT_MS = 60_000
# ...and afterwards the connection goes back to the driver's usual wait (Python's sqlite3
# default timeout, 5 s), so everyday queries don't hang for a minute on a stuck lock.
SQLITE_NORMAL_WAIT_MS = 5_000


def init_db(engine: Engine) -> None:
    """Bring the tables up to date: run every Alembic migration not applied yet.

    Called at every startup (CLI, server); when nothing is new it only reads one row.
    Everything happens in ONE transaction: a crash halfway leaves the database as it was.
    Two processes may start at the same moment (Claude Desktop launches several eventer
    servers at once; a redeploy overlaps old and new): the second waits for the first's
    lock, then finds the migrations done (_lock_for_migrations).
    """
    with engine.begin() as connection:
        _lock_for_migrations(connection)
        config = alembic_config(connection)
        tables = set(inspect(connection).get_table_names())
        if "user" in tables and "alembic_version" not in tables:
            # Made by create_all before migrations existed (up to task 6.2): if its tables
            # ARE the first migration's, record that instead of creating them again.
            _check_adoptable(connection, tables)
            command.stamp(config, BASELINE_REVISION)
        command.upgrade(config, "head")


def _lock_for_migrations(connection: Connection) -> None:
    """Make this transaction the only one migrating, until it ends."""
    if connection.dialect.name == "postgresql":
        # An advisory lock held until the transaction ends: a second server waits here.
        connection.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": MIGRATION_LOCK_ID})
    elif connection.dialect.name == "sqlite":
        # Python's sqlite3 driver starts no transaction before CREATE / ALTER, so each one
        # would be saved at once (a crash halfway = a half-migrated file) and two
        # processes could both find "no tables" and both create them. BEGIN IMMEDIATE
        # opens a real transaction (SQLite can undo CREATE/ALTER too) AND takes the file's
        # write lock right now: a second process waits here, then sees the work done.
        connection.exec_driver_sql(f"PRAGMA busy_timeout = {SQLITE_MIGRATION_WAIT_MS}")
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        connection.exec_driver_sql(f"PRAGMA busy_timeout = {SQLITE_NORMAL_WAIT_MS}")


def _check_adoptable(connection: Connection, tables: set[str]) -> None:
    """Refuse to adopt a pre-migration database that isn't the first migration's schema.

    create_all never adds columns to tables that already exist, so a database made by an
    older version can lack columns added later; marked "up to date", it would crash at
    the first query that needs them. Compared with what migration 0001 builds - NOT with
    today's models, which move on with every new migration.
    """
    inspector = inspect(connection)
    missing: list[str] = []
    for table, columns in sorted(_baseline_columns().items()):
        if table not in tables:
            missing.append(f"table {table}")
            continue
        have = {column["name"] for column in inspector.get_columns(table)}
        missing += [f"{table}.{name}" for name in sorted(columns - have)]
    if missing:
        raise DatabaseTooOld(
            "This database was made by an older eventer-mcp, before migrations existed, and it "
            f"lacks: {', '.join(missing)}. It can't be upgraded automatically. Keep a copy, then "
            "start with a fresh database (move the file away, or point DATABASE_URL elsewhere)."
        )


def _baseline_columns() -> dict[str, set[str]]:
    """Every table and its columns as migration 0001 creates them - found by running it on
    a throwaway in-memory database (only when adopting, so rarely)."""
    with make_engine("sqlite://").begin() as connection:
        command.upgrade(alembic_config(connection), BASELINE_REVISION)
        inspector = inspect(connection)
        return {
            table: {column["name"] for column in inspector.get_columns(table)}
            for table in inspector.get_table_names()
            if table != "alembic_version"
        }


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

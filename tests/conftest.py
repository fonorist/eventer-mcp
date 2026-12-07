"""Shared pytest fixtures. pytest loads this file automatically for every test.

Which database the tests use:
- default: a fresh in-memory SQLite per test (fast, nothing to install);
- EVENTER_TEST_POSTGRES_URL set (CI does): every test runs on that Postgres instead.
  The schema is built ONCE by the real migrations, and all tables are emptied before
  each test. WARNING: it wipes that database - never point it at real data.
"""

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, text
from sqlmodel import Session, SQLModel

import eventer_mcp.models  # noqa: F401 - registers every table on SQLModel.metadata
from eventer_mcp.db import init_db, make_engine

POSTGRES_URL = os.environ.get("EVENTER_TEST_POSTGRES_URL", "").strip() or None


@pytest.fixture(autouse=True)
def _never_touch_the_real_database(monkeypatch: pytest.MonkeyPatch) -> None:
    """Safety net for EVERY test: if code reads settings from the environment, it gets
    an in-memory database and no token - never the developer's ~/.eventer-mcp file."""
    monkeypatch.setenv("DATABASE_URL", "sqlite://")
    monkeypatch.delenv("EVENTER_TOKEN", raising=False)


@pytest.fixture
def anyio_backend() -> str:
    """The MCP SDK is async (built on anyio). Tests marked `@pytest.mark.anyio`
    use this fixture to know which event loop to run on: plain asyncio."""
    return "asyncio"


@pytest.fixture(scope="session")
def _postgres() -> Iterator[Engine | None]:
    """The test Postgres, schema built once by the migrations - or None (SQLite run)."""
    if POSTGRES_URL is None:
        yield None
        return
    engine = make_engine(POSTGRES_URL)
    with engine.begin() as connection:  # start from nothing, every run
        connection.execute(text("DROP SCHEMA public CASCADE"))
        connection.execute(text("CREATE SCHEMA public"))
    init_db(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def engine(_postgres: Engine | None) -> Engine:
    """An empty database with all tables, for each test."""
    if _postgres is not None:
        tables = ", ".join(f'"{t.name}"' for t in SQLModel.metadata.sorted_tables)
        with _postgres.begin() as connection:
            connection.execute(text(f"TRUNCATE {tables} CASCADE"))
        return _postgres
    engine = make_engine("sqlite://")
    # create_all, not the migrations: ~35 ms faster per test. tests/unit/test_migrations.py
    # proves the migrations build exactly these tables.
    SQLModel.metadata.create_all(engine)
    return engine


@pytest.fixture(params=["sqlite_file", "postgres"])
def race_engine(request: pytest.FixtureRequest, tmp_path: Path) -> Engine:
    """For race tests (two threads, two connections, real locks). Runs each test twice:
    - on a SQLite FILE (in-memory would give both threads one shared connection);
    - on Postgres when EVENTER_TEST_POSTGRES_URL is set - the database we host on,
      where two requests REALLY run at the same time (SQLite lets one writer in at a
      time, so some races can't even happen there). Skipped without it."""
    if request.param == "postgres":
        if request.getfixturevalue("_postgres") is None:
            pytest.skip("needs EVENTER_TEST_POSTGRES_URL (runs in CI)")
        return request.getfixturevalue("engine")  # the emptied test Postgres
    engine = make_engine(f"sqlite:///{(tmp_path / 'race.db').as_posix()}")
    init_db(engine)
    return engine


@pytest.fixture
def postgres(_postgres: Engine | None, engine: Engine) -> Engine:
    """For tests that only mean something on Postgres (real row locks, real concurrency):
    the emptied test Postgres. Skipped in a SQLite run."""
    if _postgres is None:
        pytest.skip("needs EVENTER_TEST_POSTGRES_URL (runs in CI)")
    return engine


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    """A DB session on the fresh test database. Tests call commit()/flush() themselves."""
    with Session(engine) as session:
        yield session

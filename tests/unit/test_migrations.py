"""Alembic migrations (db.init_db): they build exactly the models' tables, adopt a
database made before migrations existed, and survive two servers starting at once."""

import threading
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from pytest_check import check
from sqlalchemy import Engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, SQLModel, select

from eventer_mcp import db
from eventer_mcp.db import (
    BASELINE_REVISION,
    alembic_config,
    init_db,
    make_engine,
    migration_options,
    session_scope,
)
from eventer_mcp.models import User
from eventer_mcp.services.users import create_user

OUR_TABLES = sorted(table.name for table in SQLModel.metadata.sorted_tables)


def _differences(engine: Engine) -> list[object]:
    """What `alembic revision --autogenerate` would put in a new migration right now:
    the same options as migrations/env.py (db.migration_options)."""
    with engine.connect() as connection:
        opts = {"compare_type": True, **migration_options(connection.dialect.name)}
        context = MigrationContext.configure(connection, opts=opts)
        return list(compare_metadata(context, SQLModel.metadata))


def _revision(engine: Engine) -> str | None:
    with engine.connect() as connection:
        return MigrationContext.configure(connection).get_current_revision()


def test_migrations_build_exactly_the_models_tables_on_sqlite() -> None:
    # Arrange
    engine = make_engine("sqlite://")

    # Act
    init_db(engine)

    # Assert - nothing left to change, so a migration generated on SQLite starts empty.
    # (Column defaults are compared on Postgres only - next test, and db.migration_options.)
    assert _differences(engine) == []


def test_migrations_build_exactly_the_models_tables_on_postgres(postgres: Engine) -> None:
    # Act - the test Postgres was built by init_db (conftest)
    differences = _differences(postgres)  # defaults compared too

    # Assert
    assert differences == []


def test_a_database_from_before_migrations_is_adopted_and_keeps_its_data(
    tmp_path: Path,
) -> None:
    """Up to task 6.2 the tables came from create_all: those ARE the first migration."""
    # Arrange - an old-style database with a user in it
    engine = make_engine(f"sqlite:///{(tmp_path / 'old.db').as_posix()}")
    SQLModel.metadata.create_all(engine)
    with session_scope(engine) as session:
        dana = create_user(session, "Dana").user.id

    # Act
    init_db(engine)

    # Assert - marked as migrated (not created again), and Dana is still there
    with Session(engine) as session:
        users = session.exec(select(User.id)).all()
    assert (_revision(engine), users) == (BASELINE_REVISION, [dana])


def test_starting_again_changes_nothing() -> None:
    # Arrange
    engine = make_engine("sqlite://")
    init_db(engine)

    # Act
    init_db(engine)

    # Assert
    assert (_revision(engine), sorted(inspect(engine).get_table_names())) == (
        BASELINE_REVISION,
        sorted([*OUR_TABLES, "alembic_version"]),
    )


def test_migrations_can_be_undone_and_redone() -> None:
    """downgrade() must work too: it's how a bad migration gets rolled back."""
    # Arrange
    engine = make_engine("sqlite://")
    init_db(engine)
    with engine.begin() as connection:
        command.downgrade(alembic_config(connection), "base")
    tables_after_undo = set(inspect(engine).get_table_names())

    # Act
    init_db(engine)

    # Assert
    with check:
        assert tables_after_undo == {"alembic_version"}
    with check:
        assert sorted(inspect(engine).get_table_names()) == sorted([*OUR_TABLES, "alembic_version"])


def _lost_race() -> OperationalError:
    return OperationalError("CREATE TABLE user", {}, Exception('table "user" already exists'))


def test_sqlite_retries_once_when_another_process_created_the_tables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Claude Desktop starts several eventer servers at once on one SQLite file: the
    one that loses the race migrates again and finds everything done."""
    # Arrange
    calls: list[str] = []

    def lose_the_first_time(engine: Engine) -> None:
        calls.append("migrate")
        if len(calls) == 1:
            raise _lost_race()

    monkeypatch.setattr(db, "_migrate_once", lose_the_first_time)

    # Act
    init_db(make_engine("sqlite://"))

    # Assert
    assert calls == ["migrate", "migrate"]


def test_other_database_errors_are_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    calls: list[str] = []

    def broken(engine: Engine) -> None:
        calls.append("migrate")
        raise OperationalError("SELECT 1", {}, Exception("disk I/O error"))

    monkeypatch.setattr(db, "_migrate_once", broken)

    # Act + Assert
    with pytest.raises(OperationalError, match="disk I/O error"):
        init_db(make_engine("sqlite://"))
    assert calls == ["migrate"]


def test_two_servers_migrating_an_empty_postgres_at_once_both_succeed(postgres: Engine) -> None:
    """A redeploy briefly runs the old and the new server together: the advisory lock
    makes the second wait, then it finds the migrations done."""
    # Arrange - a brand-new, empty database next to the test one
    url = make_url(str(postgres.url.render_as_string(hide_password=False)))
    fresh_url = url.set(database="eventer_migration_race")
    with postgres.connect().execution_options(isolation_level="AUTOCOMMIT") as admin:
        admin.execute(text("DROP DATABASE IF EXISTS eventer_migration_race"))
        admin.execute(text("CREATE DATABASE eventer_migration_race"))
    engines = [make_engine(fresh_url.render_as_string(hide_password=False)) for _ in range(2)]
    start = threading.Barrier(2)
    errors: list[BaseException] = []

    def start_server(engine: Engine) -> None:
        start.wait()
        try:
            init_db(engine)
        except BaseException as error:  # noqa: BLE001 - collected and checked below
            errors.append(error)

    threads = [threading.Thread(target=start_server, args=(e,)) for e in engines]

    # Act
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    # Assert
    revision = _revision(engines[0])
    for engine in engines:
        engine.dispose()
    with postgres.connect().execution_options(isolation_level="AUTOCOMMIT") as admin:
        admin.execute(text("DROP DATABASE eventer_migration_race"))  # leave nothing behind
    assert (errors, revision) == ([], BASELINE_REVISION)


@pytest.mark.parametrize(("dialect", "compare"), [("postgresql", True), ("sqlite", False)])
def test_default_changes_are_compared_on_postgres_only(dialect: str, compare: bool) -> None:
    """On SQLite they'd add 4 fake "default changed" steps to every generated migration."""
    # Act
    options = migration_options(dialect)

    # Assert
    assert options == {"render_as_batch": True, "compare_server_default": compare}

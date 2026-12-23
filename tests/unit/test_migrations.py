"""Alembic migrations (db.init_db): they build exactly the models' tables, adopt a
database made before migrations existed, and survive two servers starting at once."""

import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from pytest_check import check
from sqlalchemy import Connection, Engine, inspect, text
from sqlalchemy.engine import make_url
from sqlmodel import Session, SQLModel, col, select

from eventer_mcp import cli, db
from eventer_mcp.db import (
    BASELINE_REVISION,
    alembic_config,
    init_db,
    make_engine,
    migration_options,
    session_scope,
)
from eventer_mcp.errors import DatabaseTooOld, MigrationFailed
from eventer_mcp.models import Membership, User
from eventer_mcp.services.events import create_event
from eventer_mcp.services.users import create_user

OUR_TABLES = sorted(table.name for table in SQLModel.metadata.sorted_tables)


def _head() -> str | None:
    """The newest migration's revision id (what every database ends up at)."""
    with make_engine("sqlite://").connect() as connection:
        return ScriptDirectory.from_config(alembic_config(connection)).get_current_head()


HEAD = _head()


def _make_pre_migration_database(engine: Engine) -> None:
    """A database as create_all made it before migrations existed (up to task 6.2): the
    tables of migration 0001 - NOT today's models, which have moved on since - and no
    alembic_version table."""
    with engine.begin() as connection:
        command.upgrade(alembic_config(connection), BASELINE_REVISION)
        connection.exec_driver_sql("DROP TABLE alembic_version")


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
    _make_pre_migration_database(engine)
    with engine.begin() as connection:  # 0001's user table (no models: they've moved on)
        connection.exec_driver_sql(
            "INSERT INTO user (id, display_name, token_hash, is_local, created_at) "
            "VALUES ('usr_dana00', 'Dana', 'hash-of-danas-token', 0, '2026-12-01 18:00:00')"
        )
    dana = "usr_dana00"

    # Act
    init_db(engine)

    # Assert - adopted at 0001 and brought up to date (not created again), Dana still there
    with Session(engine) as session:
        users = session.exec(select(User.id)).all()
    assert (_revision(engine), users) == (HEAD, [dana])


def test_migration_0002_keeps_old_removals_as_removed_by_the_host(tmp_path: Path) -> None:
    """Every removal before migration 0002 was the host's: left_themselves = false."""
    # Arrange - a 0001 database with one removal in it
    engine = make_engine(f"sqlite:///{(tmp_path / 'at-0001.db').as_posix()}")
    with engine.begin() as connection:
        command.upgrade(alembic_config(connection), BASELINE_REVISION)
        for sql in (
            "INSERT INTO user (id, display_name, token_hash, is_local, created_at) "
            "VALUES ('usr_dana00', 'Dana', 'hash-of-danas-token', 0, '2026-12-01 18:00:00')",
            "INSERT INTO event (id, title, event_date, currency, created_at) "
            "VALUES ('evt_party0', 'Party', '2026-12-31', 'ILS', '2026-12-01 18:00:00')",
            "INSERT INTO removedguest (event_id, user_id, removed_at) "
            "VALUES ('evt_party0', 'usr_dana00', '2026-12-02 18:00:00')",
        ):
            connection.exec_driver_sql(sql)

    # Act
    init_db(engine)

    # Assert - still there, as a removal
    with engine.connect() as connection:
        rows = connection.exec_driver_sql("SELECT user_id, left_themselves FROM removedguest").all()
    assert (_revision(engine), [tuple(r) for r in rows]) == (HEAD, [("usr_dana00", 0)])


def test_starting_again_changes_nothing() -> None:
    # Arrange
    engine = make_engine("sqlite://")
    init_db(engine)

    # Act
    init_db(engine)

    # Assert
    assert (_revision(engine), sorted(inspect(engine).get_table_names())) == (
        HEAD,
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


def test_a_migration_that_fails_halfway_leaves_the_sqlite_file_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Python's sqlite3 saves each CREATE at once unless a transaction is open: without
    db._lock_for_migrations' BEGIN, a crash halfway would leave half the tables behind."""
    # Arrange - a "migration" that creates a table, then crashes
    engine = make_engine(f"sqlite:///{(tmp_path / 'new.db').as_posix()}")

    def create_then_crash(config: Config, revision: str) -> None:  # noqa: ARG001
        config.attributes["connection"].exec_driver_sql("CREATE TABLE half_done (x INTEGER)")
        raise RuntimeError("power cut")

    monkeypatch.setattr(command, "upgrade", create_then_crash)

    # Act
    with pytest.raises(RuntimeError, match="power cut"):
        init_db(engine)

    # Assert - nothing of it was kept
    assert inspect(engine).get_table_names() == []


def _with_party(tmp_path: Path) -> Engine:
    """A migrated SQLite FILE holding data that points at `user`: George hosts a party
    (his membership row points at his user row)."""
    engine = make_engine(f"sqlite:///{(tmp_path / 'party.db').as_posix()}")
    init_db(engine)
    with session_scope(engine) as session:
        george = create_user(session, "George").user.id
        create_event(session, george, title="NYE", event_date="2026-12-31")
    return engine


def _members(engine: Engine) -> list[str]:
    """Names of the people with a membership that points at a real user."""
    with Session(engine) as session:
        query = select(User.display_name).join(Membership, col(Membership.user_id) == User.id)
        return list(session.exec(query).all())


def _then(monkeypatch: pytest.MonkeyPatch, extra_step: Callable[[Connection], object]) -> None:
    """Make the next init_db run `extra_step` like a new migration would (after the real
    upgrade, on the migration's own connection and transaction)."""
    real_upgrade = command.upgrade

    def upgrade_then_extra_step(config: Config, revision: str) -> None:
        real_upgrade(config, revision)
        extra_step(config.attributes["connection"])

    monkeypatch.setattr(command, "upgrade", upgrade_then_extra_step)


def _rebuild_user_table(connection: Connection) -> None:
    """What Alembic does on SQLite to change a column (render_as_batch): copy the table,
    DROP the old one, rename the copy - here forced for `user`, which others point at."""
    operations = Operations(MigrationContext.configure(connection))
    with operations.batch_alter_table("user", recreate="always") as batch:
        batch.alter_column("display_name", existing_type=sa.String(60), nullable=False)


def test_a_migration_can_rebuild_a_table_others_point_at_on_a_file_with_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of 6.6: with foreign keys ON, dropping the old `user` table during a batch
    rebuild fails ("FOREIGN KEY constraint failed") - the server wouldn't start after the
    next migration. They're switched off for the migration (SQLite only)."""
    # Arrange
    engine = _with_party(tmp_path)
    _then(monkeypatch, _rebuild_user_table)

    # Act
    init_db(engine)

    # Assert - the data survived the rebuild
    assert _members(engine) == ["George"]


def test_a_migration_that_leaves_a_broken_link_is_undone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Foreign keys are off while migrating, so they're checked once at the end: a row
    pointing at nothing makes the whole migration roll back."""
    # Arrange - a "migration" that leaves a membership of a user who doesn't exist
    engine = _with_party(tmp_path)
    _then(
        monkeypatch,
        lambda connection: connection.exec_driver_sql(
            "UPDATE membership SET user_id = 'usr_nobody'"
        ),
    )

    # Act
    with pytest.raises(MigrationFailed, match="pointing at nothing in: membership"):
        init_db(engine)

    # Assert - undone: the membership still points at George
    assert _members(engine) == ["George"]


def test_a_broken_link_already_in_the_file_does_not_stop_the_server(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Review of 6.6: the link check must only blame what the migration did. A row that
    was already broken (written with foreign keys off: the sqlite3 command line, an old
    version) used to stop EVERY startup with "the migration left broken links"."""
    # Arrange - an up-to-date file with a claim pointing at an item that doesn't exist
    engine = _with_party(tmp_path)
    raw = sqlite3.connect(tmp_path / "party.db")  # foreign keys off: sqlite3's default
    user_id = raw.execute("SELECT id FROM user").fetchone()[0]
    raw.execute(
        "INSERT INTO claim (item_id, user_id, quantity, created_at) "
        "VALUES ('itm_gone', ?, 1, '2026-12-01')",
        (user_id,),
    )
    raw.commit()
    raw.close()

    # Act - a plain restart (nothing to migrate)
    init_db(engine)

    # Assert - started, and the old problem is reported, not hidden
    assert "already has 1 broken foreign key link(s) (claim)" in caplog.text


@pytest.mark.parametrize("migration_fails", [False, True], ids=["after_success", "after_failure"])
def test_the_connection_is_back_to_normal_after_migrating(
    migration_fails: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The migration connection goes back to the pool: foreign keys must be ON again and
    the lock wait back to 5 s - also when the migration failed."""
    # Arrange - in-memory SQLite: one shared connection, so we see the very same one
    engine = make_engine("sqlite://")
    if migration_fails:

        def crash(_config: Config, _revision: str) -> None:
            raise RuntimeError("boom")

        monkeypatch.setattr(command, "upgrade", crash)

    # Act
    if migration_fails:
        with pytest.raises(RuntimeError, match="boom"):
            init_db(engine)
    else:
        init_db(engine)
    with engine.connect() as connection:
        settings = (
            connection.exec_driver_sql("PRAGMA foreign_keys").scalar(),
            connection.exec_driver_sql("PRAGMA busy_timeout").scalar(),
        )

    # Assert
    assert settings == (1, db.SQLITE_NORMAL_WAIT_MS)


_START_TOGETHER = """
import sys, time
from alembic import command
from eventer_mcp.db import init_db, make_engine

url, start_at = sys.argv[1], float(sys.argv[2])
real_upgrade = command.upgrade

def slow_upgrade(config, revision):
    # Widen the race on purpose: everyone has looked ("no tables yet") before anyone
    # creates them. Without the lock, the later ones fail with "already exists".
    time.sleep(0.5)
    real_upgrade(config, revision)

command.upgrade = slow_upgrade
time.sleep(max(0.0, start_at - time.time()))  # all processes start at the same moment
init_db(make_engine(url))
"""


def test_several_processes_migrating_one_new_sqlite_file_at_once_all_succeed(
    tmp_path: Path,
) -> None:
    """Claude Desktop starts 4 eventer servers at once on one SQLite file - real processes
    here, not threads: each waits for the file's write lock, then finds the work done."""
    # Arrange
    db_url = f"sqlite:///{(tmp_path / 'shared.db').as_posix()}"
    start_at = time.time() + 2.0  # time for all of them to start Python and import

    # Act
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", _START_TOGETHER, db_url, str(start_at)],
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(4)
    ]
    results = [(p.wait(timeout=120), p.stderr.read() if p.stderr else "") for p in processes]

    # Assert - every one started fine, and the file is migrated exactly once
    with check:
        assert [code for code, _ in results] == [0, 0, 0, 0], [err for _, err in results]
    with check:
        assert _revision(make_engine(db_url)) == HEAD


@pytest.mark.parametrize(
    ("make_it_old", "reported"),
    [
        ("ALTER TABLE membership DROP COLUMN excludes", "lacks: membership.excludes."),
        ("DROP TABLE santapair", "lacks: table santapair."),
    ],
    ids=["missing_column", "missing_table"],
)
def test_an_old_database_missing_something_is_refused_and_left_alone(
    tmp_path: Path, make_it_old: str, reported: str
) -> None:
    """create_all never adds columns to existing tables: a database from before some
    column existed must not be marked "up to date" (it would crash at the first query)."""
    # Arrange - an old-style database that lacks part of migration 0001's schema
    engine = make_engine(f"sqlite:///{(tmp_path / 'older.db').as_posix()}")
    _make_pre_migration_database(engine)
    with engine.begin() as connection:
        connection.exec_driver_sql(make_it_old)

    # Act
    with pytest.raises(DatabaseTooOld) as refused:
        init_db(engine)

    # Assert - says exactly what's missing, and nothing was stamped
    with check:
        assert reported in str(refused.value)
    with check:
        assert "alembic_version" not in inspect(engine).get_table_names()


def test_the_cli_says_so_instead_of_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange - the same too-old database behind DATABASE_URL
    db_file = tmp_path / "older.db"
    engine = make_engine(f"sqlite:///{db_file.as_posix()}")
    _make_pre_migration_database(engine)
    with engine.begin() as connection:
        connection.exec_driver_sql("ALTER TABLE membership DROP COLUMN excludes")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file.as_posix()}")

    # Act
    exit_code = cli.main(["user", "create", "--name", "Dana"])

    # Assert
    with check:
        assert exit_code == 2
    with check:
        assert capsys.readouterr().err.startswith("Error: This database was made by an older")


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
    assert (errors, revision) == ([], HEAD)


@pytest.mark.parametrize(("dialect", "compare"), [("postgresql", True), ("sqlite", False)])
def test_default_changes_are_compared_on_postgres_only(dialect: str, compare: bool) -> None:
    """On SQLite they'd add 4 fake "default changed" steps to every generated migration."""
    # Act
    options = migration_options(dialect)

    # Assert
    assert options == {"render_as_batch": True, "compare_server_default": compare}


def test_a_failing_restore_keeps_the_real_error_and_drops_the_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If putting the settings back fails too (a broken connection), the migration's own
    error must still be the one raised - and that connection (foreign keys OFF) must
    never be handed out again."""
    # Arrange - the migration crashes, and so does the restore afterwards
    engine = make_engine(f"sqlite:///{(tmp_path / 'x.db').as_posix()}")
    real_pragmas = db._sqlite_pragmas  # pyright: ignore[reportPrivateUsage]

    def restore_fails(connection: Connection, *, foreign_keys: str, busy_timeout: int) -> None:
        if foreign_keys == "ON":
            raise sqlite3.OperationalError("connection lost")
        real_pragmas(connection, foreign_keys=foreign_keys, busy_timeout=busy_timeout)

    def crash(_config: Config, _revision: str) -> None:
        raise RuntimeError("the real problem")

    monkeypatch.setattr(db, "_sqlite_pragmas", restore_fails)
    monkeypatch.setattr(command, "upgrade", crash)

    # Act + Assert - the real error, not "connection lost"
    with pytest.raises(RuntimeError, match="the real problem"):
        init_db(engine)

    # Assert - the next connection is a fresh one: foreign keys on
    monkeypatch.undo()
    with engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1


def test_the_cli_reports_a_failed_migration_in_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange - a "migration" that leaves a broken link
    _with_party(tmp_path)
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'party.db').as_posix()}")
    _then(
        monkeypatch,
        lambda connection: connection.exec_driver_sql(
            "UPDATE membership SET user_id = 'usr_nobody'"
        ),
    )

    # Act
    exit_code = cli.main(["user", "create", "--name", "Dana"])

    # Assert
    with check:
        assert exit_code == 2
    with check:
        assert capsys.readouterr().err.startswith("Error: A migration left 1 row(s)")

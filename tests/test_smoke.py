"""Fast checks for the package and the command line (no server is actually started)."""

from pathlib import Path

import pytest
import uvicorn
from alembic import command
from pytest_check import check
from sqlalchemy import inspect
from sqlmodel import Session

import eventer_mcp
from eventer_mcp import cli, runtime
from eventer_mcp.app import mcp
from eventer_mcp.db import alembic_config, init_db, make_engine, session_scope
from eventer_mcp.services.users import (
    create_user,
    end_access,
    find_user_by_token,
    get_or_create_local_user,
)


def test_package_has_version() -> None:
    # Act
    version = eventer_mcp.__version__

    # Assert
    assert version


def test_cli_default_is_stdio() -> None:
    # Arrange
    parser = cli.build_parser()

    # Act
    args = parser.parse_args(["run"])

    # Assert
    assert args.transport == "stdio"


def test_cli_runs_http_with_an_http_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange - a fake uvicorn.run records what it would serve, and the runtime at that moment
    runtime.set_runtime(None)
    seen: list[tuple[str, int, str]] = []

    def fake_run(app: object, host: str, port: int) -> None:
        installed = runtime.installed_runtime()
        seen.append((host, port, installed.transport if installed else "NOT SET"))

    monkeypatch.setattr(uvicorn, "run", fake_run)
    monkeypatch.setenv("PORT", "9123")

    # Act
    exit_code = cli.main(["run", "--transport", "http"])

    # Assert - local by default, PORT honoured, HTTP identity rules installed first
    assert (exit_code, seen) == (0, [("127.0.0.1", 9123, "http")])


def test_cli_http_refuses_a_public_host_without_allowed_hosts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange
    monkeypatch.setenv("HOST", "0.0.0.0")
    monkeypatch.delenv("EVENTER_ALLOWED_HOSTS", raising=False)
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: pytest.fail("must not serve"))

    # Act
    exit_code = cli.main(["run", "--transport", "http"])

    # Assert
    with check:
        assert exit_code == 2
    with check:
        assert "set EVENTER_ALLOWED_HOSTS" in capsys.readouterr().err


def test_cli_http_refuses_a_public_host_without_database_url_before_touching_any_db(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """The fallback would be a SQLite file inside the container (lost on restart). And a
    misconfigured start must not migrate anything first: no database file appears."""
    # Arrange
    monkeypatch.setattr(Path, "home", lambda: tmp_path)  # where the fallback file would go
    monkeypatch.delenv("DATABASE_URL")
    monkeypatch.setenv("HOST", "0.0.0.0")
    monkeypatch.setenv("EVENTER_ALLOWED_HOSTS", "eventer.example.com")
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: pytest.fail("must not serve"))

    # Act
    exit_code = cli.main(["run", "--transport", "http"])

    # Assert
    with check:
        assert exit_code == 2
    with check:
        assert "without DATABASE_URL" in capsys.readouterr().err
    with check:
        assert list(tmp_path.iterdir()) == []  # no ~/.eventer-mcp/eventer.db was made


def test_cli_http_bad_port_is_a_clean_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange
    monkeypatch.setenv("PORT", "eighty")
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: pytest.fail("must not serve"))

    # Act
    exit_code = cli.main(["run", "--transport", "http"])

    # Assert - one "Error:" line with the fix, not a traceback
    with check:
        assert exit_code == 2
    with check:
        assert capsys.readouterr().err.startswith("Error: PORT must be a number")


def test_cli_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    # Arrange
    argv = ["--version"]

    # Act - argparse prints the version and exits; capsys captures what was printed
    with pytest.raises(SystemExit):
        cli.main(argv)

    # Assert
    assert "eventer-mcp" in capsys.readouterr().out


# parametrize = run this same test 3 times, once per argv value.
@pytest.mark.parametrize("argv", [[], ["run"], ["run", "--transport", "stdio"]])
def test_cli_runs_stdio_server_with_a_stdio_runtime(
    monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> None:
    # Arrange - monkeypatch swaps mcp.run for a fake that records the transport AND the
    # runtime installed at that moment, so main() doesn't block on a real server.
    runtime.set_runtime(None)
    seen: list[tuple[str, str]] = []

    def fake_run(transport: str) -> None:
        installed = runtime.installed_runtime()  # what the CLI set - no lazy fallback here
        seen.append((transport, installed.transport if installed else "NOT SET"))

    monkeypatch.setattr(mcp, "run", fake_run)

    # Act
    exit_code = cli.main(argv)

    # Assert - the runtime was built BEFORE serving, with matching transport rules
    assert (exit_code, seen) == (0, [("stdio", "stdio")])


def test_cli_user_create_prints_a_working_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange - a throwaway database file, so the real ~/.eventer-mcp is never touched
    db_url = f"sqlite:///{(tmp_path / 'test.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)

    # Act
    exit_code = cli.main(["user", "create", "--name", "Dana"])

    # Assert - the printed token really belongs to the new user
    output = capsys.readouterr().out
    token = next(word for word in output.split() if word.startswith("etk_"))
    with Session(make_engine(db_url)) as session:
        user = find_user_by_token(session, token)
    assert exit_code == 0
    assert user is not None and user.display_name == "Dana"


def test_cli_user_create_rejects_a_bad_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'test.db').as_posix()}")

    # Act
    exit_code = cli.main(["user", "create", "--name", "   "])

    # Assert - error on stderr, nothing on stdout
    captured = capsys.readouterr()
    assert (exit_code, captured.out) == (1, "")
    assert "can't be empty" in captured.err


def test_cli_rotate_token_replaces_the_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange - Dana exists; `user list` shows her id
    db_url = f"sqlite:///{(tmp_path / 'test.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    cli.main(["user", "create", "--name", "Dana"])
    old = next(w for w in capsys.readouterr().out.split() if w.startswith("etk_"))
    cli.main(["user", "list"])
    dana_id = capsys.readouterr().out.split()[0]

    # Act
    exit_code = cli.main(["user", "rotate-token", "--id", dana_id])

    # Assert - the printed token is Dana's now; the old one is dead
    new = next(w for w in capsys.readouterr().out.split() if w.startswith("etk_"))
    with Session(make_engine(db_url)) as session:
        owner_new, owner_old = find_user_by_token(session, new), find_user_by_token(session, old)
    with check:
        assert exit_code == 0
    with check:
        assert owner_new is not None and owner_new.id == dana_id
    with check:
        assert owner_old is None


def test_cli_rotate_token_of_an_unknown_id(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Act
    exit_code = cli.main(["user", "rotate-token", "--id", "usr_nobody"])

    # Assert
    with check:
        assert exit_code == 1
    with check:
        assert "user list" in capsys.readouterr().err


def test_cli_user_list_when_empty(capsys: pytest.CaptureFixture[str]) -> None:
    # Act
    exit_code = cli.main(["user", "list"])

    # Assert
    with check:
        assert exit_code == 0
    with check:
        assert capsys.readouterr().out.startswith("No users yet.")


def test_cli_user_list_never_migrates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Read-only: pointed at the hosted database it must not take the migration lock or
    change a table. On a database without tables it just finds no users."""
    # Arrange - an existing database file without tables
    (tmp_path / "empty.db").touch()
    db_url = f"sqlite:///{(tmp_path / 'empty.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)

    # Act
    exit_code = cli.main(["user", "list"])

    # Assert - no tables were created (not even alembic_version)
    with check:
        assert (exit_code, capsys.readouterr().out.startswith("No users yet.")) == (0, True)
    with check:
        assert inspect(make_engine(db_url)).get_table_names() == []


def test_cli_user_list_does_not_create_a_missing_database_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """On a fresh machine `user list` must not leave an empty ~/.eventer-mcp/eventer.db."""
    # Arrange
    db_file = tmp_path / "nested" / "eventer.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file.as_posix()}")

    # Act
    exit_code = cli.main(["user", "list"])

    # Assert
    with check:
        assert (exit_code, capsys.readouterr().out.startswith("No users yet.")) == (0, True)
    with check:
        assert not db_file.parent.exists()  # neither the file nor its folder


def test_cli_user_list_marks_the_local_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange - the local user "Me" exists (stdio without a token created it)
    db_url = f"sqlite:///{(tmp_path / 'test.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    engine = make_engine(db_url)
    init_db(engine)
    with session_scope(engine) as session:
        get_or_create_local_user(session)

    # Act
    cli.main(["user", "list"])

    # Assert
    assert capsys.readouterr().out.rstrip().endswith("Me  (local user, stdio without a token)")


def test_cli_user_list_marks_forgotten_users_and_rotate_refuses_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Review of PR #9: a forgotten user is marked, and rotate-token can't revive them."""
    # Arrange - Dana was forgotten (the admin endpoint's first step)
    db_url = f"sqlite:///{(tmp_path / 'test.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    engine = make_engine(db_url)
    init_db(engine)
    with session_scope(engine) as session:
        dana = create_user(session, "Dana").user.id
        end_access(session, dana)

    # Act
    cli.main(["user", "list"])
    listed = capsys.readouterr().out
    exit_code = cli.main(["user", "rotate-token", "--id", dana])

    # Assert
    with check:
        assert listed.rstrip().endswith("Dana  (forgotten: no access)")
    with check:
        assert (exit_code, "was forgotten" in capsys.readouterr().err) == (1, True)


def test_cli_user_list_reads_a_database_from_before_migration_0003(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`user list` never migrates: on a database without user.forgotten_at it must still
    list everyone (that column is read only if it exists)."""
    # Arrange - a database at migration 0002 with one user
    db_url = f"sqlite:///{(tmp_path / 'at-0002.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    with make_engine(db_url).begin() as connection:
        command.upgrade(alembic_config(connection), "0002")
        connection.exec_driver_sql(
            "INSERT INTO user (id, display_name, token_hash, is_local, created_at) "
            "VALUES ('usr_dana00', 'Dana', 'hash', 0, '2026-12-01 18:00:00')"
        )

    # Act
    exit_code = cli.main(["user", "list"])

    # Assert
    assert (exit_code, capsys.readouterr().out.strip()) == (0, "usr_dana00  Dana")


def test_cli_http_refuses_a_short_admin_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange
    monkeypatch.setenv("EVENTER_ADMIN_KEY", "too-short")
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: pytest.fail("must not serve"))

    # Act
    exit_code = cli.main(["run", "--transport", "http"])

    # Assert
    with check:
        assert exit_code == 2
    with check:
        assert "EVENTER_ADMIN_KEY must be at least 32 characters" in capsys.readouterr().err

"""Fast checks for the package and the command line (no server is actually started)."""

from pathlib import Path

import pytest
from sqlmodel import Session

import eventer_mcp
from eventer_mcp import cli
from eventer_mcp.db import make_engine
from eventer_mcp.services.users import find_user_by_token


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


def test_cli_http_not_ready_yet() -> None:
    # Arrange
    argv = ["run", "--transport", "http"]

    # Act
    exit_code = cli.main(argv)

    # Assert - exit code 2 = "can't do that yet". Replaced by a real test in M6.
    assert exit_code == 2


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
    from eventer_mcp import runtime
    from eventer_mcp.app import mcp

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

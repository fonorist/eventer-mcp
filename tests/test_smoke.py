"""Fast checks for the package and the command line (no server is actually started)."""

import pytest

import eventer_mcp
from eventer_mcp import cli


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
def test_cli_runs_stdio_server(monkeypatch: pytest.MonkeyPatch, argv: list[str]) -> None:
    # Arrange - monkeypatch swaps mcp.run for a fake that only records its argument, so
    # main() doesn't block on a real server. The original is restored after the test.
    from eventer_mcp.app import mcp

    calls: list[str] = []
    monkeypatch.setattr(mcp, "run", lambda transport: calls.append(transport))

    # Act
    exit_code = cli.main(argv)

    # Assert
    assert (exit_code, calls) == (0, ["stdio"])

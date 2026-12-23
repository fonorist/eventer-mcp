"""Command-line entry point: `eventer-mcp`.

`eventer-mcp` alone runs the server over stdio (what Claude Desktop launches).
Important: in stdio mode stdout carries the MCP protocol, so never print() to it.
"""

import argparse
import sys
from collections.abc import Sequence
from typing import TYPE_CHECKING

from eventer_mcp import __version__
from eventer_mcp.errors import StartupError  # no dependencies: --help stays light

if TYPE_CHECKING:  # only for type hints: keeps `--help` from loading SQLAlchemy
    from sqlalchemy import Engine


def build_parser() -> argparse.ArgumentParser:
    """Define the command line: `eventer-mcp [--version] [run --transport stdio|http]`.

    Kept separate from main() so tests can check parsing without starting a server.
    """
    parser = argparse.ArgumentParser(prog="eventer-mcp", description=__doc__)
    parser.add_argument("--version", action="version", version=f"eventer-mcp {__version__}")
    sub = parser.add_subparsers(dest="command")

    run = sub.add_parser("run", help="run the MCP server (default)")
    # stdio = local, launched by Claude Desktop/Code. http = hosted server (token required).
    run.add_argument("--transport", choices=["stdio", "http"], default="stdio")

    # `eventer-mcp user create --name Dana` -> prints the new user's token once.
    user = sub.add_parser("user", help="manage users")
    user_sub = user.add_subparsers(dest="user_command", required=True)
    create = user_sub.add_parser("create", help="create a user and print their token")
    create.add_argument("--name", required=True, help="display name, e.g. Dana")
    user_sub.add_parser("list", help="list users: ids and names (never tokens)")
    # `eventer-mcp user rotate-token --id usr_x` -> new token; the old one stops working.
    rotate = user_sub.add_parser("rotate-token", help="replace a user's token (e.g. it leaked)")
    rotate.add_argument("--id", required=True, help="the user's id, from `user list`")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI. Returns the process exit code (0 = success).

    `argv` lets tests pass arguments directly; None means "use the real command line".
    pyproject.toml maps the `eventer-mcp` command to this function ([project.scripts]).
    """
    args = build_parser().parse_args(argv)
    try:
        return _dispatch(args)
    except StartupError as error:  # the database can't be brought up to date (db.init_db)
        print(f"Error: {error}", file=sys.stderr)
        return 2


def _dispatch(args: argparse.Namespace) -> int:
    """Run the chosen command (main() turns startup errors into one "Error:" line)."""
    # No subcommand given -> behave like `run`, so the Claude Desktop config stays short.
    command = args.command or "run"
    transport = getattr(args, "transport", "stdio")

    if command == "run":
        if transport == "http":
            return _run_http()
        # Imported here, not at the top, so `--help` and `--version` don't load the
        # whole server and SDK.
        from eventer_mcp.app import mcp
        from eventer_mcp.runtime import build_runtime, set_runtime

        # Build the runtime BEFORE serving, with the transport we're about to serve:
        # the identity rules must match it.
        set_runtime(build_runtime("stdio"))
        # Blocks until the client (e.g. Claude Desktop) closes the connection.
        mcp.run("stdio")
    elif command == "user":
        if args.user_command == "list":
            return _list_users()
        if args.user_command == "rotate-token":
            return _rotate_token(args.id)
        return _create_user(args.name)
    return 0


def _run_http() -> int:
    """Serve over HTTP (the hosted server): every request needs a bearer token."""
    import uvicorn

    from eventer_mcp.config import load_settings
    from eventer_mcp.http_app import build_http_app, check_settings
    from eventer_mcp.runtime import build_runtime, set_runtime

    # Settings first, checked BEFORE the database is touched: a misconfigured server
    # (bad PORT, public HOST without EVENTER_ALLOWED_HOSTS or DATABASE_URL, short admin
    # key) says what to fix and stops - without running migrations on anything.
    try:
        settings = load_settings(http=True)
        check_settings(settings)
    except ValueError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    # Same rule as stdio: the runtime is built BEFORE serving, with HTTP's identity rules
    # (a verified token, never the local user "Me").
    runtime = build_runtime("http", settings)
    app = build_http_app(runtime)
    set_runtime(runtime)
    # Blocks until the process is stopped (Ctrl+C locally, the host on redeploy).
    uvicorn.run(app, host=runtime.settings.host, port=runtime.settings.port)
    return 0


def _engine() -> "Engine":
    """The configured database (DATABASE_URL, or the local SQLite file), tables created."""
    from eventer_mcp.config import load_settings
    from eventer_mcp.db import init_db, make_engine

    engine = make_engine(load_settings().database_url)
    init_db(engine)
    return engine


def _print_token(token: str) -> None:
    print(f"Token (shown only now - keep it secret): {token}")
    print('Claude Desktop config: "env": { "EVENTER_TOKEN": "<the token>" }')


def _list_users() -> int:
    """Read-only, so it never migrates: pointed at the hosted database it must not take
    the migration lock or change any table. A database without tables has no users -
    and a SQLite file that doesn't exist yet isn't created just to say so."""
    from pathlib import Path

    from sqlalchemy import inspect, make_url

    from eventer_mcp.config import load_settings
    from eventer_mcp.db import make_engine, session_scope
    from eventer_mcp.services.users import UserRow, list_users

    database_url = load_settings().database_url
    url = make_url(database_url)
    missing_file = (
        url.get_backend_name() == "sqlite"
        and url.database not in (None, "", ":memory:")
        and not Path(url.database).exists()
    )
    rows: list[UserRow] = []
    engine = None if missing_file else make_engine(database_url)
    if engine is not None and inspect(engine).has_table("user"):
        with session_scope(engine) as session:
            rows = list_users(session)
    if not rows:
        print("No users yet. Create one with: eventer-mcp user create --name <name>")
    for row in rows:
        note = "  (local user, stdio without a token)" if row.is_local else ""
        if row.forgotten:
            note = "  (forgotten: no access)"
        print(f"{row.id}  {row.display_name}{note}")
    return 0


def _rotate_token(user_id: str) -> int:
    """Replace a user's token and print the new one ONCE; the old one is dead from now."""
    from eventer_mcp.db import session_scope
    from eventer_mcp.errors import Conflict, NotFound
    from eventer_mcp.services.users import rotate_token

    try:
        with session_scope(_engine()) as session:
            new = rotate_token(session, user_id)
            name, token = new.user.display_name, new.token
    except (NotFound, Conflict) as error:  # unknown, or forgotten
        print(f"Error: {error}", file=sys.stderr)
        return 1

    print(f"New token for {name} ({user_id}). The old token no longer works.")
    _print_token(token)
    return 0


def _create_user(name: str) -> int:
    """Create a user in the configured database and print the token ONCE.

    This is a normal terminal command, not the MCP server, so printing to stdout is fine.
    """
    from eventer_mcp.db import session_scope
    from eventer_mcp.errors import InvalidInput
    from eventer_mcp.services.users import create_user

    engine = _engine()
    try:
        with session_scope(engine) as session:
            new = create_user(session, name)
            user_id, display_name, token = new.user.id, new.user.display_name, new.token
    except InvalidInput as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1

    print(f"Created user {display_name} ({user_id}).")
    _print_token(token)
    return 0


if __name__ == "__main__":  # pragma: no cover
    # Allows `python -m eventer_mcp.cli` as well as the `eventer-mcp` command.
    raise SystemExit(main())

"""Settings read from environment variables.

Locally, Claude Desktop passes them via the "env" block of its config; when hosted,
the platform sets them. Empty values count as "not set" (so .env.example can list
every variable with nothing filled in).
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


def default_database_url() -> str:
    """SQLite file in the user's home: %USERPROFILE%\\.eventer-mcp\\eventer.db on Windows."""
    path = Path.home() / ".eventer-mcp" / "eventer.db"
    # SQLAlchemy URLs use forward slashes, also on Windows.
    return f"sqlite:///{path.as_posix()}"


LOCAL_HOST = "127.0.0.1"
DEFAULT_PORT = 8000


@dataclass(frozen=True)  # frozen = read-only after creation; settings never change at runtime
class Settings:
    database_url: str
    token: str | None  # stdio mode: act as the user who owns this token
    admin_key: str | None  # HTTP mode: protects the admin endpoint (POST /admin/users)
    # HTTP mode only. Defaults = local testing: only this computer can connect.
    host: str = LOCAL_HOST  # 0.0.0.0 when hosted (listen on every network interface)
    port: int = DEFAULT_PORT  # hosts like Render set PORT
    # The public host names clients use, e.g. ("eventer-mcp.onrender.com",). Required when
    # the server listens beyond this computer: requests naming any other Host are refused
    # (protection against DNS rebinding - see http_app.py).
    allowed_hosts: tuple[str, ...] = ()
    # True only when DATABASE_URL was set. False = database_url is the local SQLite file
    # in the home folder, which a public HTTP server refuses (http_app.check_settings):
    # inside a container that file is lost on every restart. Defaults to False on purpose
    # (fail closed): Settings built without saying so count as "no database chosen".
    database_url_given: bool = False


def _get(env: Mapping[str, str], name: str) -> str | None:
    value = env.get(name, "").strip()
    return value or None


def _port(env: Mapping[str, str], *, http: bool) -> int:
    raw = _get(env, "PORT")
    if raw is None:
        return DEFAULT_PORT
    if not raw.isdigit() or not 0 < int(raw) < 65536:
        if not http:  # stdio never listens on a port: a bad PORT is none of its business
            return DEFAULT_PORT
        raise ValueError(f"PORT must be a number from 1 to 65535, got {raw!r}.")
    return int(raw)


def _list(env: Mapping[str, str], name: str) -> tuple[str, ...]:
    """'a.com, b.com' -> ('a.com', 'b.com'); unset -> ()."""
    return tuple(part.strip() for part in (_get(env, name) or "").split(",") if part.strip())


def load_settings(env: Mapping[str, str] | None = None, *, http: bool = False) -> Settings:
    """Build Settings from `env` (tests pass a dict) or from the real environment.

    http=True: the HTTP server is starting, so a bad PORT is an error (ValueError).
    """
    env = os.environ if env is None else env
    database_url = _get(env, "DATABASE_URL")
    return Settings(
        database_url=database_url or default_database_url(),
        token=_get(env, "EVENTER_TOKEN"),
        admin_key=_get(env, "EVENTER_ADMIN_KEY"),
        host=_get(env, "HOST") or LOCAL_HOST,
        port=_port(env, http=http),
        allowed_hosts=_list(env, "EVENTER_ALLOWED_HOSTS"),
        database_url_given=database_url is not None,
    )

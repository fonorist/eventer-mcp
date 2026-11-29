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


@dataclass(frozen=True)  # frozen = read-only after creation; settings never change at runtime
class Settings:
    database_url: str
    token: str | None  # stdio mode: act as the user who owns this token
    admin_key: str | None  # HTTP mode (M6): protects the admin endpoint


def _get(env: Mapping[str, str], name: str) -> str | None:
    value = env.get(name, "").strip()
    return value or None


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Build Settings from `env` (tests pass a dict) or from the real environment."""
    env = os.environ if env is None else env
    return Settings(
        database_url=_get(env, "DATABASE_URL") or default_database_url(),
        token=_get(env, "EVENTER_TOKEN"),
        admin_key=_get(env, "EVENTER_ADMIN_KEY"),
    )

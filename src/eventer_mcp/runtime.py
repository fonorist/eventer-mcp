"""What a running server needs: settings, transport and the database engine.

Built lazily on the first tool call, so importing the server (tests, `--help`,
`mcp dev`) never touches the real database. Tests swap in their own Runtime with
`set_runtime(...)`, e.g. an in-memory database and a chosen user's token.
"""

from dataclasses import dataclass

from sqlalchemy import Engine

from eventer_mcp.config import Settings, load_settings
from eventer_mcp.db import init_db, make_engine
from eventer_mcp.identity import Transport


@dataclass(frozen=True)
class Runtime:
    settings: Settings
    transport: Transport
    engine: Engine


_runtime: Runtime | None = None


def build_runtime(transport: Transport = "stdio", settings: Settings | None = None) -> Runtime:
    """Read settings, connect to the database and create missing tables."""
    settings = settings or load_settings()
    engine = make_engine(settings.database_url)
    init_db(engine)
    return Runtime(settings=settings, transport=transport, engine=engine)


def set_runtime(runtime: Runtime | None) -> None:
    """Install the runtime (cli.py at startup; tests per test). None = reset."""
    global _runtime
    _runtime = runtime


def get_runtime() -> Runtime:
    """The current runtime; built from the environment on first use (stdio)."""
    global _runtime
    if _runtime is None:
        _runtime = build_runtime()
    return _runtime

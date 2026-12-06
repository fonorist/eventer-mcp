"""What a running server needs: settings, transport and the database engine.

cli.py builds it ONCE at startup, with the transport it's about to serve, before any
request arrives - so the identity rules always match the transport.
The only lazy path is `uv run mcp dev` (MCP Inspector), which imports app.py without
our CLI and always runs over stdio. Tests install their own with `set_runtime(...)`.
"""

import logging
import threading
from dataclasses import dataclass

from sqlalchemy import Engine, make_url

from eventer_mcp.config import Settings, load_settings
from eventer_mcp.db import init_db, make_engine
from eventer_mcp.identity import Transport

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Runtime:
    settings: Settings
    transport: Transport
    engine: Engine


_runtime: Runtime | None = None
# Tools run in worker threads; two first calls at once must not build two runtimes.
_lock = threading.Lock()


def build_runtime(transport: Transport, settings: Settings | None = None) -> Runtime:
    """Read settings, connect to the database and create missing tables.

    `transport` is required on purpose: it decides the identity rules.
    """
    settings = settings or load_settings()
    engine = make_engine(settings.database_url)
    init_db(engine)
    if transport == "stdio" and settings.token is None:
        # Say it out loud: a client that doesn't pass EVENTER_TOKEN on (e.g. the MCP
        # Inspector without it in its env settings) silently gets the local user "Me".
        # Logged to stderr - stdout belongs to the MCP protocol.
        logger.warning(
            "No EVENTER_TOKEN set: acting as the local user 'Me' (database: %s). "
            "To act as someone else, pass their token in the client's env settings.",
            safe_url(settings.database_url),
        )
    return Runtime(settings=settings, transport=transport, engine=engine)


def safe_url(database_url: str) -> str:
    """The database URL fit for a log: any password shown as ***.
    (A hosted Postgres URL carries one; logs end up in places like Claude Desktop's.)"""
    url = make_url(database_url)
    # Only re-render when there IS a password: rendering escapes Windows paths
    # (C: -> C%3A), which would make the usual SQLite path harder to read.
    return url.render_as_string(hide_password=True) if url.password else database_url


def set_runtime(runtime: Runtime | None) -> None:
    """Install the runtime (cli.py at startup; tests per test). None = reset."""
    global _runtime
    with _lock:
        _runtime = runtime


def installed_runtime() -> Runtime | None:
    """The runtime installed so far, without building one (for checks and tests)."""
    return _runtime


def get_runtime() -> Runtime:
    """The current runtime. If none was installed (only MCP Inspector, which imports
    app.py directly), build a stdio one - once, even with parallel first calls."""
    global _runtime
    with _lock:
        if _runtime is None:
            _runtime = build_runtime("stdio")
        return _runtime

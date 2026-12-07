"""End-to-end fixtures (helpers live in harness.py)."""

from collections.abc import AsyncIterator, Iterator

import httpx2
import pytest
from mcp import Client
from sqlalchemy import Engine
from starlette.applications import Starlette

from eventer_mcp import runtime
from eventer_mcp.app import mcp

from .harness import Harness
from .http_harness import Connect, build_app, client_for, mcp_client


@pytest.fixture(autouse=True)
def _reset_runtime() -> Iterator[None]:
    """Never let one test's runtime (or the real ~/.eventer-mcp DB) leak into another."""
    runtime.set_runtime(None)
    yield
    runtime.set_runtime(None)


@pytest.fixture
async def app(engine: Engine) -> AsyncIterator[Harness]:
    async with Client(mcp, raise_exceptions=True) as client:
        yield Harness(engine, client)


# --- HTTP mode (http_app.py): the real ASGI app, in-process ----------------------------


@pytest.fixture
async def http_app(engine: Engine) -> AsyncIterator[Starlette]:
    app = build_app(engine)
    async with app.router.lifespan_context(app):  # starts the MCP session manager
        yield app


@pytest.fixture
def http_raw(http_app: Starlette) -> httpx2.AsyncClient:
    """Plain HTTP requests (status codes, headers)."""
    return client_for(http_app)


@pytest.fixture
def http_connect(http_app: Starlette) -> Connect:
    """`async with http_connect(token) as client:` - an MCP client with that bearer token."""
    return lambda token: mcp_client(http_app, token)

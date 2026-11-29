"""End-to-end fixtures (helpers live in harness.py)."""

from collections.abc import AsyncIterator, Iterator

import pytest
from mcp import Client
from sqlalchemy import Engine

from eventer_mcp import runtime
from eventer_mcp.app import mcp

from .harness import Harness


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

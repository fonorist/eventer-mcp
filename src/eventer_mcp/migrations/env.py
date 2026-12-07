"""How Alembic runs our migrations (it executes this file for every command).

Two callers:
- db.init_db (server startup): passes its own connection, already inside a transaction
  and holding the migration lock - we just use it.
- the `alembic` CLI (developers, e.g. `alembic revision --autogenerate`): no connection
  is passed, so we connect to DATABASE_URL like the server would.
"""

from alembic import context
from sqlalchemy import Connection
from sqlmodel import SQLModel

import eventer_mcp.models  # noqa: F401 - registers every table on SQLModel.metadata

target_metadata = SQLModel.metadata


def _run(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        # SQLite can't ALTER most things in place: "batch" mode copies the table instead.
        render_as_batch=True,
        compare_server_default=True,  # autogenerate also notices changed defaults
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations() -> None:
    if context.is_offline_mode():
        raise SystemExit("Offline mode (writing SQL scripts) isn't used in this project.")
    connection = context.config.attributes.get("connection")
    if connection is not None:
        _run(connection)
        return
    from eventer_mcp.config import load_settings
    from eventer_mcp.db import make_engine

    with make_engine(load_settings().database_url).begin() as own_connection:
        _run(own_connection)


run_migrations()

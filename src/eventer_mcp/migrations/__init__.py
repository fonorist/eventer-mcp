"""Alembic migrations: every change to the tables, as numbered steps (versions/).

The server applies them itself at startup (db.init_db) - nobody runs a command on the
host. To add one after changing models.py:
    uv run alembic revision --autogenerate -m "what changed"
then READ the generated file (autogenerate misses some things, e.g. renames).
"""

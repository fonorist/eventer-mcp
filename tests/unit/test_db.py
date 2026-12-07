from pathlib import Path

import pytest
from sqlalchemy import text

from eventer_mcp.db import init_db, make_engine, session_scope


def test_sqlite_file_and_folder_are_created(tmp_path: Path) -> None:
    # Arrange
    db_file = tmp_path / "nested" / "eventer.db"
    engine = make_engine(f"sqlite:///{db_file.as_posix()}")

    # Act
    init_db(engine)
    with session_scope(engine) as session:
        session.connection().execute(text("SELECT 1"))

    # Assert
    assert db_file.exists()


def test_foreign_keys_are_enforced_in_sqlite() -> None:
    # Arrange
    engine = make_engine("sqlite://")

    # Act
    with engine.connect() as conn:
        enabled = conn.execute(text("PRAGMA foreign_keys")).scalar()

    # Assert
    assert enabled == 1


def test_in_memory_db_is_shared_between_sessions() -> None:
    # Arrange
    engine = make_engine("sqlite://")
    with session_scope(engine) as s:
        s.connection().execute(text("CREATE TABLE t (x INTEGER)"))

    # Act
    with session_scope(engine) as s:
        s.connection().execute(text("INSERT INTO t VALUES (1)"))

    # Assert
    with session_scope(engine) as s:
        assert s.connection().execute(text("SELECT count(*) FROM t")).scalar() == 1


def test_session_rolls_back_on_error() -> None:
    # Arrange
    engine = make_engine("sqlite://")
    with session_scope(engine) as s:
        s.connection().execute(text("CREATE TABLE t (x INTEGER)"))

    # Act
    with pytest.raises(RuntimeError), session_scope(engine) as s:
        s.connection().execute(text("INSERT INTO t VALUES (1)"))
        raise RuntimeError("boom")

    # Assert
    with session_scope(engine) as s:
        assert s.connection().execute(text("SELECT count(*) FROM t")).scalar() == 0


@pytest.mark.parametrize(
    ("given", "used"),
    [
        # Neon's URL as copied from its dashboard: no driver named
        ("postgresql://u:p@db.example.com/eventer?sslmode=require", "postgresql+psycopg"),
        ("postgres://u:p@db.example.com/eventer", "postgresql+psycopg"),  # older spelling
        ("postgresql+psycopg://u:p@db.example.com/eventer", "postgresql+psycopg"),
        ("sqlite://", "sqlite"),
    ],
    ids=["neon", "postgres_scheme", "driver_named", "sqlite"],
)
def test_postgres_urls_use_psycopg_3(given: str, used: str) -> None:
    """Pasting the host's URL as-is must work: without this, SQLAlchemy picks psycopg2,
    which isn't installed, and the server dies at startup. (No connection is made.)"""
    # Act
    engine = make_engine(given)

    # Assert
    assert engine.url.drivername == used

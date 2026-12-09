"""HTTP mode's startup checks: which Host names it accepts (transport_security) and
what it refuses to start without (check_settings)."""

import pytest
from mcp.server.transport_security import TransportSecuritySettings

from eventer_mcp.config import Settings
from eventer_mcp.http_app import check_settings, transport_security


def _settings(host: str, allowed: tuple[str, ...] = (), *, db_given: bool = True) -> Settings:
    return Settings(
        database_url="sqlite://",
        token=None,
        admin_key=None,
        host=host,
        allowed_hosts=allowed,
        database_url_given=db_given,
    )


def test_allowed_hosts_are_the_only_names_accepted() -> None:
    # Act
    security = transport_security(_settings("0.0.0.0", ("eventer.example.com",)))

    # Assert
    assert security == TransportSecuritySettings(
        allowed_hosts=["eventer.example.com"], allowed_origins=["https://eventer.example.com"]
    )


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
def test_local_only_server_uses_the_sdk_default(host: str) -> None:
    # Act
    security = transport_security(_settings(host))

    # Assert - None = the SDK accepts only localhost names
    assert security is None


def test_public_server_without_allowed_hosts_refuses_to_start() -> None:
    # Act + Assert - fail closed: never serve the world with no host check
    with pytest.raises(ValueError, match="set EVENTER_ALLOWED_HOSTS"):
        transport_security(_settings("0.0.0.0"))


def test_public_server_without_database_url_refuses_to_start() -> None:
    """Without DATABASE_URL it would use a SQLite file INSIDE the container: on Render
    every user and event would vanish at the next restart, with no warning."""
    # Arrange
    settings = _settings("0.0.0.0", ("eventer.example.com",), db_given=False)

    # Act + Assert
    with pytest.raises(ValueError, match="without DATABASE_URL"):
        check_settings(settings)


@pytest.mark.parametrize(
    ("host", "allowed", "db_given"),
    [
        ("0.0.0.0", ("eventer.example.com",), True),  # hosted: DATABASE_URL set
        ("127.0.0.1", (), False),  # local: the SQLite file in the home folder is fine
    ],
    ids=["hosted_with_database", "local_default_sqlite"],
)
def test_good_settings_pass(host: str, allowed: tuple[str, ...], db_given: bool) -> None:
    # Act + Assert - no error
    check_settings(_settings(host, allowed, db_given=db_given))


def test_settings_built_in_code_count_as_no_database_chosen() -> None:
    """Fail closed: Settings(...) that doesn't say a database was chosen is treated as
    "DATABASE_URL not set" - so a public server built that way is refused, not let through."""
    # Arrange
    settings = Settings(
        database_url="sqlite://",
        token=None,
        admin_key=None,
        host="0.0.0.0",
        allowed_hosts=("eventer.example.com",),
    )

    # Act + Assert
    with pytest.raises(ValueError, match="without DATABASE_URL"):
        check_settings(settings)

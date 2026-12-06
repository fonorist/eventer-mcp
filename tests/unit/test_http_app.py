"""Which Host names the HTTP server accepts (http_app.transport_security)."""

import pytest
from mcp.server.transport_security import TransportSecuritySettings

from eventer_mcp.config import Settings
from eventer_mcp.http_app import transport_security


def _settings(host: str, allowed: tuple[str, ...] = ()) -> Settings:
    return Settings(
        database_url="sqlite://", token=None, admin_key=None, host=host, allowed_hosts=allowed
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

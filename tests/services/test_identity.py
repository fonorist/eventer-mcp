import pytest
from mcp.server.auth.provider import AccessToken
from sqlmodel import Session, select

from eventer_mcp import identity
from eventer_mcp.config import load_settings
from eventer_mcp.errors import Unauthenticated
from eventer_mcp.models import User
from eventer_mcp.services.users import create_user, get_or_create_local_user


def test_token_in_settings_selects_its_user(session: Session) -> None:
    # Arrange
    dana = create_user(session, "Dana")
    create_user(session, "Alex")
    settings = load_settings({"EVENTER_TOKEN": dana.token})

    # Act
    user_id = identity.current_user_id(session, settings, transport="stdio")

    # Assert
    assert user_id == dana.user.id


def test_unknown_token_is_rejected_with_a_fix(session: Session) -> None:
    # Arrange
    settings = load_settings({"EVENTER_TOKEN": "etk_wrong"})

    # Act + Assert - never fall back to the local user when a token was given
    with pytest.raises(Unauthenticated, match="user create"):
        identity.current_user_id(session, settings, transport="stdio")


def test_no_token_means_the_local_user(session: Session) -> None:
    # Arrange
    settings = load_settings({})

    # Act
    first = identity.current_user_id(session, settings, transport="stdio")
    second = identity.current_user_id(session, settings, transport="stdio")

    # Assert
    assert first == second == get_or_create_local_user(session).id


def test_override_wins_and_is_undone_afterwards(session: Session) -> None:
    # Arrange
    dana = create_user(session, "Dana")
    settings = load_settings({"EVENTER_TOKEN": dana.token})

    # Act
    with identity.override("usr_forced"):
        inside = identity.current_user_id(session, settings, transport="stdio")
    after = identity.current_user_id(session, settings, transport="stdio")

    # Assert
    assert (inside, after) == ("usr_forced", dana.user.id)


def test_override_is_undone_even_after_an_error(session: Session) -> None:
    # Arrange
    dana = create_user(session, "Dana")
    settings = load_settings({"EVENTER_TOKEN": dana.token})

    # Act
    with pytest.raises(RuntimeError), identity.override("usr_forced"):
        raise RuntimeError("boom")

    # Assert
    assert identity.current_user_id(session, settings, transport="stdio") == dana.user.id


def test_http_without_a_token_is_refused_never_the_local_user(session: Session) -> None:
    # Arrange - no bearer token on this request
    settings = load_settings({})

    # Act + Assert - fail closed: no silent fallback to "Me"
    with pytest.raises(Unauthenticated, match="bearer token"):
        identity.current_user_id(session, settings, transport="http")
    assert session.exec(select(User)).all() == []  # no local user was created


def test_http_uses_the_verified_token_user(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange - pretend the SDK's TokenVerifier accepted Dana's token (wired in M6)
    dana = create_user(session, "Dana").user.id
    verified = AccessToken(token="etk_x", client_id=dana, scopes=[])
    monkeypatch.setattr(identity, "get_access_token", lambda: verified)

    # Act
    user_id = identity.current_user_id(session, load_settings({}), transport="http")

    # Assert
    assert user_id == dana


def test_test_override_is_ignored_over_http(session: Session) -> None:
    # Arrange - even if something set the override, HTTP needs a real verified token
    settings = load_settings({})

    # Act + Assert
    with identity.override("usr_forced"), pytest.raises(Unauthenticated):
        identity.current_user_id(session, settings, transport="http")

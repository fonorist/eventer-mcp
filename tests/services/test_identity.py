import pytest
from sqlmodel import Session

from eventer_mcp import identity
from eventer_mcp.config import load_settings
from eventer_mcp.errors import Unauthenticated
from eventer_mcp.services.users import create_user, get_or_create_local_user


def test_token_in_settings_selects_its_user(session: Session) -> None:
    # Arrange
    dana = create_user(session, "Dana")
    create_user(session, "Alex")
    settings = load_settings({"EVENTER_TOKEN": dana.token})

    # Act
    user_id = identity.current_user_id(session, settings)

    # Assert
    assert user_id == dana.user.id


def test_unknown_token_is_rejected_with_a_fix(session: Session) -> None:
    # Arrange
    settings = load_settings({"EVENTER_TOKEN": "etk_wrong"})

    # Act + Assert - never fall back to the local user when a token was given
    with pytest.raises(Unauthenticated, match="user create"):
        identity.current_user_id(session, settings)


def test_no_token_means_the_local_user(session: Session) -> None:
    # Arrange
    settings = load_settings({})

    # Act
    first = identity.current_user_id(session, settings)
    second = identity.current_user_id(session, settings)

    # Assert
    assert first == second == get_or_create_local_user(session).id


def test_override_wins_and_is_undone_afterwards(session: Session) -> None:
    # Arrange
    dana = create_user(session, "Dana")
    settings = load_settings({"EVENTER_TOKEN": dana.token})

    # Act
    with identity.override("usr_forced"):
        inside = identity.current_user_id(session, settings)
    after = identity.current_user_id(session, settings)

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
    assert identity.current_user_id(session, settings) == dana.user.id

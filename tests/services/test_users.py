import pytest
from sqlmodel import Session, select

from eventer_mcp.errors import InvalidInput
from eventer_mcp.models import User
from eventer_mcp.services.users import (
    LOCAL_USER_NAME,
    create_user,
    find_user_by_token,
    get_or_create_local_user,
)
from eventer_mcp.tokens import hash_token


def test_create_user_stores_only_the_token_hash(session: Session) -> None:
    # Act
    new = create_user(session, "Dana")

    # Assert
    stored = session.exec(select(User)).one()
    assert stored.token_hash == hash_token(new.token)
    assert new.token not in stored.model_dump_json()  # the plain token is nowhere in the row


def test_create_user_cleans_the_name(session: Session) -> None:
    # Act
    new = create_user(session, "  Dana   Cohen ")

    # Assert
    assert new.user.display_name == "Dana Cohen"


@pytest.mark.parametrize(
    ("name", "message"),
    [("", "can't be empty"), ("   ", "can't be empty"), ("x" * 61, "too long")],
)
def test_create_user_rejects_bad_names(session: Session, name: str, message: str) -> None:
    # Act + Assert
    with pytest.raises(InvalidInput, match=message):
        create_user(session, name)


def test_find_user_by_token(session: Session) -> None:
    # Arrange
    dana = create_user(session, "Dana")
    create_user(session, "Alex")

    # Act
    found = find_user_by_token(session, dana.token)

    # Assert
    assert found is not None and found.id == dana.user.id


def test_unknown_token_finds_nobody(session: Session) -> None:
    # Arrange
    create_user(session, "Dana")

    # Act
    found = find_user_by_token(session, "etk_not-a-real-token")

    # Assert
    assert found is None


def test_local_user_is_created_once(session: Session) -> None:
    # Act
    first = get_or_create_local_user(session)
    second = get_or_create_local_user(session)

    # Assert
    assert first.id == second.id
    assert (first.display_name, first.is_local) == (LOCAL_USER_NAME, True)
    assert len(session.exec(select(User)).all()) == 1


def test_local_user_is_separate_from_normal_users(session: Session) -> None:
    # Arrange
    dana = create_user(session, "Dana")

    # Act
    local = get_or_create_local_user(session)

    # Assert
    assert local.id != dana.user.id
    assert dana.user.is_local is False

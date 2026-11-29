import re

from eventer_mcp.tokens import TOKEN_PREFIX, hash_token, new_token


def test_new_token_is_prefixed_and_long_enough() -> None:
    # Act
    token = new_token()

    # Assert - 32 random bytes = 43 URL-safe characters
    assert token.startswith(TOKEN_PREFIX)
    assert len(token) == len(TOKEN_PREFIX) + 43


def test_tokens_are_unique() -> None:
    # Act
    tokens = {new_token() for _ in range(1000)}

    # Assert
    assert len(tokens) == 1000


def test_hash_is_deterministic_hex_and_hides_the_token() -> None:
    # Arrange
    token = new_token()

    # Act
    first, second = hash_token(token), hash_token(token)

    # Assert
    assert first == second  # same token -> same hash, so lookups work
    assert re.fullmatch(r"[0-9a-f]{64}", first)
    assert token not in first


def test_different_tokens_have_different_hashes() -> None:
    # Act
    hashes = {hash_token(new_token()) for _ in range(100)}

    # Assert
    assert len(hashes) == 100

import re

from pytest_check import check

from eventer_mcp import ids


def test_new_id_has_prefix_and_safe_characters() -> None:
    # Arrange
    prefix = ids.EVENT

    # Act
    value = ids.new_id(prefix)

    # Assert - `with check:` = soft assert: all of them run, all failures are reported
    with check:
        assert re.fullmatch(r"evt_[a-z2-9]{6}", value)
    with check:
        assert not set(value[4:]) & set("lo01"), "contains look-alike characters"


def test_ids_are_random() -> None:
    # Arrange
    count = 1000

    # Act
    values = {ids.new_id(ids.USER) for _ in range(count)}

    # Assert
    assert len(values) == count


def test_invite_code_format() -> None:
    # Act
    code = ids.new_invite_code()

    # Assert
    with check:
        assert re.fullmatch(r"[A-Z2-9]{8}", code)
    with check:
        assert not set(code) & set("OI01"), "contains look-alike characters"


def test_invite_code_normalization() -> None:
    # Arrange
    typed = [" x7k-2p9 ", "x7k 2p9", "X7K2P9"]

    # Act
    results = [ids.normalize_invite_code(code) for code in typed]

    # Assert
    assert results == ["X7K2P9", "X7K2P9", "X7K2P9"]

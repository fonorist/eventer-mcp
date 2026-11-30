import pytest

from eventer_mcp import labels
from eventer_mcp.errors import InvalidInput
from eventer_mcp.labels import Label


def test_parse_is_forgiving_about_case_and_spaces() -> None:
    # Act
    parsed = labels.parse_labels(["Alcohol", " meat ", "", "MEAT"])

    # Assert
    assert parsed == {Label.ALCOHOL, Label.MEAT}


def test_unknown_label_lists_the_valid_ones() -> None:
    # Act + Assert
    with pytest.raises(InvalidInput, match="Use any of: meat, fish, pork, alcohol, dairy"):
        labels.parse_labels(["gluten"])


def test_stored_form_round_trips_sorted() -> None:
    # Arrange
    original = frozenset({Label.MEAT, Label.ALCOHOL})

    # Act
    stored = labels.to_db(original)

    # Assert
    assert (stored, labels.from_db(stored)) == ("alcohol,meat", original)


@pytest.mark.parametrize("stored", [None, ""])
def test_empty_stored_value_means_no_labels(stored: str | None) -> None:
    # Act
    result = labels.from_db(stored)

    # Assert
    assert result == labels.NO_LABELS


def test_removed_labels_in_old_rows_are_ignored() -> None:
    # Act - "gluten" isn't a label (any more); the row must still load
    result = labels.from_db("gluten,meat")

    # Assert
    assert result == {Label.MEAT}


def test_none_means_no_labels_and_output_is_sorted_text() -> None:
    # Act
    parsed = labels.parse_labels(None)

    # Assert
    assert (parsed, labels.as_list(frozenset({Label.PORK, Label.FISH}))) == (
        labels.NO_LABELS,
        ["fish", "pork"],
    )

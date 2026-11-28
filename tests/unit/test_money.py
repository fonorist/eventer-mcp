from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from eventer_mcp.errors import InvalidInput
from eventer_mcp.money import (
    MAX_AMOUNT_MINOR,
    AmountInput,
    format_amount,
    normalize_currency,
    parse_amount,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("340", 34000),
        (340, 34000),
        ("12.5", 1250),
        ("12.50", 1250),
        (12.1, 1210),  # float that is NOT exact in binary - must still give 1210
        (Decimal("0.01"), 1),
        ("₪1,500.00", 150000),
        ("  99.9 ", 9990),
    ],
)
def test_parse_amount_accepts_common_inputs(value: AmountInput, expected: int) -> None:
    # Act
    result = parse_amount(value)

    # Assert
    assert result == expected


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("-5", "negative"),
        ("0", "more than 0"),
        ("1.234", "2 decimal"),
        ("abc", "not a valid amount"),
        ("", "not a valid amount"),
        ("NaN", "finite"),
        ("Infinity", "finite"),
        (True, "not true/false"),
    ],
)
def test_parse_amount_rejects_bad_inputs(value: object, message: str) -> None:
    # Act + Assert
    with pytest.raises(InvalidInput, match=message):
        parse_amount(value)  # type: ignore[arg-type]  # wrong types on purpose


def test_zero_allowed_when_asked() -> None:
    # Arrange: e.g. an event budget of 0 = "no budget"
    value = "0"

    # Act
    result = parse_amount(value, allow_zero=True)

    # Assert
    assert result == 0


@pytest.mark.parametrize(
    ("minor", "currency", "expected"),
    [
        (1500, "ILS", "₪15.00"),
        (150000, "ILS", "₪1,500.00"),
        (5, "USD", "$0.05"),
        (-250, "EUR", "-€2.50"),
        (0, "ILS", "₪0.00"),
    ],
)
def test_format_amount(minor: int, currency: str, expected: str) -> None:
    # Act
    result = format_amount(minor, currency)

    # Assert
    assert result == expected


@pytest.mark.parametrize(
    ("code", "expected"),
    [(None, "ILS"), (" usd ", "USD"), ("eur", "EUR")],
)
def test_currency_is_normalized(code: str | None, expected: str) -> None:
    # Act
    result = normalize_currency(code)

    # Assert
    assert result == expected


def test_unknown_currency_is_rejected_with_options() -> None:
    # Arrange
    code = "BTC"

    # Act + Assert
    with pytest.raises(InvalidInput, match="Use one of"):
        normalize_currency(code)


# Property tests: hypothesis generates hundreds of random inputs and looks for a
# counter-example. If it finds one, it shrinks it to the simplest failing case.


@given(st.integers(min_value=1, max_value=MAX_AMOUNT_MINOR))
def test_format_then_parse_round_trips(minor: int) -> None:
    # Arrange
    text = format_amount(minor)

    # Act
    result = parse_amount(text)

    # Assert
    assert result == minor


@given(st.decimals(min_value=Decimal("0.01"), max_value=Decimal("10000000"), places=2))
def test_any_two_decimal_amount_parses_exactly(amount: Decimal) -> None:
    # Arrange
    text = str(amount)

    # Act
    result = parse_amount(text)

    # Assert
    assert result == int(amount * 100)


# --- review fixes: decimal commas and maximum amount ------------------------------


@pytest.mark.parametrize("value", ["12,50", "1,5", "1,50.00", "1,2345", ",500", "1,,000"])
def test_comma_not_in_thousands_position_is_rejected(value: str) -> None:
    # Act + Assert - "12,50" must never silently become ₪1,250.00
    with pytest.raises(InvalidInput, match="dot for decimals"):
        parse_amount(value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [("1,500", 150000), ("12,345.67", 1234567), ("1,000,000", 100000000)],
)
def test_valid_thousands_commas_are_accepted(value: str, expected: int) -> None:
    # Act
    result = parse_amount(value)

    # Assert
    assert result == expected


@pytest.mark.parametrize("value", ["1e12", "10000000.01", 10**9])
def test_amounts_over_the_maximum_are_rejected(value: AmountInput) -> None:
    # Act + Assert - a clear error instead of a raw database overflow
    with pytest.raises(InvalidInput, match="too large"):
        parse_amount(value)


def test_the_maximum_itself_is_allowed() -> None:
    # Act
    result = parse_amount("10,000,000")

    # Assert
    assert result == MAX_AMOUNT_MINOR

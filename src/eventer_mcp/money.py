"""Money: always integer minor units (agorot / cents), never floats.

Why: floats can't represent most decimals exactly (0.1 + 0.2 != 0.3), so sums drift
and splits stop adding up. Integers in the smallest unit are exact. We only convert
at the edges: parse what the model sends in, format what we send back.
"""

import re
from decimal import Decimal, InvalidOperation

from eventer_mcp.errors import InvalidInput

# Supported currencies -> symbol. All of them have 2 decimal places (100 minor units).
CURRENCY_SYMBOLS = {"ILS": "₪", "USD": "$", "EUR": "€", "GBP": "£"}
DEFAULT_CURRENCY = "ILS"
MINOR_PER_MAJOR = 100
# Upper limit: 10 million (in any currency) - far above any party, and a clear error
# instead of a database overflow if the model sends nonsense like "1e12".
MAX_AMOUNT_MINOR = 10_000_000 * MINOR_PER_MAJOR

# Commas are only allowed as thousands separators: "1,500" or "12,345.67".
# Anything else ("12,50" in European style) is refused, never guessed: reading it as
# 1250 would be a silent 100x error.
_THOUSANDS = re.compile(r"\d{1,3}(,\d{3})+(\.\d+)?")

AmountInput = str | int | float | Decimal


def normalize_currency(code: str | None) -> str:
    """'ils ' -> 'ILS'. None -> default. Unknown codes are rejected with the options."""
    if code is None:
        return DEFAULT_CURRENCY
    normalized = code.strip().upper()
    if normalized not in CURRENCY_SYMBOLS:
        options = ", ".join(CURRENCY_SYMBOLS)
        raise InvalidInput(f"Unsupported currency '{code}'. Use one of: {options}.")
    return normalized


def parse_amount(value: AmountInput, *, allow_zero: bool = False) -> int:
    """Turn what the model sends ("340", 12.5, "₪1,500.00") into minor units (int).

    Rejects negatives, more than 2 decimals, and non-numbers - with a message the
    model can act on.
    """
    if isinstance(value, bool):  # bool is a subclass of int in Python: True == 1
        raise InvalidInput("Amount must be a number, not true/false.")

    if isinstance(value, float):
        # str() first: Decimal(12.1) would keep the float's binary error
        # (12.0999999...), Decimal("12.1") is exact.
        text = str(value)
    elif isinstance(value, str):
        text = value.strip()
        for symbol in CURRENCY_SYMBOLS.values():
            text = text.replace(symbol, "")
        text = text.strip()
        if "," in text:
            if not _THOUSANDS.fullmatch(text):
                raise InvalidInput(
                    f"'{value}' is ambiguous: use a dot for decimals (12.50) "
                    "and commas only for thousands (1,500)."
                )
            text = text.replace(",", "")
    else:
        text = str(value)

    try:
        amount = Decimal(text)
    except InvalidOperation:
        raise InvalidInput(f"'{value}' is not a valid amount. Example: 340 or 12.50.") from None

    if not amount.is_finite():
        raise InvalidInput("Amount must be a finite number.")
    if amount < 0:
        raise InvalidInput("Amount can't be negative.")
    if amount == 0 and not allow_zero:
        raise InvalidInput("Amount must be more than 0.")

    minor = amount * MINOR_PER_MAJOR
    if minor != minor.to_integral_value():
        raise InvalidInput(f"'{value}' has more than 2 decimal places.")
    if minor > MAX_AMOUNT_MINOR:
        raise InvalidInput(f"'{value}' is too large (max {format_amount(MAX_AMOUNT_MINOR)}).")
    return int(minor)


def format_amount(minor: int, currency: str = DEFAULT_CURRENCY) -> str:
    """1500 agorot -> '₪15.00'; 150000 -> '₪1,500.00'; -250 -> '-₪2.50'."""
    symbol = CURRENCY_SYMBOLS[normalize_currency(currency)]
    sign = "-" if minor < 0 else ""
    major, cents = divmod(abs(minor), MINOR_PER_MAJOR)
    return f"{sign}{symbol}{major:,}.{cents:02d}"

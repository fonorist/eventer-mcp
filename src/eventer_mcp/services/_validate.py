"""Input cleaning shared by all services. Every error says how to fix the input,
because the model reads it and retries."""

from datetime import date

from eventer_mcp.errors import InvalidInput


def clean_text(value: str, field: str, max_length: int) -> str:
    """Required text: trim, collapse inner spaces, 1..max_length characters."""
    cleaned = " ".join(value.split())
    if not cleaned:
        raise InvalidInput(f"{field} can't be empty.")
    if len(cleaned) > max_length:
        raise InvalidInput(f"{field} is too long (max {max_length} characters).")
    return cleaned


def clean_optional_text(value: str | None, field: str, max_length: int) -> str | None:
    """Optional text: None or blank -> None (= not set); otherwise like clean_text."""
    if value is None or not value.strip():
        return None
    return clean_text(value, field, max_length)


def parse_date(value: date | str, field: str = "Date") -> date:
    """Accept a date or an ISO string '2026-12-31'."""
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise InvalidInput(
            f"{field} '{value}' isn't valid. Use YYYY-MM-DD, e.g. 2026-12-31."
        ) from None

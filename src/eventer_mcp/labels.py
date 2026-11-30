"""Consumption labels: what an item contains / what a person doesn't consume.

Used for FAIR SPLITTING: by default a cost is shared only by members who consume it
(wine without non-drinkers, meat without vegetarians).

To add a label later (e.g. GLUTEN, NUTS): add one line to the enum below. That's all -
labels are stored as plain text ("alcohol,meat"), so the database needs no change.
"""

from collections.abc import Iterable
from enum import StrEnum

from eventer_mcp.errors import InvalidInput


class Label(StrEnum):
    MEAT = "meat"
    FISH = "fish"
    PORK = "pork"
    ALCOHOL = "alcohol"
    DAIRY = "dairy"


Labels = frozenset[Label]
NO_LABELS: Labels = frozenset()
ALL_LABELS = ", ".join(label.value for label in Label)


def parse_labels(values: Iterable[str] | None) -> Labels:
    """['Alcohol', ' meat '] -> {ALCOHOL, MEAT}. None or [] -> none. Unknown -> InvalidInput."""
    if values is None:
        return NO_LABELS
    parsed: set[Label] = set()
    for raw in values:
        value = raw.strip().lower()
        if not value:
            continue
        try:
            parsed.add(Label(value))
        except ValueError:
            raise InvalidInput(f"Unknown label '{raw}'. Use any of: {ALL_LABELS}.") from None
    return frozenset(parsed)


def to_db(labels: Labels) -> str:
    """Stored form: sorted, comma-separated - "alcohol,meat". Empty set -> ""."""
    return ",".join(sorted(label.value for label in labels))


def from_db(stored: str | None) -> Labels:
    """Inverse of to_db. Ignores labels that no longer exist (if one is ever removed)."""
    if not stored:
        return NO_LABELS
    return frozenset(Label(v) for v in stored.split(",") if v in Label._value2member_map_)


def as_list(labels: Labels) -> list[str]:
    """For output: sorted plain strings."""
    return sorted(label.value for label in labels)

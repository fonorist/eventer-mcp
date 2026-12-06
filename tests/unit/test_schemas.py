"""Output schemas stay in step with the services they show."""

from eventer_mcp.schemas import ItemStatsOut, status_counts
from eventer_mcp.services.items import ITEM_STATUSES


def test_item_stats_has_one_field_per_item_status() -> None:
    """A new status in items.ItemStatus must show up in get_event too."""
    # Act
    status_fields = [f for f in ItemStatsOut.model_fields if f in ITEM_STATUSES]

    # Assert - every status, in the same order
    assert status_fields == list(ITEM_STATUSES)


def test_status_counts_reads_in_list_order() -> None:
    # Act
    text = status_counts({"done": 4, "claimed": 3, "partly_claimed": 2, "open": 1})

    # Assert
    assert text == "1 open, 2 partly claimed, 3 claimed, 4 done"

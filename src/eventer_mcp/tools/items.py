"""Item and shopping-list tools: who brings what.

Thin, like tools/events.py: one service call inside run_tool(), then a schema.
Docstrings are written for the MODEL - including when to set consumption labels.
"""

from typing import Annotated, Literal

from mcp.server import MCPServer
from pydantic import Field
from sqlmodel import Session

from eventer_mcp import labels, schemas
from eventer_mcp.services import items, shopping
from eventer_mcp.tools._hints import (
    ADDITIVE,
    IDEMPOTENT_ADD,
    OVERWRITES,
    READ_ONLY,
    REMOVES,
    UNDOES_MINE,
)
from eventer_mcp.tools._run import run_tool

EventId = Annotated[str, Field(description="Event id, e.g. 'evt_k3x9pa' (from list_my_events).")]
ItemId = Annotated[str, Field(description="Item id, e.g. 'itm_4f9k2a' (from shopping_list).")]
Amount = Annotated[
    str | float | None,
    Field(description="Estimated cost for the WHOLE quantity, e.g. '120' (dot for decimals)."),
]
Contains = Annotated[
    list[str] | None,
    Field(
        description=f"What the item contains. {labels.HELP} e.g. wine/beer: ['alcohol'], "
        "steak: ['meat'], bacon: ['pork'] (counts as meat too), salmon: ['fish'], "
        "cheese: ['dairy']. Omit if none apply."
    ),
]


def _units(quantity: int, unit: str | None) -> str:
    return f"{quantity} {unit}" if unit else str(quantity)


def register(mcp: MCPServer) -> None:
    """Add all item tools to the server."""

    @mcp.tool(title="Add item", annotations=ADDITIVE)
    def add_item(
        event_id: EventId,
        name: Annotated[str, Field(description="e.g. 'Red wine'")],
        quantity: Annotated[int, Field(description="How many, 1-1000")] = 1,
        unit: Annotated[str | None, Field(description="e.g. 'bottles', 'kg'")] = None,
        category: Annotated[str | None, Field(description="e.g. 'drinks', 'food'")] = None,
        est_cost: Amount = None,
        contains: Contains = None,
    ) -> schemas.AddItemResult:
        """Add something the event needs to its list (any member).

        Set `contains` when it applies (alcohol, meat, ...): people who don't consume it
        won't share its cost. Check the shopping list first to avoid duplicates.
        """

        def action(session: Session, actor_id: str) -> schemas.AddItemResult:
            added = items.add_item(
                session,
                actor_id,
                event_id,
                name=name,
                quantity=quantity,
                unit=unit,
                category=category,
                est_cost=est_cost,
                contains=contains,
            )
            out = schemas.item_out(added.view)
            summary = f"Added '{out.name}' x{_units(out.quantity, out.unit)} ({out.id})."
            if added.same_name:
                ids = ", ".join(i.id for i in added.same_name)
                summary += f" Note: an item with the same name was already on the list ({ids})."
            return schemas.AddItemResult(
                summary=summary, item=out, same_name_item_ids=[i.id for i in added.same_name]
            )

        return run_tool(action)

    @mcp.tool(title="Update item", annotations=OVERWRITES)
    def update_item(
        item_id: ItemId,
        name: str | None = None,
        quantity: Annotated[int | None, Field(description="Can't go below what's claimed")] = None,
        unit: Annotated[str | None, Field(description="'' clears it")] = None,
        category: Annotated[str | None, Field(description="'' clears it")] = None,
        est_cost: Amount = None,
        contains: Annotated[
            list[str] | None, Field(description=f"{labels.HELP} [] clears all labels.")
        ] = None,
    ) -> schemas.ItemResult:
        """Change an item (whoever added it, or the host). Pass only what changes."""

        def action(session: Session, actor_id: str) -> schemas.ItemResult:
            view = items.update_item(
                session,
                actor_id,
                item_id,
                name=name,
                quantity=quantity,
                unit=unit,
                category=category,
                est_cost=est_cost,
                contains=contains,
            )
            return schemas.ItemResult(
                summary=f"Updated '{view.item.name}'.", item=schemas.item_out(view)
            )

        return run_tool(action)

    @mcp.tool(title="Claim item", annotations=IDEMPOTENT_ADD)
    def claim_item(
        item_id: ItemId,
        quantity: Annotated[
            int | None,
            Field(
                description="How many you'll bring IN TOTAL (sets your claim; 0 = none). "
                "Omit to take everything still unclaimed."
            ),
        ] = None,
    ) -> schemas.ItemResult:
        """Reserve all or part of an item ("I'll bring it"). No price needed now.

        Sets your total for this item: claiming 2 again changes nothing, claiming 1
        reduces it. Safe to retry.
        """

        def action(session: Session, actor_id: str) -> schemas.ItemResult:
            outcome = items.claim_item(session, actor_id, item_id, quantity)
            view = outcome.view
            left = (
                f"{view.remaining} still unclaimed."
                if view.remaining
                else "It's fully covered now."
            )
            mine = (
                f"You're bringing {_units(outcome.my_quantity, view.item.unit)} of "
                f"'{view.item.name}'."
                if outcome.my_quantity
                else f"You're no longer bringing '{view.item.name}'."
            )
            return schemas.ItemResult(
                summary=f"{mine} {left}",
                item=schemas.item_out(view),
            )

        return run_tool(action)

    @mcp.tool(title="Unclaim item", annotations=UNDOES_MINE)
    def unclaim_item(item_id: ItemId) -> schemas.ItemResult:
        """Drop your whole claim on an item (it goes back to the list)."""

        def action(session: Session, actor_id: str) -> schemas.ItemResult:
            view = items.unclaim_item(session, actor_id, item_id)
            return schemas.ItemResult(
                summary=f"You're no longer bringing '{view.item.name}'.",
                item=schemas.item_out(view),
            )

        return run_tool(action)

    @mcp.tool(title="Mark item done", annotations=IDEMPOTENT_ADD)
    def mark_item_done(item_id: ItemId) -> schemas.ItemResult:
        """Mark an item as bought/brought.

        Someone bringing it can do this once it's fully claimed. The host can close it
        anyway: unclaimed units are dropped ("we needed less"), and if nobody claimed it,
        the host is recorded as bringing it. If fewer were needed, lower the quantity
        with update_item first.
        """

        def action(session: Session, actor_id: str) -> schemas.ItemResult:
            view = items.mark_item_done(session, actor_id, item_id)
            return schemas.ItemResult(
                summary=f"'{view.item.name}' is marked done.", item=schemas.item_out(view)
            )

        return run_tool(action)

    @mcp.tool(title="Reopen item", annotations=IDEMPOTENT_ADD)
    def reopen_item(item_id: ItemId) -> schemas.ItemResult:
        """Undo "done" on an item (host only), e.g. if it was marked done by mistake."""

        def action(session: Session, actor_id: str) -> schemas.ItemResult:
            view = items.reopen_item(session, actor_id, item_id)
            return schemas.ItemResult(
                summary=f"'{view.item.name}' is open again.", item=schemas.item_out(view)
            )

        return run_tool(action)

    @mcp.tool(title="Delete item", annotations=REMOVES)
    def delete_item(item_id: ItemId) -> schemas.DoneResult:
        """Delete an item and its claims (whoever added it, or the host).

        Confirm with the user first: people who claimed it lose their claim.
        """

        def action(session: Session, actor_id: str) -> schemas.DoneResult:
            name = items.delete_item(session, actor_id, item_id)
            return schemas.DoneResult(summary=f"Deleted '{name}' from the list.")

        return run_tool(action)

    @mcp.tool(title="Shopping list", annotations=READ_ONLY)
    def shopping_list(
        event_id: EventId,
        group_by: Annotated[
            Literal["assignee", "category"],
            Field(description="'assignee' = by who brings it (default), 'category' = by type"),
        ] = "assignee",
        only_open: Annotated[
            bool, Field(description="True = only what still needs someone")
        ] = False,
    ) -> schemas.ShoppingListResult:
        """The event's list with estimated costs: who brings what, and what's missing.

        Use this for "what's still missing?" (only_open=True) or "who's bringing what?".
        """

        def action(session: Session, actor_id: str) -> schemas.ShoppingListResult:
            result = shopping.shopping_list(
                session, actor_id, event_id, group_by=group_by, only_open=only_open
            )
            return schemas.shopping_list_result(result)

        return run_tool(action)

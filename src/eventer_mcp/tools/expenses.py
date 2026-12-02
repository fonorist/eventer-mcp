"""Expense, payment and settle-up tools. Thin: one service call inside run_tool(), then
a schema (summaries are built in schemas.py). Docstrings are written for the MODEL.
"""

from typing import Annotated

from mcp.server import MCPServer
from pydantic import Field
from sqlmodel import Session

from eventer_mcp import labels, schemas
from eventer_mcp.services import balances, expenses
from eventer_mcp.tools._hints import ADDITIVE, OVERWRITES, READ_ONLY, REMOVES
from eventer_mcp.tools._run import run_tool

EventId = Annotated[str, Field(description="Event id, e.g. 'evt_k3x9pa' (from list_my_events).")]
ExpenseId = Annotated[str, Field(description="Expense id, e.g. 'exp_4f9k2a' (from list_expenses).")]
Amount = Annotated[
    str | float, Field(description="Amount like '340' or '12.50' (dot for decimals).")
]
UserIds = Annotated[
    list[str] | None,
    Field(
        description="User ids (from list_guests), e.g. ['usr_a1b2c3']. For split_among, include "
        "the caller's own id if they share it ('me and Dana'). [] clears the list."
    ),
]
Contains = Annotated[
    list[str] | None,
    Field(
        description=f"What it contains. {labels.HELP} e.g. wine: ['alcohol'], steak: ['meat']. "
        "People who don't consume it won't share its cost."
    ),
]


def register(mcp: MCPServer) -> None:
    """Add all expense tools to the server."""

    @mcp.tool(title="Add expense", annotations=ADDITIVE)
    def add_expense(
        event_id: EventId,
        amount: Amount,
        description: Annotated[str | None, Field(description="e.g. 'Meat for the BBQ'")] = None,
        contains: Contains = None,
        split_among: UserIds = None,
        exclude: UserIds = None,
        item_id: Annotated[
            str | None,
            Field(
                description="Item this paid for (from shopping_list): name + labels come from it."
            ),
        ] = None,
    ) -> schemas.ExpenseResult:
        """Record money YOU paid for the group ("I paid ₪340 for meat").

        Who shares it, by default: everyone in the event who consumes it - set `contains`
        (alcohol, meat, ...) so e.g. non-drinkers don't share the wine. Use `split_among`
        for "only these people" or `exclude` for "everyone except" (not both). Shares are
        fixed now, among the current members (people joining later don't share it).
        For your part of a shopping-list item, pass item_id.
        """

        def action(session: Session, actor_id: str) -> schemas.ExpenseResult:
            view = expenses.add_expense(
                session,
                actor_id,
                event_id,
                amount=amount,
                description=description,
                contains=contains,
                split_among=split_among,
                exclude=exclude,
                item_id=item_id,
            )
            return schemas.ExpenseResult(
                summary=f"Recorded: {schemas.expense_summary(view)}",
                expense=schemas.expense_out(view),
            )

        return run_tool(action)

    @mcp.tool(title="Update expense", annotations=OVERWRITES)
    def update_expense(
        expense_id: ExpenseId,
        amount: Annotated[str | float | None, Field(description="New amount, e.g. '340'")] = None,
        description: Annotated[str | None, Field(description="New text, e.g. 'Meat'")] = None,
        contains: Contains = None,
        split_among: UserIds = None,
        exclude: UserIds = None,
        item_id: Annotated[
            str | None,
            Field(
                description="Link to an item (from shopping_list); '' unlinks. Doesn't change "
                "the labels - pass contains for that."
            ),
        ] = None,
    ) -> schemas.ExpenseResult:
        """Fix an expense (whoever paid it, or the host). Pass only what changes.

        Changing only the amount keeps the same people sharing it. Changing contains,
        split_among or exclude decides again among the current members (e.g. to include
        someone who joined later). split_among=[] / exclude=[] = 'everyone who consumes it'.
        """

        def action(session: Session, actor_id: str) -> schemas.ExpenseResult:
            view = expenses.update_expense(
                session,
                actor_id,
                expense_id,
                amount=amount,
                description=description,
                contains=contains,
                split_among=split_among,
                exclude=exclude,
                item_id=item_id,
            )
            return schemas.ExpenseResult(
                summary=f"Updated: {schemas.expense_summary(view)}",
                expense=schemas.expense_out(view),
            )

        return run_tool(action)

    @mcp.tool(title="Delete expense", annotations=REMOVES)
    def delete_expense(expense_id: ExpenseId) -> schemas.DoneResult:
        """Delete an expense recorded by mistake (whoever paid it, or the host).
        Confirm with the user first."""
        return run_tool(
            lambda session, actor_id: schemas.DoneResult(
                summary=schemas.deleted_expense_summary(
                    expenses.delete_expense(session, actor_id, expense_id)
                )
            )
        )

    @mcp.tool(title="List expenses", annotations=READ_ONLY)
    def list_expenses(event_id: EventId) -> schemas.ExpensesResult:
        """All expenses of the event with who shares each one, and all payments."""
        return run_tool(
            lambda session, actor_id: schemas.expenses_result(
                expenses.list_expenses(session, actor_id, event_id)
            )
        )

    @mcp.tool(title="Record payment", annotations=ADDITIVE)
    def record_payment(
        event_id: EventId,
        amount: Amount,
        to_user: Annotated[
            str | None, Field(description="Money YOU sent: who you paid (user id, list_guests)")
        ] = None,
        from_user: Annotated[
            str | None, Field(description="Money YOU received: who paid you (user id)")
        ] = None,
    ) -> schemas.PaymentResult:
        """Record a payment to settle up: money YOU sent ("I sent Anna ₪100" -> to_user)
        or money YOU received ("Dana paid me ₪100 in cash" -> from_user). Exactly one.
        Works with removed guests who are still in settle_up."""

        def action(session: Session, actor_id: str) -> schemas.PaymentResult:
            view = expenses.record_payment(
                session, actor_id, event_id, amount=amount, to_user=to_user, from_user=from_user
            )
            return schemas.PaymentResult(
                summary=schemas.payment_summary(view), payment=schemas.payment_out(view)
            )

        return run_tool(action)

    @mcp.tool(title="Delete payment", annotations=REMOVES)
    def delete_payment(
        payment_id: Annotated[
            str, Field(description="Payment id, e.g. 'pay_x7k2p9' (from list_expenses)")
        ],
    ) -> schemas.DoneResult:
        """Delete a payment recorded by mistake: whoever sent it, whoever it was to (if it
        never arrived), or the host. Confirm with the user first."""
        return run_tool(
            lambda session, actor_id: schemas.DoneResult(
                summary=schemas.payment_summary(
                    expenses.delete_payment(session, actor_id, payment_id), "Deleted"
                )
            )
        )

    @mcp.tool(title="Settle up", annotations=READ_ONLY)
    def settle_up(event_id: EventId) -> schemas.SettleUpResult:
        """Who owes whom: everyone's balance (paid, share, payments, net) and the transfers
        that make everyone even, with as few transfers as practical. Removed guests with
        money still in the books are included."""
        return run_tool(
            lambda session, actor_id: schemas.settle_up_result(
                balances.settle_up(session, actor_id, event_id)
            )
        )

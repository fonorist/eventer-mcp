"""Balances and settle-up (M4 task 4.3): where everyone stands, and who pays whom.

Worked out on the spot from what's recorded (expenses, their FIXED shares, payments):
  paid      = expenses this person paid for the group
  share     = their shares of expenses
  sent      = payments they sent back;  received = payments they got
  net       = paid - share + sent - received
              (> 0: the group owes them; < 0: they owe the group; always sums to 0)
Then algorithms/settle.py turns the nets into the fewest practical transfers.
A guest removed from the event still appears while they have money in the books.
"""

from dataclasses import dataclass

from sqlmodel import Session, col, select

from eventer_mcp.algorithms.settle import net_balances, settle
from eventer_mcp.models import Expense, ExpenseShare, Membership, Payment, User
from eventer_mcp.services._perms import require_member


@dataclass(frozen=True)
class Balance:
    user_id: str
    name: str
    in_event: bool  # False = removed from the event, but still in the books
    paid_minor: int
    share_minor: int
    sent_minor: int
    received_minor: int
    net_minor: int  # > 0: is owed money; < 0: owes money


@dataclass(frozen=True)
class TransferView:
    payer_id: str
    payer_name: str
    payee_id: str
    payee_name: str
    amount_minor: int


@dataclass(frozen=True)
class SettleUp:
    balances: list[Balance]  # every member + anyone removed who's in the books, by name
    transfers: list[TransferView]  # empty = everyone is even
    currency: str


@dataclass(frozen=True)
class _Books:
    paid: list[tuple[str, int]]
    owed: list[tuple[str, int]]
    sent: list[tuple[str, str, int]]


def _books(session: Session, event_id: str) -> _Books:
    expenses = session.exec(select(Expense).where(Expense.event_id == event_id)).all()
    shares = session.exec(
        select(ExpenseShare)
        .join(Expense, col(Expense.id) == col(ExpenseShare.expense_id))
        .where(Expense.event_id == event_id)
    ).all()
    payments = session.exec(select(Payment).where(Payment.event_id == event_id)).all()
    return _Books(
        paid=[(e.paid_by, e.amount_minor) for e in expenses],
        owed=[(s.user_id, s.amount_minor) for s in shares],
        sent=[(p.from_user, p.to_user, p.amount_minor) for p in payments],
    )


def in_books(session: Session, event_id: str) -> set[str]:
    """Everyone who appears in the event's money: paid, shared, sent or received.
    The ONE definition (settle_up and record_payment both use it)."""
    books = _books(session, event_id)
    return (
        {u for u, _ in books.paid}
        | {u for u, _ in books.owed}
        | {u for s, r, _ in books.sent for u in (s, r)}
    )


def net_of(session: Session, event_id: str, user_id: str) -> int:
    """One person's net balance (used by remove_guest to say what they still owe)."""
    books = _books(session, event_id)
    return net_balances(books.paid, books.owed, books.sent).get(user_id, 0)


def settle_up(session: Session, actor_id: str, event_id: str) -> SettleUp:
    """Everyone's balance and the transfers that make everyone even (members only)."""
    event, _ = require_member(session, event_id, actor_id)
    books = _books(session, event_id)
    nets = net_balances(books.paid, books.owed, books.sent)

    members = set(
        session.exec(select(Membership.user_id).where(Membership.event_id == event_id)).all()
    )
    people = members | in_books(session, event_id)
    names = {
        u.id: u.display_name for u in session.exec(select(User).where(col(User.id).in_(people)))
    }

    def total(pairs: list[tuple[str, int]], user: str) -> int:
        return sum(amount for who, amount in pairs if who == user)

    balances = [
        Balance(
            user_id=user,
            name=names.get(user, user),
            in_event=user in members,
            paid_minor=total(books.paid, user),
            share_minor=total(books.owed, user),
            sent_minor=sum(a for s, _, a in books.sent if s == user),
            received_minor=sum(a for _, r, a in books.sent if r == user),
            net_minor=nets.get(user, 0),
        )
        for user in sorted(people, key=lambda u: (names.get(u, u).casefold(), u))
    ]
    transfers = [
        TransferView(
            t.payer,
            names.get(t.payer, t.payer),
            t.payee,
            names.get(t.payee, t.payee),
            t.amount_minor,
        )
        for t in settle(nets)
    ]
    return SettleUp(balances=balances, transfers=transfers, currency=event.currency)

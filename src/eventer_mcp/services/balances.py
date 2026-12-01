"""Balances and settle-up (M4 task 4.3): where everyone stands, and who pays whom.

Everything is worked out on the spot from what's recorded - nothing is stored:
  paid      = expenses this person paid for the group
  share     = their shares of all expenses (services/expenses.py decides who shares what)
  sent      = payments they sent back;  received = payments they got
  net       = paid - share + sent - received
              (> 0: the group owes them; < 0: they owe the group; always sums to 0)
Then algorithms/settle.py turns the nets into the fewest practical transfers.
"""

from dataclasses import dataclass

from sqlmodel import Session, col, select

from eventer_mcp.algorithms.settle import net_balances, settle
from eventer_mcp.models import Expense, Membership, Payment, User
from eventer_mcp.services._perms import require_member
from eventer_mcp.services.expenses import Members, rules_by_expense, shares_of


@dataclass(frozen=True)
class Balance:
    user_id: str
    name: str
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
    balances: list[Balance]  # every member, by name
    transfers: list[TransferView]  # empty = everyone is even
    currency: str


def settle_up(session: Session, actor_id: str, event_id: str) -> SettleUp:
    """Every member's balance and the transfers that make everyone even (members only)."""
    event, _ = require_member(session, event_id, actor_id)
    members = Members.load(session, event_id)
    expenses = session.exec(select(Expense).where(Expense.event_id == event_id)).all()
    rules = rules_by_expense(session, (e.id for e in expenses))
    payments = session.exec(select(Payment).where(Payment.event_id == event_id)).all()

    paid = [(e.paid_by, e.amount_minor) for e in expenses]
    owed = [share for e in expenses for share in shares_of(e, rules[e.id], members)]
    sent = [(p.from_user, p.to_user, p.amount_minor) for p in payments]
    nets = net_balances(paid, owed, sent)

    rows = session.exec(
        select(Membership.user_id, User.display_name)
        .join(User, col(User.id) == col(Membership.user_id))
        .where(Membership.event_id == event_id)
    ).all()
    names = dict(rows)

    def total(pairs: list[tuple[str, int]], user: str) -> int:
        return sum(amount for who, amount in pairs if who == user)

    balances = [
        Balance(
            user_id=user,
            name=name,
            paid_minor=total(paid, user),
            share_minor=total(owed, user),
            sent_minor=sum(a for s, _, a in sent if s == user),
            received_minor=sum(a for _, r, a in sent if r == user),
            net_minor=nets.get(user, 0),
        )
        for user, name in sorted(names.items(), key=lambda kv: (kv[1].casefold(), kv[0]))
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

"""Expenses and payments: who paid what for the group, and money sent back.

Rules (decided with George 2026-12-01 - see the brief):
- The payer is always the caller ("I paid ₪340 for the meat"); nobody records an
  expense in someone else's name.
- Who shares an expense is worked out from the CURRENT members each time - shares are
  never stored as amounts:
  * "only these people" (split_among) -> those of them still in the event;
  * otherwise everyone in the event, minus "except these" (exclude), minus anyone who
    doesn't consume what it contains (labels: non-drinkers don't share the wine).
    Explicitly naming someone in split_among overrides their labels.
  * So someone who joins later shares "everyone" expenses too, and a removed guest's
    shares move to everyone else.
  * If nobody is left to share it (e.g. the only drinker left), the payer carries it.
- Shares are exact to the agora (algorithms/split.py); the leftover agorot go in
  user-id order.
- An expense can be linked to an item ("my 2 bottles of the wine"): it takes the item's
  labels unless others are given. Each person records what THEY paid.
- The payer or the host can change or delete an expense; the sender or the host can
  delete a payment.
- A removed guest's expenses and payments are deleted with them (on_member_removed).
- Every member sees every expense and payment.

No lock (unlike items): no expense change reads a value and then decides based on it
(there is no "how much is left" check) - changes just overwrite fields, and shares are
worked out at read time. Two edits at once simply mean the later one wins.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from sqlalchemy import delete, or_
from sqlmodel import Session, col, select

from eventer_mcp import labels
from eventer_mcp.algorithms.split import split_by_weights
from eventer_mcp.errors import Forbidden, InvalidInput, NotFound
from eventer_mcp.models import (
    EXPENSE_DESCRIPTION_MAX,
    Event,
    Expense,
    ExpenseSplit,
    Item,
    Membership,
    Payment,
    Role,
    User,
    utcnow,
)
from eventer_mcp.money import AmountInput, parse_amount
from eventer_mcp.services._perms import get_membership, require_member
from eventer_mcp.services._validate import clean_text

EXPENSE_NOT_FOUND = "Expense '{}' not found. Use list_expenses to see the event's expenses."
PAYMENT_NOT_FOUND = "Payment '{}' not found. Use list_expenses to see the event's payments."


@dataclass(frozen=True)
class Share:
    user_id: str
    name: str
    amount_minor: int


@dataclass(frozen=True)
class ExpenseView:
    """An expense plus everything worked out from it right now."""

    expense: Expense
    payer_name: str
    item_name: str | None
    split: str  # "everyone" | "only" | "except" - which rule decides who shares it
    named: list[str]  # names in the only/except list
    shares: list[Share]  # who pays how much of it today (sums to the amount)
    currency: str


@dataclass(frozen=True)
class PaymentView:
    payment: Payment
    from_name: str
    to_name: str
    currency: str


@dataclass(frozen=True)
class ExpenseList:
    expenses: list[ExpenseView]
    payments: list[PaymentView]
    total_minor: int
    currency: str


# --- who shares what (pure-ish helpers, also used by balances in 4.3) -----------------


@dataclass(frozen=True)
class _Members:
    """The event's members and what each doesn't consume."""

    excludes: dict[str, labels.Labels]  # user id -> labels they don't consume

    @classmethod
    def load(cls, session: Session, event_id: str) -> "_Members":
        rows = session.exec(select(Membership).where(Membership.event_id == event_id)).all()
        return cls({m.user_id: labels.from_db(m.excludes) for m in rows})


def _sharers(expense: Expense, rules: Sequence[ExpenseSplit], members: _Members) -> list[str]:
    """Who shares this expense today, sorted by user id (see the module docstring)."""
    only = {r.user_id for r in rules if r.shares}
    never = {r.user_id for r in rules if not r.shares}
    contains = labels.from_db(expense.contains)
    if only:
        people = [m for m in members.excludes if m in only]
    else:
        people = [m for m, ex in members.excludes.items() if not ex & contains and m not in never]
    return sorted(people) or [expense.paid_by]  # nobody left: the payer carries it


def shares_of(
    expense: Expense, rules: Sequence[ExpenseSplit], members: _Members
) -> list[tuple[str, int]]:
    """(user id, share) for each person sharing the expense; adds up to the amount."""
    people = _sharers(expense, rules, members)
    amounts = split_by_weights(expense.amount_minor, [1] * len(people))
    return list(zip(people, amounts, strict=True))


def _rules_by_expense(
    session: Session, expense_ids: Iterable[str]
) -> dict[str, list[ExpenseSplit]]:
    ids = list(expense_ids)
    rules: dict[str, list[ExpenseSplit]] = {i: [] for i in ids}
    if ids:
        for rule in session.exec(select(ExpenseSplit).where(col(ExpenseSplit.expense_id).in_(ids))):
            rules[rule.expense_id].append(rule)
    return rules


def _names(session: Session, user_ids: Iterable[str]) -> dict[str, str]:
    ids = set(user_ids)
    if not ids:
        return {}
    users = session.exec(select(User).where(col(User.id).in_(ids))).all()
    return {u.id: u.display_name for u in users}


def _view(
    session: Session, expense: Expense, rules: Sequence[ExpenseSplit], members: _Members
) -> ExpenseView:
    shares = shares_of(expense, rules, members)
    named_ids = [r.user_id for r in rules]
    names = _names(session, [expense.paid_by, *named_ids, *(u for u, _ in shares)])
    item = session.get(Item, expense.item_id) if expense.item_id else None
    event = session.get(Event, expense.event_id)
    split = "only" if any(r.shares for r in rules) else "except" if rules else "everyone"
    return ExpenseView(
        expense=expense,
        payer_name=names.get(expense.paid_by, expense.paid_by),
        item_name=item.name if item else None,
        split=split,
        named=sorted(names.get(u, u) for u in named_ids),
        shares=[Share(u, names.get(u, u), amount) for u, amount in shares],
        currency=event.currency if event else "ILS",
    )


# --- validation ------------------------------------------------------------------------


def _member_ids(session: Session, event_id: str, user_ids: list[str], field: str) -> list[str]:
    """Every id must be a member of the event; returns them de-duplicated, sorted."""
    unique = sorted(set(user_ids))
    for user_id in unique:
        if get_membership(session, event_id, user_id) is None:
            raise InvalidInput(
                f"{field}: '{user_id}' isn't in this event. Use list_guests for ids."
            )
    return unique


def _set_rules(
    session: Session,
    expense: Expense,
    split_among: list[str] | None,
    exclude: list[str] | None,
) -> None:
    """Replace the only/except lists that were passed (None = keep, [] = clear)."""
    current = _rules_by_expense(session, [expense.id])[expense.id]
    only = [r.user_id for r in current if r.shares]
    never = [r.user_id for r in current if not r.shares]
    if split_among is not None:
        only = _member_ids(session, expense.event_id, split_among, "split_among")
    if exclude is not None:
        never = _member_ids(session, expense.event_id, exclude, "exclude")
    if only and never:
        raise InvalidInput(
            "Use either split_among (only these people) or exclude (everyone except these), "
            "not both. Pass [] to clear one."
        )
    session.connection().execute(
        delete(ExpenseSplit).where(col(ExpenseSplit.expense_id) == expense.id)
    )
    for user_id in only:
        session.add(ExpenseSplit(expense_id=expense.id, user_id=user_id, shares=True))
    for user_id in never:
        session.add(ExpenseSplit(expense_id=expense.id, user_id=user_id, shares=False))
    session.flush()


def _check_someone_shares(session: Session, expense: Expense) -> None:
    """When an expense is added or changed, someone besides 'the payer by default' must
    actually qualify - otherwise the caller probably made a mistake."""
    rules = _rules_by_expense(session, [expense.id])[expense.id]
    members = _Members.load(session, expense.event_id)
    only = {r.user_id for r in rules if r.shares}
    never = {r.user_id for r in rules if not r.shares}
    contains = labels.from_db(expense.contains)
    if only:
        return  # named people always share it
    if not any(not ex & contains and m not in never for m, ex in members.excludes.items()):
        raise InvalidInput(
            "Nobody is left to share this expense: everyone is excluded or doesn't consume "
            "what it contains. Change exclude, the labels, or name people in split_among."
        )


def _get_expense(session: Session, actor_id: str, expense_id: str) -> tuple[Expense, Membership]:
    expense = session.get(Expense, expense_id)
    membership = get_membership(session, expense.event_id, actor_id) if expense else None
    if expense is None or membership is None:
        raise NotFound(EXPENSE_NOT_FOUND.format(expense_id))
    return expense, membership


def _require_payer_or_host(
    expense: Expense, membership: Membership, actor_id: str, verb: str
) -> None:
    if expense.paid_by != actor_id and membership.role != Role.HOST:
        raise Forbidden(f"Only whoever paid it or the host can {verb} this expense.")


# --- services --------------------------------------------------------------------------


def add_expense(
    session: Session,
    actor_id: str,
    event_id: str,
    *,
    amount: AmountInput,
    description: str | None = None,
    contains: list[str] | None = None,
    split_among: list[str] | None = None,
    exclude: list[str] | None = None,
    item_id: str | None = None,
) -> ExpenseView:
    """Record that the caller paid `amount` for the group (any member).

    item_id links it to an item of the event: the description and labels default to
    the item's. Who shares it: see the module docstring.
    """
    require_member(session, event_id, actor_id)
    item: Item | None = None
    if item_id is not None:
        item = session.get(Item, item_id)
        if item is None or item.event_id != event_id:
            raise NotFound(f"Item '{item_id}' not found in this event. Use shopping_list.")
    if description is not None:
        text = description
    elif item is not None:
        text = item.name
    else:
        raise InvalidInput("Say what it was for, e.g. description='Meat for the BBQ'.")
    found = (
        labels.item_labels(contains)
        if contains is not None
        else (labels.from_db(item.contains) if item else labels.NO_LABELS)
    )
    expense = Expense(
        event_id=event_id,
        paid_by=actor_id,
        amount_minor=parse_amount(amount),
        description=clean_text(text, "Description", EXPENSE_DESCRIPTION_MAX),
        item_id=item.id if item else None,
        contains=labels.to_db(found),
    )
    session.add(expense)
    session.flush()
    _set_rules(session, expense, split_among, exclude)
    _check_someone_shares(session, expense)
    return _view(
        session,
        expense,
        _rules_by_expense(session, [expense.id])[expense.id],
        _Members.load(session, event_id),
    )


def update_expense(
    session: Session,
    actor_id: str,
    expense_id: str,
    *,
    amount: AmountInput | None = None,
    description: str | None = None,
    contains: list[str] | None = None,
    split_among: list[str] | None = None,
    exclude: list[str] | None = None,
) -> ExpenseView:
    """Change an expense (whoever paid it, or the host). None = keep; for split_among /
    exclude, [] clears the list (back to 'everyone who consumes it'); contains=[] clears
    the labels."""
    expense, membership = _get_expense(session, actor_id, expense_id)
    _require_payer_or_host(expense, membership, actor_id, "change")
    if all(v is None for v in (amount, description, contains, split_among, exclude)):
        raise InvalidInput("Nothing to update. Pass at least one field to change.")
    if amount is not None:
        expense.amount_minor = parse_amount(amount)
    if description is not None:
        expense.description = clean_text(description, "Description", EXPENSE_DESCRIPTION_MAX)
    if contains is not None:
        expense.contains = labels.to_db(labels.item_labels(contains))
    expense.updated_at = utcnow()
    session.add(expense)
    session.flush()
    _set_rules(session, expense, split_among, exclude)
    _check_someone_shares(session, expense)
    return _view(
        session,
        expense,
        _rules_by_expense(session, [expense.id])[expense.id],
        _Members.load(session, expense.event_id),
    )


def delete_expense(session: Session, actor_id: str, expense_id: str) -> ExpenseView:
    """Delete an expense (whoever paid it, or the host). Returns what was deleted."""
    expense, membership = _get_expense(session, actor_id, expense_id)
    _require_payer_or_host(expense, membership, actor_id, "delete")
    rules = _rules_by_expense(session, [expense.id])[expense.id]
    gone = _view(session, expense, rules, _Members.load(session, expense.event_id))
    session.connection().execute(
        delete(ExpenseSplit).where(col(ExpenseSplit.expense_id) == expense.id)
    )
    session.delete(expense)
    session.flush()
    return gone


def list_expenses(session: Session, actor_id: str, event_id: str) -> ExpenseList:
    """Every expense with today's shares, and every payment (members only)."""
    event, _ = require_member(session, event_id, actor_id)
    expenses = session.exec(
        select(Expense)
        .where(Expense.event_id == event_id)
        .order_by(col(Expense.created_at), col(Expense.id))
    ).all()
    rules = _rules_by_expense(session, (e.id for e in expenses))
    members = _Members.load(session, event_id)
    payments = session.exec(
        select(Payment)
        .where(Payment.event_id == event_id)
        .order_by(col(Payment.created_at), col(Payment.id))
    ).all()
    names = _names(session, [u for p in payments for u in (p.from_user, p.to_user)])
    return ExpenseList(
        expenses=[_view(session, e, rules[e.id], members) for e in expenses],
        payments=[
            PaymentView(
                p,
                names.get(p.from_user, p.from_user),
                names.get(p.to_user, p.to_user),
                event.currency,
            )
            for p in payments
        ],
        total_minor=sum(e.amount_minor for e in expenses),
        currency=event.currency,
    )


def record_payment(
    session: Session, actor_id: str, event_id: str, *, to_user: str, amount: AmountInput
) -> PaymentView:
    """Record that the caller sent `amount` to `to_user` (e.g. settling up)."""
    event, _ = require_member(session, event_id, actor_id)
    if to_user == actor_id:
        raise InvalidInput("You can't pay yourself. to_user must be someone else in the event.")
    if get_membership(session, event_id, to_user) is None:
        raise InvalidInput(f"'{to_user}' isn't in this event. Use list_guests for user ids.")
    payment = Payment(
        event_id=event_id, from_user=actor_id, to_user=to_user, amount_minor=parse_amount(amount)
    )
    session.add(payment)
    session.flush()
    names = _names(session, [actor_id, to_user])
    return PaymentView(payment, names[actor_id], names[to_user], event.currency)


def delete_payment(session: Session, actor_id: str, payment_id: str) -> PaymentView:
    """Delete a payment recorded by mistake (whoever sent it, or the host)."""
    payment = session.get(Payment, payment_id)
    membership = get_membership(session, payment.event_id, actor_id) if payment else None
    if payment is None or membership is None:
        raise NotFound(PAYMENT_NOT_FOUND.format(payment_id))
    if payment.from_user != actor_id and membership.role != Role.HOST:
        raise Forbidden("Only whoever sent it or the host can delete this payment.")
    event = session.get(Event, payment.event_id)
    names = _names(session, [payment.from_user, payment.to_user])
    gone = PaymentView(
        payment,
        names.get(payment.from_user, payment.from_user),
        names.get(payment.to_user, payment.to_user),
        event.currency if event else "ILS",
    )
    session.delete(payment)
    session.flush()
    return gone


@dataclass(frozen=True)
class RemovedMoney:
    expenses: int  # how many of their expenses were deleted
    payments: int  # how many payments to or from them were deleted


def on_member_removed(session: Session, event_id: str, user_id: str) -> RemovedMoney:
    """Called by remove_guest (decided 2026-12-01): the guest's expenses and payments
    (both directions) are deleted; their shares move to the others automatically,
    because shares are worked out from the current members."""
    theirs = session.exec(
        select(Expense.id).where(Expense.event_id == event_id, Expense.paid_by == user_id)
    ).all()
    if theirs:
        session.connection().execute(
            delete(ExpenseSplit).where(col(ExpenseSplit.expense_id).in_(theirs))
        )
        session.connection().execute(delete(Expense).where(col(Expense.id).in_(theirs)))
    # They're also no longer named in anyone else's only/except list.
    others = select(Expense.id).where(Expense.event_id == event_id)
    session.connection().execute(
        delete(ExpenseSplit).where(
            col(ExpenseSplit.user_id) == user_id, col(ExpenseSplit.expense_id).in_(others)
        )
    )
    payments = session.exec(
        select(Payment.id).where(
            Payment.event_id == event_id,
            or_(col(Payment.from_user) == user_id, col(Payment.to_user) == user_id),
        )
    ).all()
    if payments:
        session.connection().execute(delete(Payment).where(col(Payment.id).in_(payments)))
    session.expire_all()  # rows deleted with raw SQL must not linger in the session
    return RemovedMoney(expenses=len(theirs), payments=len(payments))

"""Expenses and payments: who paid what for the group, and money sent back.

Rules (decided with George; revised 2026-12-02 after review - see the brief):
- The payer is always the caller ("I paid ₪340 for the meat"); nobody records an
  expense in someone else's name.
- Shares are FIXED when an expense is added, and stored (ExpenseShare). Who shares it
  is decided then, among the current members:
  * "only these people" (split_among) -> those of them in the event;
  * otherwise everyone in the event, minus "except these" (exclude), minus anyone who
    doesn't consume what it contains (labels: non-drinkers don't share the wine).
    Naming someone in split_among overrides their labels.
  * Nobody qualifies -> refused (probably a mistake).
  So someone joining later doesn't share earlier costs, and changing what you consume
  later doesn't change old expenses. Shares are exact to the agora (split.py), the
  leftover agorot in user-id order.
- Editing: changing only the amount re-splits it among the SAME people (fixing a typo
  never changes who pays). Changing the labels or the only/except list decides again:
  current members by the rules, and people removed from the event who already shared
  it KEEP their place (money never moves silently, decided 2026-12-02). The host can
  always fix it by hand: split_among names exactly who shares it, exclude drops
  someone - both accept removed guests who are still in the books.
- An expense can be linked to an item ("my 2 bottles of the wine"): it takes the item's
  name and labels unless others are given. Each person records what THEY paid.
- The payer or the host can change or delete an expense. A payment is recorded by the
  sender ("I paid Anna") or the receiver ("Dana paid me" - also for removed guests who
  paid in cash). The sender, the receiver or the host can delete a payment.
- A removed guest stays in the books: their expenses, shares and payments still count,
  and settle-up shows them by name (decided 2026-12-02). They can't see or dispute
  anything any more, so their balance never gets WORSE unless the host changes it:
  * no new shares: new expenses name current members only; an edit may only keep or
    drop a removed guest who already shares it;
  * their share is capped at what it was - when an expense is re-split, the rest goes
    to the current members (refused if there are none);
  * members can only pay them back what they're still owed (under a lock);
  * only the host can delete a payment they sent.
- Every member sees every expense and payment.

Locking ("write first to take the lock", then read):
- changing or deleting an expense takes its row lock (_lock), so two edits of one
  expense run one after the other and the second works on fresh rows;
- paying back a removed guest locks their RemovedGuest row before reading what they're
  owed (_lock_removed_guest), so two repayments can't both pass the cap.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import update
from sqlmodel import Session, col, select

from eventer_mcp import labels
from eventer_mcp.algorithms.split import split_by_weights
from eventer_mcp.errors import Forbidden, InvalidInput, NotFound
from eventer_mcp.models import (
    EXPENSE_DESCRIPTION_MAX,
    Event,
    Expense,
    ExpenseShare,
    ExpenseSplit,
    Item,
    Membership,
    Payment,
    RemovedGuest,
    Role,
    User,
    utcnow,
)
from eventer_mcp.money import AmountInput, format_amount, parse_amount
from eventer_mcp.services._perms import get_membership, require_member
from eventer_mcp.services._validate import clean_text
from eventer_mcp.services.balances import in_books, net_of

EXPENSE_NOT_FOUND = "Expense '{}' not found. Use list_expenses to see the event's expenses."
PAYMENT_NOT_FOUND = "Payment '{}' not found. Use list_expenses to see the event's payments."

Split = Literal["everyone", "only", "except"]


@dataclass(frozen=True)
class Share:
    user_id: str
    name: str
    amount_minor: int


@dataclass(frozen=True)
class ExpenseView:
    """An expense, ready to show."""

    expense: Expense
    payer_name: str
    item_name: str | None
    split: Split  # which rule decided who shares it
    named: list[str]  # names in the only/except list
    shares: list[Share]  # who pays how much (fixed; sums to the amount)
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


# --- who qualifies (ONE rule, used when adding and when re-deciding) ---------------------


def _qualifying(
    session: Session,
    event_id: str,
    contains: labels.Labels,
    rules: Sequence[ExpenseSplit],
    previous: Iterable[str] = (),
) -> list[str]:
    """Who shares an expense, sorted by user id. May be empty (callers refuse that).

    only-list ("split_among"): exactly the people named (members or removed guests).
    Otherwise: current members by labels minus the except-list, PLUS `previous` sharers
    who were removed from the event (they keep their place unless excluded)."""
    only = {r.user_id for r in rules if r.shares}
    never = {r.user_id for r in rules if not r.shares}
    if only:
        return sorted(only)
    members = session.exec(select(Membership).where(Membership.event_id == event_id)).all()
    current = {m.user_id for m in members}
    people = {
        m.user_id
        for m in members
        if m.user_id not in never and not labels.from_db(m.excludes) & contains
    }
    removed = {p for p in previous if p not in current and p not in never}
    return sorted(people | removed)


def _save_shares(
    session: Session, expense: Expense, people: list[str], *, protect_removed: bool
) -> None:
    """Split the amount exactly among `people` (user-id order) and store it.

    protect_removed (everyone but the host - who may fix anything by hand): a removed
    guest can't see or dispute the expense, so their share may never go UP (review
    2026-12-02). Their old share is a cap; the rest goes to the current members. If
    there's nobody current to take it, the change is refused.
    Old rows are deleted through the ORM (not raw SQL), so the session never holds a
    stale copy that clashes with the new rows."""
    old_rows = session.exec(select(ExpenseShare).where(ExpenseShare.expense_id == expense.id)).all()
    before = {s.user_id: s.amount_minor for s in old_rows}
    shares = dict(
        zip(people, split_by_weights(expense.amount_minor, [1] * len(people)), strict=True)
    )
    if protect_removed:
        members = _members(session, expense.event_id)
        excess = 0
        for user_id in [p for p in people if p not in members]:
            cap = before.get(user_id, 0)
            if shares[user_id] > cap:
                excess += shares[user_id] - cap
                shares[user_id] = cap
        current = [p for p in people if p in members]
        if excess and not current:
            removed = ", ".join(sorted(_names(session, set(people) - members).values()))
            raise InvalidInput(
                f"This would raise the share of {removed}, who is no longer in the event and "
                "can't see it. Exclude them or keep their share (or ask the host)."
            )
        if excess:
            extras = split_by_weights(excess, [1] * len(current))
            for user_id, extra in zip(current, extras, strict=True):
                shares[user_id] += extra
    for old in old_rows:
        session.delete(old)
    session.flush()
    for user_id in people:
        session.add(
            ExpenseShare(expense_id=expense.id, user_id=user_id, amount_minor=shares[user_id])
        )
    session.flush()


def _sharers_now(session: Session, expense: Expense) -> list[str]:
    query = select(ExpenseShare.user_id).where(ExpenseShare.expense_id == expense.id)
    return sorted(session.exec(query).all())


def _decide_shares(session: Session, expense: Expense, *, protect_removed: bool = True) -> None:
    """(Re)decide who shares the expense from its labels and rules, then store shares."""
    rules = session.exec(select(ExpenseSplit).where(ExpenseSplit.expense_id == expense.id)).all()
    people = _qualifying(
        session,
        expense.event_id,
        labels.from_db(expense.contains),
        rules,
        previous=_sharers_now(session, expense),
    )
    if not people:
        raise InvalidInput(
            "Nobody is left to share this expense: everyone is excluded or doesn't consume "
            "what it contains. Change exclude, the labels, or name people in split_among."
        )
    _save_shares(session, expense, people, protect_removed=protect_removed)


# --- loading for display (a few queries per call, not per expense) ------------------------


@dataclass(frozen=True)
class _Loaded:
    shares: dict[str, list[ExpenseShare]]
    rules: dict[str, list[ExpenseSplit]]
    names: dict[str, str]
    items: dict[str, str]


def _load(
    session: Session, expenses: Sequence[Expense], extra_users: Iterable[str] = ()
) -> _Loaded:
    ids = [e.id for e in expenses]
    shares: dict[str, list[ExpenseShare]] = {i: [] for i in ids}
    rules: dict[str, list[ExpenseSplit]] = {i: [] for i in ids}
    if ids:
        for share in session.exec(
            select(ExpenseShare)
            .where(col(ExpenseShare.expense_id).in_(ids))
            .order_by(col(ExpenseShare.user_id))
        ):
            shares[share.expense_id].append(share)
        for rule in session.exec(select(ExpenseSplit).where(col(ExpenseSplit.expense_id).in_(ids))):
            rules[rule.expense_id].append(rule)
    user_ids = {*extra_users, *(e.paid_by for e in expenses)}
    user_ids |= {s.user_id for group in shares.values() for s in group}
    user_ids |= {r.user_id for group in rules.values() for r in group}
    names = _names(session, user_ids)
    item_ids = {e.item_id for e in expenses if e.item_id}
    items = (
        {i.id: i.name for i in session.exec(select(Item).where(col(Item.id).in_(item_ids)))}
        if item_ids
        else {}
    )
    return _Loaded(shares, rules, names, items)


def _names(session: Session, user_ids: Iterable[str]) -> dict[str, str]:
    ids = set(user_ids)
    if not ids:
        return {}
    return {u.id: u.display_name for u in session.exec(select(User).where(col(User.id).in_(ids)))}


def _view(expense: Expense, loaded: _Loaded, currency: str) -> ExpenseView:
    rules = loaded.rules[expense.id]
    split: Split = "only" if any(r.shares for r in rules) else "except" if rules else "everyone"
    names = loaded.names
    return ExpenseView(
        expense=expense,
        payer_name=names.get(expense.paid_by, expense.paid_by),
        item_name=loaded.items.get(expense.item_id) if expense.item_id else None,
        split=split,
        named=sorted(names.get(r.user_id, r.user_id) for r in rules),
        shares=[
            Share(s.user_id, names.get(s.user_id, s.user_id), s.amount_minor)
            for s in loaded.shares[expense.id]
        ],
        currency=currency,
    )


def _view_one(session: Session, expense: Expense) -> ExpenseView:
    event = session.get(Event, expense.event_id)
    if event is None:  # pragma: no cover - impossible: callers checked membership
        raise LookupError(f"Event {expense.event_id} is missing")
    return _view(expense, _load(session, [expense]), event.currency)


# --- validation ------------------------------------------------------------------------


def _members(session: Session, event_id: str) -> set[str]:
    return set(
        session.exec(select(Membership.user_id).where(Membership.event_id == event_id)).all()
    )


def _checked_ids(
    session: Session, event_id: str, user_ids: list[str], allowed: set[str], field: str
) -> list[str]:
    """Every id must be in `allowed`; returns them de-duplicated, sorted."""
    unique = sorted(set(user_ids))
    for user_id in unique:
        if user_id in allowed:
            continue
        if user_id in in_books(session, event_id):  # a removed guest: say why
            name = _names(session, [user_id]).get(user_id, user_id)
            raise InvalidInput(
                f"{field}: {name} is no longer in the event and can't be given new shares."
            )
        raise InvalidInput(f"{field}: '{user_id}' isn't in this event. Use list_guests for ids.")
    return unique


def _set_rules(
    session: Session,
    expense: Expense,
    split_among: list[str] | None,
    exclude: list[str] | None,
    *,
    is_new: bool,
) -> None:
    """Replace the only/except lists that were passed (None = keep, [] = clear).

    Removed guests may only LOSE shares, never gain one (review 2026-12-02 - they can't
    see or dispute new charges): exclude may name any removed guest still in the books
    (when editing); split_among may name a removed guest only if they already share
    this expense. A new expense accepts current members only."""
    current = session.exec(select(ExpenseSplit).where(ExpenseSplit.expense_id == expense.id)).all()
    only = [r.user_id for r in current if r.shares]
    never = [r.user_id for r in current if not r.shares]
    members = _members(session, expense.event_id)
    already_sharing = set() if is_new else set(_sharers_now(session, expense))
    if split_among is not None:
        only = _checked_ids(
            session, expense.event_id, split_among, members | already_sharing, "split_among"
        )
    if exclude is not None:
        removed_in_books = set() if is_new else in_books(session, expense.event_id)
        never = _checked_ids(
            session, expense.event_id, exclude, members | removed_in_books, "exclude"
        )
    if only and never:
        raise InvalidInput(
            "Use either split_among (only these people) or exclude (everyone except these), "
            "not both. Pass [] to clear one."
        )
    for rule in current:
        session.delete(rule)
    session.flush()
    for user_id in only:
        session.add(ExpenseSplit(expense_id=expense.id, user_id=user_id, shares=True))
    for user_id in never:
        session.add(ExpenseSplit(expense_id=expense.id, user_id=user_id, shares=False))
    session.flush()


def _item_in_event(session: Session, event_id: str, item_id: str) -> Item:
    item = session.get(Item, item_id)
    if item is None or item.event_id != event_id:
        raise NotFound(f"Item '{item_id}' not found in this event. Use shopping_list.")
    return item


def _get_expense(session: Session, actor_id: str, expense_id: str) -> tuple[Expense, Membership]:
    expense = session.get(Expense, expense_id)
    membership = get_membership(session, expense.event_id, actor_id) if expense else None
    if expense is None or membership is None:
        raise NotFound(EXPENSE_NOT_FOUND.format(expense_id))
    return expense, membership


def _lock(session: Session, expense: Expense) -> None:
    """Take the expense's row lock (UPDATE), then reload it: a second edit of the same
    expense waits here and then works on fresh rows."""
    result = session.connection().execute(
        update(Expense).where(col(Expense.id) == expense.id).values(updated_at=utcnow())
    )
    if result.rowcount == 0:  # deleted by someone else since we loaded it
        raise NotFound(EXPENSE_NOT_FOUND.format(expense.id))
    session.refresh(expense)


def _lock_removed_guest(session: Session, event_id: str, user_id: str) -> None:
    """Take a lock per removed guest (a no-op UPDATE of their RemovedGuest row) before
    reading their balance - same "write first to take the lock" idea as _lock."""
    session.connection().execute(
        update(RemovedGuest)
        .where(col(RemovedGuest.event_id) == event_id, col(RemovedGuest.user_id) == user_id)
        .values(removed_at=RemovedGuest.removed_at)
    )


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
    item = _item_in_event(session, event_id, item_id) if item_id is not None else None
    if description is not None:
        text = description
    elif item is not None:
        text = item.name
    else:
        raise InvalidInput("Say what it was for, e.g. description='Meat for the BBQ'.")
    if contains is not None:
        found = labels.item_labels(contains)
    else:
        found = labels.from_db(item.contains) if item else labels.NO_LABELS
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
    _set_rules(session, expense, split_among, exclude, is_new=True)
    _decide_shares(session, expense)
    return _view_one(session, expense)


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
    item_id: str | None = None,
) -> ExpenseView:
    """Change an expense (whoever paid it, or the host). None = keep.

    split_among / exclude: [] clears the list. contains=[] clears the labels.
    item_id: link to an item; "" removes the link.
    Changing only the amount keeps the same people; changing labels or the lists
    decides again among the current members.
    """
    expense, membership = _get_expense(session, actor_id, expense_id)
    _require_payer_or_host(expense, membership, actor_id, "change")
    is_host = membership.role == Role.HOST
    fields = (amount, description, contains, split_among, exclude, item_id)
    if all(v is None for v in fields):
        raise InvalidInput("Nothing to update. Pass at least one field to change.")
    _lock(session, expense)
    if amount is not None:
        expense.amount_minor = parse_amount(amount)
    if description is not None:
        expense.description = clean_text(description, "Description", EXPENSE_DESCRIPTION_MAX)
    if contains is not None:
        expense.contains = labels.to_db(labels.item_labels(contains))
    if item_id is not None:
        expense.item_id = _item_in_event(session, expense.event_id, item_id).id if item_id else None
    session.add(expense)
    session.flush()

    if contains is not None or split_among is not None or exclude is not None:
        _set_rules(session, expense, split_among, exclude, is_new=False)
        _decide_shares(session, expense, protect_removed=not is_host)  # re-decide who
    elif amount is not None:
        same_people = _sharers_now(session, expense)  # same people, new amount
        _save_shares(session, expense, same_people, protect_removed=not is_host)
    return _view_one(session, expense)


def delete_expense(session: Session, actor_id: str, expense_id: str) -> ExpenseView:
    """Delete an expense (whoever paid it, or the host). Returns what was deleted."""
    expense, membership = _get_expense(session, actor_id, expense_id)
    _require_payer_or_host(expense, membership, actor_id, "delete")
    _lock(session, expense)
    gone = _view_one(session, expense)
    for row in [
        *session.exec(select(ExpenseShare).where(ExpenseShare.expense_id == expense.id)),
        *session.exec(select(ExpenseSplit).where(ExpenseSplit.expense_id == expense.id)),
    ]:
        session.delete(row)
    session.flush()  # rows pointing at the expense go FIRST (no ORM relationship orders it)
    session.delete(expense)
    session.flush()
    return gone


def list_expenses(session: Session, actor_id: str, event_id: str) -> ExpenseList:
    """Every expense with its shares, and every payment (members only)."""
    event, _ = require_member(session, event_id, actor_id)
    expenses = session.exec(
        select(Expense)
        .where(Expense.event_id == event_id)
        .order_by(col(Expense.created_at), col(Expense.id))
    ).all()
    payments = session.exec(
        select(Payment)
        .where(Payment.event_id == event_id)
        .order_by(col(Payment.created_at), col(Payment.id))
    ).all()
    loaded = _load(session, expenses, (u for p in payments for u in (p.from_user, p.to_user)))
    names = loaded.names
    return ExpenseList(
        expenses=[_view(e, loaded, event.currency) for e in expenses],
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
    session: Session,
    actor_id: str,
    event_id: str,
    *,
    amount: AmountInput,
    to_user: str | None = None,
    from_user: str | None = None,
) -> PaymentView:
    """Record a payment the caller SENT (to_user="...") or RECEIVED (from_user="...").

    Exactly one of them; the other side is the caller. "Received" covers someone who
    paid you in cash - including a guest who was removed but is still in the books.
    """
    event, membership = require_member(session, event_id, actor_id)
    if (to_user is None) == (from_user is None):
        raise InvalidInput(
            "Pass exactly one of to_user (money you sent) or from_user (money you received)."
        )
    other = to_user if to_user is not None else from_user
    if other == actor_id:
        raise InvalidInput("You can't pay yourself. Name someone else in the event.")
    if other is None or other not in _members(session, event_id) | in_books(session, event_id):
        raise InvalidInput(f"'{other}' isn't in this event. Use list_guests for user ids.")
    sender, receiver = (actor_id, other) if to_user is not None else (other, actor_id)
    amount_minor = parse_amount(amount)
    removed = receiver not in _members(session, event_id)
    if removed and membership.role != Role.HOST:
        # Paying a removed guest can only pay them BACK, never create a new debt they
        # can't see or dispute (review 2026-12-02). "Received from" them is always fine.
        # Lock first, then read what they're owed: two members paying them back at the
        # same moment take turns, so they can't both pass the check.
        _lock_removed_guest(session, event_id, receiver)
        owed = max(net_of(session, event_id, receiver), 0)
        if amount_minor > owed:
            name = _names(session, [receiver]).get(receiver, receiver)
            raise InvalidInput(
                f"{name} is no longer in the event; you can only pay back what they're "
                f"still owed ({format_amount(owed, event.currency)})."
            )
    payment = Payment(
        event_id=event_id, from_user=sender, to_user=receiver, amount_minor=amount_minor
    )
    session.add(payment)
    session.flush()
    names = _names(session, [sender, receiver])
    return PaymentView(payment, names[sender], names[receiver], event.currency)


def delete_payment(session: Session, actor_id: str, payment_id: str) -> PaymentView:
    """Delete a payment recorded by mistake: whoever sent it, whoever it was to (if it
    never arrived), or the host."""
    payment = session.get(Payment, payment_id)
    membership = get_membership(session, payment.event_id, actor_id) if payment else None
    if payment is None or membership is None:
        raise NotFound(PAYMENT_NOT_FOUND.format(payment_id))
    if actor_id not in (payment.from_user, payment.to_user) and membership.role != Role.HOST:
        raise Forbidden(
            "Only whoever sent it, whoever it was to, or the host can delete a payment."
        )
    is_host = membership.role == Role.HOST
    if not is_host and get_membership(session, payment.event_id, payment.from_user) is None:
        # Deleting a removed guest's payment would raise their debt where they can't see
        # it (review 2026-12-02): the receiver's "it never arrived" needs the host now.
        name = _names(session, [payment.from_user]).get(payment.from_user, payment.from_user)
        raise Forbidden(
            f"{name} is no longer in the event; only the host can delete their payments."
        )
    event = session.get(Event, payment.event_id)
    if event is None:  # pragma: no cover - impossible: membership exists
        raise LookupError(f"Event {payment.event_id} is missing")
    names = _names(session, [payment.from_user, payment.to_user])
    gone = PaymentView(
        payment,
        names.get(payment.from_user, payment.from_user),
        names.get(payment.to_user, payment.to_user),
        event.currency,
    )
    session.delete(payment)
    session.flush()
    return gone

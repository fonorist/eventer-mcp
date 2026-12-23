"""What tools return: Pydantic models = structured output the model can rely on.

Every result starts with `summary`: one plain sentence the model can show the user
as-is. The other fields carry the details. Built from database objects INSIDE the
transaction (tools/_run.py), so nothing is read after the session closes.
"""

from datetime import datetime

from pydantic import BaseModel

from eventer_mcp import labels
from eventer_mcp.models import Event, Invite, Role
from eventer_mcp.money import format_amount
from eventer_mcp.services.balances import SettleUp
from eventer_mcp.services.expenses import ExpenseList, ExpenseView, PaymentView, Split
from eventer_mcp.services.items import ITEM_STATUSES, ItemStatus, ItemView
from eventer_mcp.services.overview import EventOverview
from eventer_mcp.services.santa import SantaStatus, SantaTarget
from eventer_mcp.services.shopping import GroupBy, GroupKind, ShoppingList


class EventOut(BaseModel):
    id: str
    title: str
    date: str  # ISO "2026-12-31"
    location: str | None
    budget: str | None  # formatted, e.g. "₪1,500.00"
    budget_minor: int | None  # exact amount in agorot/cents
    currency: str
    notes: str | None
    my_role: Role


class EventListItem(BaseModel):
    id: str
    title: str
    date: str
    my_role: Role


class GuestOut(BaseModel):
    user_id: str
    display_name: str
    role: Role
    dietary: str | None
    excludes: list[str]  # labels they don't consume (fair splitting)
    notes: str | None  # only shown to the host and to the guest themselves


class EventResult(BaseModel):
    summary: str
    event: EventOut


class MyEventsResult(BaseModel):
    summary: str
    events: list[EventListItem]


class ItemStatsOut(BaseModel):
    # One field per status in items.ITEM_STATUSES (fixed fields read better for the model
    # than a dict); tests/unit/test_schemas.py fails if the two ever differ.
    open: int
    partly_claimed: int
    claimed: int
    done: int
    est_total: str  # sum of known estimates, e.g. '₪850.00'
    est_total_minor: int
    unknown_costs: int  # items without an estimate


class EventDetailsResult(BaseModel):
    summary: str
    event: EventOut
    host_name: str
    member_count: int
    items: ItemStatsOut
    spent: str  # all expenses so far
    spent_minor: int
    my_balance: str  # yours: positive = you're owed, negative = you owe
    my_balance_minor: int
    santa: "SantaStatusResult"  # never pairs


class InviteResult(BaseModel):
    summary: str
    code: str
    event_id: str
    expires_at: str  # ISO timestamp, UTC (every invite expires)
    max_uses: int | None


class JoinedEvent(BaseModel):
    summary: str
    event: EventOut
    already_member: bool
    host_user_id: str  # who hosts it (an agent can tell the host who joined)


class GuestsResult(BaseModel):
    summary: str
    guests: list[GuestOut]


class MembershipResult(BaseModel):
    summary: str
    event_id: str
    dietary: str | None
    excludes: list[str]
    notes: str | None


class DoneResult(BaseModel):
    summary: str


def event_out(event: Event, my_role: Role) -> EventOut:
    return EventOut(
        id=event.id,
        title=event.title,
        date=event.event_date.isoformat(),
        location=event.location,
        budget=None
        if event.budget_minor is None
        else format_amount(event.budget_minor, event.currency),
        budget_minor=event.budget_minor,
        currency=event.currency,
        notes=event.notes,
        my_role=my_role,
    )


def iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def invite_result(invite: Invite, event_title: str) -> InviteResult:
    expires = iso(invite.expires_at)
    uses = "unlimited uses" if invite.max_uses is None else f"up to {invite.max_uses} uses"
    return InviteResult(
        summary=(
            f"Invite code {invite.code} for '{event_title}' ({uses}, expires {expires[:10]}). "
            "Share it with guests; they join with join_event."
        ),
        code=invite.code,
        event_id=invite.event_id,
        expires_at=expires,
        max_uses=invite.max_uses,
    )


# --- items & shopping list ---------------------------------------------------------


class ClaimOut(BaseModel):
    user_id: str
    display_name: str
    quantity: int


class ItemOut(BaseModel):
    id: str
    name: str
    quantity: int
    unit: str | None
    category: str | None
    est_cost: str | None  # formatted estimate for the whole quantity, e.g. "₪120.00"
    est_cost_minor: int | None
    contains: list[str]  # consumption labels, e.g. ["alcohol"]
    status: ItemStatus
    claimed: int
    remaining: int
    claims: list[ClaimOut]


class ItemResult(BaseModel):
    summary: str
    item: ItemOut


class AddItemResult(BaseModel):
    summary: str
    item: ItemOut
    same_name_item_ids: list[str]  # already on the list with the same name


class ShoppingLineOut(BaseModel):
    item_id: str
    name: str
    quantity: int
    unit: str | None
    status: ItemStatus
    est_cost: str | None
    paid: str | None  # actually paid (expenses linked to the item); None = nothing recorded
    contains: list[str]
    bringers: list[str]  # category view: e.g. ["Dana x1"]


class ShoppingGroupOut(BaseModel):
    kind: GroupKind
    label: str  # display name, "Unclaimed", or the category
    user_id: str | None  # set for kind="person"
    lines: list[ShoppingLineOut]
    est_total: str
    unknown_costs: int


class ShoppingListResult(BaseModel):
    summary: str
    group_by: GroupBy
    currency: str
    groups: list[ShoppingGroupOut]
    est_total: str
    est_total_minor: int
    unknown_costs: int
    open_items: int  # items that still need someone


def _money(minor: int | None, currency: str) -> str | None:
    return None if minor is None else format_amount(minor, currency)


def item_out(view: ItemView) -> ItemOut:
    item = view.item
    return ItemOut(
        id=item.id,
        name=item.name,
        quantity=item.quantity,
        unit=item.unit,
        category=item.category,
        est_cost=_money(item.est_cost_minor, view.currency),
        est_cost_minor=item.est_cost_minor,
        contains=labels.as_list(view.contains),
        status=view.status,
        claimed=view.claimed,
        remaining=view.remaining,
        claims=[
            ClaimOut(user_id=c.user_id, display_name=c.display_name, quantity=c.quantity)
            for c in view.claims
        ],
    )


def shopping_list_result(result: ShoppingList) -> ShoppingListResult:
    cur = result.currency
    groups = [
        ShoppingGroupOut(
            kind=g.kind,
            label=g.label,
            user_id=g.user_id,
            lines=[
                ShoppingLineOut(
                    item_id=line.item_id,
                    name=line.name,
                    quantity=line.quantity,
                    unit=line.unit,
                    status=line.status,
                    est_cost=_money(line.est_cost_minor, cur),
                    paid=_money(line.paid_minor, cur),
                    contains=labels.as_list(line.contains),
                    bringers=[f"{b.display_name} x{b.quantity}" for b in line.bringers],
                )
                for line in g.lines
            ],
            est_total=format_amount(g.est_total_minor, cur),
            unknown_costs=g.unknown_costs,
        )
        for g in result.groups
    ]
    parts = [f"Estimated total {format_amount(result.est_total_minor, cur)}"]
    if result.unknown_costs:
        parts.append(f"{result.unknown_costs} line(s) without an estimate")
    if result.open_items:
        parts.append(f"{result.open_items} item(s) still need someone")
    summary = "The list is empty." if not groups else "; ".join(parts) + "."
    return ShoppingListResult(
        summary=summary,
        group_by=result.group_by,
        currency=cur,
        groups=groups,
        est_total=format_amount(result.est_total_minor, cur),
        est_total_minor=result.est_total_minor,
        unknown_costs=result.unknown_costs,
        open_items=result.open_items,
    )


# --- Secret Santa --------------------------------------------------------------------
# PRIVACY: no schema here has a field for anyone else's pair. SantaTargetResult is
# only ever built from my_santa_target, i.e. for the giver about their own receiver.


class SantaStatusResult(BaseModel):
    summary: str
    set_up: bool
    drawn: bool
    drawn_at: str | None  # ISO, UTC - changes when a fresh circle is drawn
    participants: int
    i_take_part: bool
    waiting: int  # taking part from the next draw (joined / opted in after this one)
    i_am_waiting: bool
    easy_to_guess: bool  # group so small that people can work out the circle
    budget: str | None  # per gift, e.g. '₪100.00'
    budget_minor: int | None
    my_wishlist: str | None  # the caller's own wishlist only


class SantaTargetResult(BaseModel):
    summary: str
    receiver_id: str
    receiver_name: str
    wishlist: str | None  # None = they didn't write one: surprise them
    budget: str | None
    budget_minor: int | None


def santa_status_result(status: SantaStatus, done: str | None = None) -> SantaStatusResult:
    """`done` = what just happened (e.g. 'Drawn.'), put before the state."""
    if not status.set_up:
        state = "Secret Santa isn't set up for this event."
    else:
        budget = _money(status.budget_minor, status.currency)
        if status.i_take_part:
            me = "You're in."
        elif status.i_am_waiting:
            me = "You're in from the next draw."
        else:
            me = "You're not taking part."
        state = (
            f"Secret Santa: {'drawn' if status.drawn else 'not drawn yet'}, "
            f"{status.participants} taking part"
            + (f" ({status.waiting} more from the next draw)" if status.waiting else "")
            + (f", budget {budget} per gift" if budget else "")
            + f". {me}"
        )
        if status.easy_to_guess:
            state += (
                " Heads-up: with this group and these exclusions, someone can work out"
                " another person's pair (often who has them) from their own target. More"
                " people or fewer exclusions avoid that."
            )
    return SantaStatusResult(
        summary=f"{done} {state}" if done else state,
        set_up=status.set_up,
        drawn=status.drawn,
        drawn_at=iso(status.drawn_at) if status.drawn_at else None,
        participants=status.participants,
        i_take_part=status.i_take_part,
        waiting=status.waiting,
        i_am_waiting=status.i_am_waiting,
        easy_to_guess=status.easy_to_guess,
        budget=_money(status.budget_minor, status.currency),
        budget_minor=status.budget_minor,
        my_wishlist=status.my_wishlist,
    )


def santa_target_result(target: SantaTarget) -> SantaTargetResult:
    budget = _money(target.budget_minor, target.currency)
    wish = (
        f"Their wishlist: {target.wishlist}"
        if target.wishlist
        else "They didn't write a wishlist - surprise them"
    )
    return SantaTargetResult(
        summary=f"You're Secret Santa for {target.receiver_name}. {wish}."
        + (f" Budget: {budget}." if budget else ""),
        receiver_id=target.receiver_id,
        receiver_name=target.receiver_name,
        wishlist=target.wishlist,
        budget=budget,
        budget_minor=target.budget_minor,
    )


# --- Expenses, payments, settle-up (M4) --------------------------------------------------


class ShareOut(BaseModel):
    user_id: str
    name: str
    amount: str  # e.g. '₪100.00'
    amount_minor: int


class ExpenseOut(BaseModel):
    id: str
    description: str
    amount: str
    amount_minor: int
    paid_by_id: str
    paid_by: str
    item_id: str | None
    item_name: str | None
    contains: list[str]
    split: Split  # "everyone" (who consumes it) | "only" (named people) | "except" (named)
    named: list[str]  # the people in the only/except list
    shares: list[ShareOut]  # who pays how much (fixed when added / last re-decided)


class ExpenseResult(BaseModel):
    summary: str
    expense: ExpenseOut


class PaymentOut(BaseModel):
    id: str
    from_user_id: str
    from_name: str
    to_user_id: str
    to_name: str
    amount: str
    amount_minor: int
    created_at: str  # ISO, UTC


class PaymentResult(BaseModel):
    summary: str
    payment: PaymentOut


class ExpensesResult(BaseModel):
    summary: str
    expenses: list[ExpenseOut]
    payments: list[PaymentOut]
    total: str
    total_minor: int


class BalanceOut(BaseModel):
    user_id: str
    name: str
    in_event: bool  # False = removed from the event, but still in the books
    paid: str
    share: str
    sent: str
    received: str
    net: str  # positive = is owed money, negative = owes
    net_minor: int


class TransferOut(BaseModel):
    payer_id: str
    payer: str
    payee_id: str
    payee: str
    amount: str
    amount_minor: int


class SettleUpResult(BaseModel):
    summary: str
    balances: list[BalanceOut]
    transfers: list[TransferOut]  # empty = everyone is even


def expense_out(view: ExpenseView) -> ExpenseOut:
    e, cur = view.expense, view.currency
    return ExpenseOut(
        id=e.id,
        description=e.description,
        amount=format_amount(e.amount_minor, cur),
        amount_minor=e.amount_minor,
        paid_by_id=e.paid_by,
        paid_by=view.payer_name,
        item_id=e.item_id,
        item_name=view.item_name,
        contains=labels.as_list(labels.from_db(e.contains)),
        split=view.split,
        named=view.named,
        shares=[
            ShareOut(
                user_id=s.user_id,
                name=s.name,
                amount=format_amount(s.amount_minor, cur),
                amount_minor=s.amount_minor,
            )
            for s in view.shares
        ],
    )


def expense_summary(view: ExpenseView) -> str:
    """'George paid ₪300.00 for Dinner, shared by Alex ₪100.00, Dana ₪100.00, George ₪100.00.'"""
    cur = view.currency
    by_name = sorted(view.shares, key=lambda s: (s.name.casefold(), s.user_id))  # readable order
    parts = ", ".join(f"{s.name} {format_amount(s.amount_minor, cur)}" for s in by_name)
    return (
        f"{view.payer_name} paid {format_amount(view.expense.amount_minor, cur)} for "
        f"{view.expense.description}, shared by {parts}."
    )


def payment_out(view: PaymentView) -> PaymentOut:
    p = view.payment
    return PaymentOut(
        id=p.id,
        from_user_id=p.from_user,
        from_name=view.from_name,
        to_user_id=p.to_user,
        to_name=view.to_name,
        amount=format_amount(p.amount_minor, view.currency),
        amount_minor=p.amount_minor,
        created_at=iso(p.created_at),
    )


def expenses_result(listed: ExpenseList) -> ExpensesResult:
    n, m = len(listed.expenses), len(listed.payments)
    total = format_amount(listed.total_minor, listed.currency)
    summary = (
        "No expenses yet."
        if n == 0 and m == 0
        else f"{n} expense(s), {total} in total; {m} payment(s). "
        "Use settle_up to see who owes whom."
    )
    return ExpensesResult(
        summary=summary,
        expenses=[expense_out(v) for v in listed.expenses],
        payments=[payment_out(p) for p in listed.payments],
        total=total,
        total_minor=listed.total_minor,
    )


def settle_up_result(result: SettleUp) -> SettleUpResult:
    cur = result.currency
    if result.transfers:
        steps = "; ".join(
            f"{t.payer_name} pays {t.payee_name} {format_amount(t.amount_minor, cur)}"
            for t in result.transfers
        )
        summary = f"To settle up: {steps}."
    else:
        summary = "Everyone is even - nothing to settle."
    return SettleUpResult(
        summary=summary,
        balances=[
            BalanceOut(
                user_id=b.user_id,
                name=b.name,
                in_event=b.in_event,
                paid=format_amount(b.paid_minor, cur),
                share=format_amount(b.share_minor, cur),
                sent=format_amount(b.sent_minor, cur),
                received=format_amount(b.received_minor, cur),
                net=format_amount(b.net_minor, cur),
                net_minor=b.net_minor,
            )
            for b in result.balances
        ],
        transfers=[
            TransferOut(
                payer_id=t.payer_id,
                payer=t.payer_name,
                payee_id=t.payee_id,
                payee=t.payee_name,
                amount=format_amount(t.amount_minor, cur),
                amount_minor=t.amount_minor,
            )
            for t in result.transfers
        ],
    )


def payment_summary(view: PaymentView, verb: str = "Recorded") -> str:
    """'Recorded: Dana paid George ₪100.00.'"""
    amount = format_amount(view.payment.amount_minor, view.currency)
    return f"{verb}: {view.from_name} paid {view.to_name} {amount}."


def deleted_expense_summary(view: ExpenseView) -> str:
    amount = format_amount(view.expense.amount_minor, view.currency)
    return f"Deleted the expense '{view.expense.description}' ({amount})."


def removed_guest_money(name: str, net_minor: int, currency: str) -> str:
    """What a removed guest still owes / is owed - it stays in settle_up."""
    amount = format_amount(abs(net_minor), currency)
    if net_minor < 0:
        return f"{name} still owes {amount}; it stays in settle_up."
    return f"{name} is still owed {amount}; it stays in settle_up."


def santa_after_removal(redraw: str | None, *, host_view: bool) -> str:
    """What a removal / leave did to a drawn Secret Santa round ('' if nothing)."""
    if redraw == "redrawn":
        tail = " - each person should check my_santa_target again." if host_view else "."
        return " Secret Santa was drawn again for everyone still taking part" + tail
    if redraw == "cleared":
        if host_view:
            return (
                " A new Secret Santa circle isn't possible with the current exclusions, so"
                " the draw was cleared - fix the exclusions and run santa_draw again."
            )
        return (
            " The Secret Santa draw was cleared (no new circle was possible); the host can redraw."
        )
    return ""


def balance_words(net_minor: int, currency: str) -> str:
    """'you're owed ₪125.00' / 'you owe ₪40.00' / 'you're even'."""
    if net_minor > 0:
        return f"you're owed {format_amount(net_minor, currency)}"
    if net_minor < 0:
        return f"you owe {format_amount(-net_minor, currency)}"
    return "you're even"


def status_words(status: ItemStatus) -> str:
    """'partly_claimed' -> 'partly claimed' (one wording for every reply and page)."""
    return status.replace("_", " ")


def status_counts(counts: dict[ItemStatus, int]) -> str:
    """'1 open, 1 partly claimed, 0 claimed, 0 done' - in ITEM_STATUSES order."""
    return ", ".join(f"{counts[s]} {status_words(s)}" for s in ITEM_STATUSES)


def event_details_result(overview: EventOverview) -> EventDetailsResult:
    details, cur = overview.details, overview.details.event.currency
    out = event_out(details.event, details.my_role)
    stats = overview.items
    counts = stats.by_status
    parts = [
        f"'{out.title}' on {out.date}, hosted by {details.host_name}, "
        f"{details.member_count} people in."
    ]
    if any(counts.values()):
        estimate = format_amount(stats.est_total_minor, cur)
        budget = f" of {out.budget} budget" if out.budget else ""
        parts.append(f"Items: {status_counts(counts)}; estimated {estimate}{budget}.")
    if overview.spent_minor or overview.my_net_minor:
        parts.append(
            f"Spent {format_amount(overview.spent_minor, cur)}; "
            f"{balance_words(overview.my_net_minor, cur)}."
        )
    santa_out = santa_status_result(overview.santa)
    if overview.santa.set_up:
        parts.append(santa_out.summary)
    return EventDetailsResult(
        summary=" ".join(parts),
        event=out,
        host_name=details.host_name,
        member_count=details.member_count,
        items=ItemStatsOut(
            **counts,  # one field per status (test_schemas.py keeps the two in step)
            est_total=format_amount(stats.est_total_minor, cur),
            est_total_minor=stats.est_total_minor,
            unknown_costs=stats.unknown_costs,
        ),
        spent=format_amount(overview.spent_minor, cur),
        spent_minor=overview.spent_minor,
        my_balance=format_amount(overview.my_net_minor, cur),
        my_balance_minor=overview.my_net_minor,
        santa=santa_out,
    )

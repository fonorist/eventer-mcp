"""The shopping list: the event's items grouped by who brings them, or by category.

Two queries in total (items, then all their claims with names) instead of one query
per item - the list stays fast however many items there are.
Costs are ESTIMATES in minor units, split by quantity with algorithms.split (exact:
the parts always add up to the item's estimate).
Groups are keyed by user id and a `kind`, never by label text: display names aren't
unique, and a user may even be called "Unclaimed".
"""

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Literal

from sqlmodel import Session, col, select

from eventer_mcp import labels
from eventer_mcp.algorithms.split import split_by_weights
from eventer_mcp.errors import InvalidInput
from eventer_mcp.models import Claim, Expense, Item, User
from eventer_mcp.services._perms import require_member
from eventer_mcp.services.items import ItemStatus, derive_status

GroupBy = Literal["assignee", "category"]
GroupKind = Literal["person", "unclaimed", "category"]
UNCLAIMED_LABEL = "Unclaimed"
NO_CATEGORY = "other"


@dataclass(frozen=True)
class Bringer:
    user_id: str
    display_name: str
    quantity: int


@dataclass(frozen=True)
class ShoppingLine:
    item_id: str
    name: str
    quantity: int  # units in THIS line (a person's share, what's unclaimed, or the item)
    unit: str | None
    status: ItemStatus
    est_cost_minor: int | None  # estimate for this line's units; None = unknown
    bringers: list[Bringer]  # category view: who brings the item
    contains: labels.Labels
    # Actually paid, from expenses linked to the item: by this person (their line) or by
    # anyone (whole-item line). None = nothing recorded.
    paid_minor: int | None = None


@dataclass
class ShoppingGroup:
    kind: GroupKind
    label: str  # display name, "Unclaimed", or the category
    user_id: str | None = None  # set for kind="person"
    lines: list[ShoppingLine] = field(default_factory=list)

    @property
    def est_total_minor(self) -> int:
        return sum(line.est_cost_minor or 0 for line in self.lines)

    @property
    def unknown_costs(self) -> int:
        return sum(1 for line in self.lines if line.est_cost_minor is None)


@dataclass(frozen=True)
class ShoppingList:
    event_id: str
    title: str  # the event's title, so a page of the list needs no second service call
    currency: str
    group_by: GroupBy
    groups: list[ShoppingGroup]
    est_total_minor: int
    unknown_costs: int  # lines without an estimate (not counted in the totals)
    open_items: int  # items that still need someone (whatever the grouping)


@dataclass(frozen=True)
class _ItemClaims:
    item: Item
    bringers: list[Bringer]  # in claim order
    paid: dict[str, int] = field(default_factory=dict)  # user id -> paid via linked expenses

    @property
    def claimed(self) -> int:
        return sum(b.quantity for b in self.bringers)

    @property
    def status(self) -> ItemStatus:
        return derive_status(self.item.quantity, self.claimed, self.item.done_at)

    @property
    def remaining(self) -> int:
        return 0 if self.status == "done" else max(self.item.quantity - self.claimed, 0)

    @property
    def contains(self) -> labels.Labels:
        return labels.from_db(self.item.contains)

    def costs(self, parts: list[int]) -> list[int | None]:
        """The estimate split over `parts` (unit counts)."""
        est = self.item.est_cost_minor
        if not parts:  # e.g. a done item with no claims: nothing to split (never crash a list)
            return []
        if est is None:
            return [None] * len(parts)
        # Comprehension so the type is list[int | None], matching the None case above.
        return [share for share in split_by_weights(est, parts)]

    def line(
        self, quantity: int, cost: int | None, bringers: list[Bringer], paid: int | None = None
    ) -> ShoppingLine:
        item = self.item
        return ShoppingLine(
            item.id,
            item.name,
            quantity,
            item.unit,
            self.status,
            cost,
            bringers,
            self.contains,
            paid,
        )

    @property
    def paid_total(self) -> int | None:
        return sum(self.paid.values()) if self.paid else None


def _load(session: Session, event_id: str) -> list[_ItemClaims]:
    items = session.exec(
        select(Item).where(Item.event_id == event_id).order_by(col(Item.created_at), col(Item.id))
    ).all()
    bringers: dict[str, list[Bringer]] = defaultdict(list)
    rows = session.exec(
        select(Claim, User)
        .join(User, col(User.id) == col(Claim.user_id))
        .join(Item, col(Item.id) == col(Claim.item_id))
        .where(Item.event_id == event_id)
        .order_by(col(Claim.created_at), col(Claim.user_id))
    ).all()
    for claim, user in rows:
        bringers[claim.item_id].append(Bringer(user.id, user.display_name, claim.quantity))
    paid: dict[str, dict[str, int]] = defaultdict(dict)
    for expense in session.exec(
        select(Expense).where(Expense.event_id == event_id, col(Expense.item_id).is_not(None))
    ):
        per_user = paid[expense.item_id or ""]
        per_user[expense.paid_by] = per_user.get(expense.paid_by, 0) + expense.amount_minor

    return [_ItemClaims(item, bringers[item.id], paid[item.id]) for item in items]


def shopping_list(
    session: Session,
    actor_id: str,
    event_id: str,
    *,
    group_by: GroupBy = "assignee",
    only_open: bool = False,
) -> ShoppingList:
    """The event's list (members only).

    group_by="assignee": one group per person with what they bring, plus "Unclaimed".
    group_by="category": one group per category, each line saying who brings it.
    only_open=True: only what still needs someone - the unclaimed units of items that
    aren't done, in BOTH views.
    """
    if group_by not in ("assignee", "category"):
        raise InvalidInput("group_by must be 'assignee' or 'category'.")
    event, _ = require_member(session, event_id, actor_id)
    loaded = _load(session, event_id)
    open_items = sum(1 for ic in loaded if ic.remaining > 0)
    if only_open:
        loaded = [ic for ic in loaded if ic.remaining > 0]

    groups = (
        _by_assignee(loaded, only_open)
        if group_by == "assignee"
        else _by_category(loaded, only_open)
    )
    return ShoppingList(
        event_id=event_id,
        title=event.title,
        currency=event.currency,
        group_by=group_by,
        groups=groups,
        est_total_minor=sum(g.est_total_minor for g in groups),
        unknown_costs=sum(g.unknown_costs for g in groups),
        open_items=open_items,
    )


def _by_assignee(loaded: list[_ItemClaims], only_open: bool) -> list[ShoppingGroup]:
    people: dict[str, ShoppingGroup] = {}
    unclaimed = ShoppingGroup(kind="unclaimed", label=UNCLAIMED_LABEL)
    for ic in loaded:
        # The item's units: each claim in order, then what's still unclaimed.
        parts = [b.quantity for b in ic.bringers] + ([ic.remaining] if ic.remaining else [])
        costs = ic.costs(parts)
        if not only_open:
            for bringer, cost in zip(ic.bringers, costs, strict=False):
                group = people.setdefault(
                    bringer.user_id,
                    ShoppingGroup(
                        kind="person", label=bringer.display_name, user_id=bringer.user_id
                    ),
                )
                group.lines.append(
                    ic.line(bringer.quantity, cost, [], ic.paid.get(bringer.user_id))
                )
        if ic.remaining:
            # Paid by someone who didn't claim it (bought the rest anyway) shows here.
            # (For a fully claimed item, such money only shows in the category view's
            # item total - rare, and that view always has the full picture.)
            claimers = {b.user_id for b in ic.bringers}
            others = sum(a for u, a in ic.paid.items() if u not in claimers)
            unclaimed.lines.append(ic.line(ic.remaining, costs[-1], [], others or None))
    groups = sorted(people.values(), key=lambda g: (g.label.casefold(), g.user_id or ""))

    return groups + ([unclaimed] if unclaimed.lines else [])


def _by_category(loaded: list[_ItemClaims], only_open: bool) -> list[ShoppingGroup]:
    categories: dict[str, ShoppingGroup] = {}
    for ic in loaded:
        label = ic.item.category or NO_CATEGORY
        group = categories.setdefault(label, ShoppingGroup(kind="category", label=label))
        if only_open:
            # Same meaning as the assignee view: only the unclaimed units and their cost.
            parts = [b.quantity for b in ic.bringers] + [ic.remaining]
            group.lines.append(
                ic.line(ic.remaining, ic.costs(parts)[-1], ic.bringers, ic.paid_total)
            )
        else:
            group.lines.append(
                ic.line(ic.item.quantity, ic.item.est_cost_minor, ic.bringers, ic.paid_total)
            )
    order = sorted((c for c in categories if c != NO_CATEGORY), key=str.casefold)

    return [categories[c] for c in order] + (
        [categories[NO_CATEGORY]] if NO_CATEGORY in categories else []
    )

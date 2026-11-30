"""The shopping list: the event's items grouped by who brings them, or by category.

Two queries in total (items, then all their claims with names) instead of one query
per item - the list stays fast however many items there are.
Costs are ESTIMATES in minor units. When an item is split between people, its estimate
is split by quantity; any leftover agora goes to the last share, so group totals
always add up exactly to the overall total.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Literal

from sqlmodel import Session, col, select

from eventer_mcp import labels
from eventer_mcp.errors import InvalidInput
from eventer_mcp.models import Claim, Item, User
from eventer_mcp.services._perms import require_member
from eventer_mcp.services.items import ItemStatus

GroupBy = Literal["assignee", "category"]
UNCLAIMED = "Unclaimed"
NO_CATEGORY = "other"


@dataclass(frozen=True)
class ShoppingLine:
    item_id: str
    name: str
    quantity: int  # units in THIS line (a person's share, or what's still unclaimed)
    unit: str | None
    status: ItemStatus
    est_cost_minor: int | None  # estimate for this line's units; None = unknown
    bringers: list[str]  # e.g. ["Dana x1", "Alex x2"] (category view)
    contains: labels.Labels  # e.g. {ALCOHOL}: decides who shares the cost (M4)


@dataclass
class ShoppingGroup:
    label: str  # a person's name, "Unclaimed", or a category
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
    currency: str
    group_by: GroupBy
    groups: list[ShoppingGroup]
    est_total_minor: int
    unknown_costs: int  # lines without an estimate (not counted in the totals)


@dataclass(frozen=True)
class _ItemClaims:
    item: Item
    claims: list[tuple[str, int]]  # (display name, quantity), in claim order

    @property
    def contains(self) -> labels.Labels:
        return labels.from_db(self.item.contains)

    @property
    def claimed(self) -> int:
        return sum(q for _, q in self.claims)

    @property
    def status(self) -> ItemStatus:
        if self.item.done_at is not None:
            return "done"
        if self.claimed >= self.item.quantity:
            return "claimed"
        return "partly_claimed" if self.claimed > 0 else "open"


def _split_cost(est: int | None, item_quantity: int, parts: list[int]) -> list[int | None]:
    """Split an item's estimate over `parts` (unit counts summing to item_quantity).
    Floor each share; the last share takes the leftover, so shares sum to `est`."""
    if est is None:
        return [None] * len(parts)
    shares = [est * part // item_quantity for part in parts]
    shares[-1] += est - sum(shares)
    return list(shares)


def _load(session: Session, event_id: str) -> list[_ItemClaims]:
    items = session.exec(
        select(Item).where(Item.event_id == event_id).order_by(col(Item.created_at), col(Item.id))
    ).all()
    claims: dict[str, list[tuple[str, int]]] = defaultdict(list)
    rows = session.exec(
        select(Claim, User)
        .join(User, col(User.id) == col(Claim.user_id))
        .join(Item, col(Item.id) == col(Claim.item_id))
        .where(Item.event_id == event_id)
        .order_by(col(Claim.created_at), col(Claim.user_id))
    ).all()
    for claim, user in rows:
        claims[claim.item_id].append((user.display_name, claim.quantity))
    return [_ItemClaims(item, claims[item.id]) for item in items]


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
    only_open=True: only what still needs someone (unclaimed units; nothing done).
    """
    if group_by not in ("assignee", "category"):
        raise InvalidInput("group_by must be 'assignee' or 'category'.")
    event, _ = require_member(session, event_id, actor_id)
    loaded = _load(session, event_id)
    if only_open:
        loaded = [ic for ic in loaded if ic.status in ("open", "partly_claimed")]

    groups = _by_assignee(loaded, only_open) if group_by == "assignee" else _by_category(loaded)
    return ShoppingList(
        event_id=event_id,
        currency=event.currency,
        group_by=group_by,
        groups=groups,
        est_total_minor=sum(g.est_total_minor for g in groups),
        unknown_costs=sum(g.unknown_costs for g in groups),
    )


def _by_assignee(loaded: list[_ItemClaims], only_open: bool) -> list[ShoppingGroup]:
    people: dict[str, ShoppingGroup] = {}
    unclaimed = ShoppingGroup(UNCLAIMED)
    for ic in loaded:
        item = ic.item
        remaining = max(item.quantity - ic.claimed, 0)
        # The item's units: each claim in order, then what's still unclaimed.
        parts = [quantity for _, quantity in ic.claims] + ([remaining] if remaining else [])
        costs = _split_cost(item.est_cost_minor, item.quantity, parts)
        if not only_open:
            # zip stops at the claims; the extra last cost (if any) is the unclaimed share.
            for (name, quantity), cost in zip(ic.claims, costs, strict=False):
                people.setdefault(name, ShoppingGroup(name)).lines.append(
                    ShoppingLine(
                        item.id, item.name, quantity, item.unit, ic.status, cost, [], ic.contains
                    )
                )
        if remaining:
            unclaimed.lines.append(
                ShoppingLine(
                    item.id, item.name, remaining, item.unit, ic.status, costs[-1], [], ic.contains
                )
            )
    groups = [people[name] for name in sorted(people, key=str.casefold)]
    return groups + ([unclaimed] if unclaimed.lines else [])


def _by_category(loaded: list[_ItemClaims]) -> list[ShoppingGroup]:
    categories: dict[str, ShoppingGroup] = {}
    for ic in loaded:
        item = ic.item
        label = item.category or NO_CATEGORY
        categories.setdefault(label, ShoppingGroup(label)).lines.append(
            ShoppingLine(
                item.id,
                item.name,
                item.quantity,
                item.unit,
                ic.status,
                item.est_cost_minor,
                [f"{name} x{quantity}" for name, quantity in ic.claims],
                ic.contains,
            )
        )
    order = sorted((c for c in categories if c != NO_CATEGORY), key=str.casefold)
    return [categories[c] for c in order] + (
        [categories[NO_CATEGORY]] if NO_CATEGORY in categories else []
    )

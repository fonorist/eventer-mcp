"""Items and claims: what the event needs, and who brings what.

Race safety (the "last bottle" problem): two guests claim the last unit at the same
moment. Each claim must first LOCK the item, then count what's left, then insert.
We lock by updating the item's `updated_at` - a plain UPDATE is the one lock that
works the same on both databases:
  - Postgres: the UPDATE row-locks the item; a second claimer waits until the first
    commits, then reads the fresh total.
  - SQLite: any write takes the database's write lock; same effect.
Counting BEFORE locking would let both read "1 left" and both insert.
"""

from dataclasses import dataclass
from typing import Literal

from sqlalchemy import update
from sqlmodel import Session, col, func, select

from eventer_mcp import labels
from eventer_mcp.errors import Conflict, Forbidden, InvalidInput, NotFound
from eventer_mcp.models import (
    CATEGORY_MAX,
    ITEM_NAME_MAX,
    UNIT_MAX,
    Claim,
    Event,
    Item,
    Membership,
    Role,
    User,
    utcnow,
)
from eventer_mcp.money import AmountInput, parse_amount
from eventer_mcp.services._perms import require_member
from eventer_mcp.services._validate import clean_optional_text, clean_text

MAX_QUANTITY = 1000

ItemStatus = Literal["open", "partly_claimed", "claimed", "done"]


@dataclass(frozen=True)
class ClaimView:
    user_id: str
    display_name: str
    quantity: int


@dataclass(frozen=True)
class ItemView:
    """An item plus everything derived from its claims."""

    item: Item
    claims: list[ClaimView]
    claimed: int
    remaining: int
    status: ItemStatus
    contains: labels.Labels
    currency: str  # the event's currency, for showing the estimate


@dataclass(frozen=True)
class AddedItem:
    item: Item
    same_name: list[Item]  # items already on the list with the same name (a hint, not an error)


@dataclass(frozen=True)
class ClaimOutcome:
    view: ItemView
    my_quantity: int  # how many the caller now brings in total


# --- helpers ---------------------------------------------------------------------


def _check_quantity(quantity: int) -> int:
    if not 1 <= quantity <= MAX_QUANTITY:
        raise InvalidInput(f"Quantity must be between 1 and {MAX_QUANTITY}.")
    return quantity


def _get_item(session: Session, actor_id: str, item_id: str) -> tuple[Item, Membership]:
    """The item and the caller's membership of its event - or NotFound (same privacy rule
    as events: a non-member can't tell a missing item from someone else's)."""
    item = session.get(Item, item_id)
    if item is not None:
        try:
            _, membership = require_member(session, item.event_id, actor_id)
            return item, membership
        except NotFound:
            pass
    raise NotFound(f"Item '{item_id}' not found. Use the shopping list to see item ids.")


def _lock_item(session: Session, item_id: str) -> None:
    """Take the item's write lock (see module docstring) before reading claim totals."""
    session.connection().execute(
        update(Item).where(col(Item.id) == item_id).values(updated_at=utcnow())
    )


def claimed_total(session: Session, item_id: str) -> int:
    """How many units of the item are claimed in total (0 if none)."""
    total = session.exec(
        select(func.coalesce(func.sum(Claim.quantity), 0)).where(Claim.item_id == item_id)
    ).one()
    return int(total)


def item_view(session: Session, item: Item) -> ItemView:
    rows = session.exec(
        select(Claim, User)
        .join(User, col(User.id) == col(Claim.user_id))
        .where(Claim.item_id == item.id)
        .order_by(col(Claim.created_at), col(Claim.user_id))
    ).all()
    claims = [ClaimView(user.id, user.display_name, claim.quantity) for claim, user in rows]
    claimed = sum(c.quantity for c in claims)
    status: ItemStatus
    if item.done_at is not None:
        status = "done"
    elif claimed >= item.quantity:
        status = "claimed"
    elif claimed > 0:
        status = "partly_claimed"
    else:
        status = "open"
    return ItemView(
        item=item,
        claims=claims,
        claimed=claimed,
        remaining=max(item.quantity - claimed, 0),
        status=status,
        contains=labels.from_db(item.contains),
        currency=event.currency if (event := session.get(Event, item.event_id)) else "ILS",
    )


def _same_name(a: str, b: str) -> bool:
    return a.casefold() == b.casefold()


# --- services --------------------------------------------------------------------


def add_item(
    session: Session,
    actor_id: str,
    event_id: str,
    *,
    name: str,
    quantity: int = 1,
    unit: str | None = None,
    category: str | None = None,
    est_cost: AmountInput | None = None,
    contains: list[str] | None = None,
) -> AddedItem:
    """Add an item to the event's list (any member).

    `contains`: consumption labels, e.g. ["alcohol"] for wine (labels.py).
    """
    require_member(session, event_id, actor_id)
    clean_name = clean_text(name, "Item name", ITEM_NAME_MAX)
    clean_category = clean_optional_text(category, "Category", CATEGORY_MAX)
    existing = session.exec(select(Item).where(Item.event_id == event_id)).all()
    item = Item(
        event_id=event_id,
        name=clean_name,
        quantity=_check_quantity(quantity),
        unit=clean_optional_text(unit, "Unit", UNIT_MAX),
        # Lower-case so "Drinks" and "drinks" end up in the same shopping-list group.
        category=clean_category.lower() if clean_category else None,
        est_cost_minor=None if est_cost is None else parse_amount(est_cost, allow_zero=True),
        contains=labels.to_db(labels.parse_labels(contains)),
        created_by=actor_id,
    )
    session.add(item)
    session.flush()
    return AddedItem(item=item, same_name=[i for i in existing if _same_name(i.name, clean_name)])


def update_item(
    session: Session,
    actor_id: str,
    item_id: str,
    *,
    name: str | None = None,
    quantity: int | None = None,
    unit: str | None = None,
    category: str | None = None,
    est_cost: AmountInput | None = None,
    contains: list[str] | None = None,
) -> ItemView:
    """Change an item (whoever added it, or the host). None = unchanged.

    unit/category: "" clears. contains: [] clears all labels. est_cost: "0" = free.
    The quantity can't go below what's already claimed.
    """
    item, membership = _get_item(session, actor_id, item_id)
    if item.created_by != actor_id and membership.role != Role.HOST:
        raise Forbidden("Only the person who added this item, or the host, can change it.")
    if all(v is None for v in (name, quantity, unit, category, est_cost, contains)):
        raise InvalidInput("Nothing to update. Pass at least one field to change.")

    if name is not None:
        item.name = clean_text(name, "Item name", ITEM_NAME_MAX)
    if quantity is not None:
        _check_quantity(quantity)
        _lock_item(session, item.id)  # same lock as claims: the claimed total can't move
        claimed = claimed_total(session, item.id)
        if quantity < claimed:
            raise Conflict(
                f"{claimed} of '{item.name}' are already claimed; quantity can't go lower."
            )
        item.quantity = quantity
    if unit is not None:
        item.unit = clean_optional_text(unit, "Unit", UNIT_MAX)
    if category is not None:
        cleaned = clean_optional_text(category, "Category", CATEGORY_MAX)
        item.category = cleaned.lower() if cleaned else None
    if est_cost is not None:
        item.est_cost_minor = parse_amount(est_cost, allow_zero=True)
    if contains is not None:
        item.contains = labels.to_db(labels.parse_labels(contains))
    session.add(item)
    session.flush()
    session.refresh(item)
    return item_view(session, item)


def claim_item(
    session: Session, actor_id: str, item_id: str, quantity: int | None = None
) -> ClaimOutcome:
    """ "I'll bring it." quantity None = everything still unclaimed. Claiming again adds to
    your previous claim. Never more than the item's quantity in total."""
    item, _ = _get_item(session, actor_id, item_id)
    if item.done_at is not None:
        raise Conflict(f"'{item.name}' is already marked done.")
    if quantity is not None:
        _check_quantity(quantity)

    _lock_item(session, item.id)  # 1. lock ...
    remaining = item.quantity - claimed_total(session, item.id)  # 2. ... then count
    if remaining <= 0:
        raise Conflict(f"Nothing left to claim: all of '{item.name}' is already taken.")
    take = remaining if quantity is None else quantity
    if take > remaining:
        raise Conflict(f"Only {remaining} of '{item.name}' left to claim.")

    claim = session.get(Claim, {"item_id": item.id, "user_id": actor_id})
    if claim is None:
        claim = Claim(item_id=item.id, user_id=actor_id, quantity=take)
    else:
        claim.quantity += take
    session.add(claim)  # 3. insert/update
    session.flush()
    session.refresh(item)  # updated_at changed in the database
    return ClaimOutcome(view=item_view(session, item), my_quantity=claim.quantity)


def unclaim_item(session: Session, actor_id: str, item_id: str) -> ItemView:
    """Drop your whole claim on an item."""
    item, _ = _get_item(session, actor_id, item_id)
    claim = session.get(Claim, {"item_id": item.id, "user_id": actor_id})
    if claim is None:
        raise NotFound(f"You haven't claimed '{item.name}'.")
    if item.done_at is not None:
        raise Conflict(f"'{item.name}' is already marked done; it can't be unclaimed.")
    _lock_item(session, item.id)
    session.delete(claim)
    session.flush()
    session.refresh(item)
    return item_view(session, item)


def mark_item_done(session: Session, actor_id: str, item_id: str) -> ItemView:
    """Mark an item bought/brought. Allowed for someone who claimed it, or the host.
    Marking it twice is harmless."""
    item, membership = _get_item(session, actor_id, item_id)
    has_claim = session.get(Claim, {"item_id": item.id, "user_id": actor_id}) is not None
    if not has_claim and membership.role != Role.HOST:
        raise Forbidden("Only someone bringing this item, or the host, can mark it done.")
    if item.done_at is None:
        item.done_at = utcnow()
        session.add(item)
        session.flush()
    return item_view(session, item)


def delete_item(session: Session, actor_id: str, item_id: str) -> str:
    """Delete an item and its claims. Allowed for whoever added it, or the host.
    Returns the item's name."""
    item, membership = _get_item(session, actor_id, item_id)
    if item.created_by != actor_id and membership.role != Role.HOST:
        raise Forbidden("Only the person who added this item, or the host, can delete it.")
    name = item.name
    for claim in session.exec(select(Claim).where(Claim.item_id == item.id)).all():
        session.delete(claim)
    session.delete(item)
    session.flush()
    return name


def delete_claims_of_user(session: Session, event_id: str, user_id: str) -> None:
    """Used when a guest is removed: their claims go back to 'open'."""
    item_ids = select(Item.id).where(Item.event_id == event_id)
    for claim in session.exec(
        select(Claim).where(Claim.user_id == user_id, col(Claim.item_id).in_(item_ids))
    ).all():
        session.delete(claim)

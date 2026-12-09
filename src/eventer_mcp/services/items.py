"""Items and claims: what the event needs, and who brings what.

LOCK, THEN READ (the "last bottle" problem and its cousins):
every change to an item or its claims first LOCKS the item, then (re)reads it and its
claims, then checks the rules, then writes. We lock by updating `updated_at` - a plain
UPDATE is the one lock that works the same on both databases:
  - Postgres: the UPDATE row-locks the item; a second writer waits for the first to commit.
  - SQLite: any write takes the database's write lock; same effect.
After locking we REFRESH the item: a copy loaded earlier in the session may be stale
(the host may have changed its quantity or marked it done meanwhile).

CLAIMS SET, THEY DON'T ADD: claim_item(quantity=2) means "I'm bringing 2 in total".
Sending it twice (e.g. a client retry) changes nothing; a smaller number reduces it.

DONE: an item is done when everything needed is bought. Rules:
  - someone bringing it can mark it done only if it's fully claimed;
  - the host can close it anyway: "we don't need the rest" -> quantity shrinks to what
    was claimed; if nobody claimed anything, the host bought it himself;
  - the host can reopen a done item; while done, claims and quantity are frozen.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, get_args

from sqlalchemy import update
from sqlmodel import Session, col, func, select

from eventer_mcp import labels
from eventer_mcp.algorithms.split import split_by_weights
from eventer_mcp.errors import Conflict, Forbidden, InvalidInput, NotFound
from eventer_mcp.models import (
    CATEGORY_MAX,
    ITEM_NAME_MAX,
    UNIT_MAX,
    Claim,
    Event,
    Expense,
    Item,
    Membership,
    Role,
    User,
    utcnow,
)
from eventer_mcp.money import AmountInput, parse_amount
from eventer_mcp.services._perms import lock_membership, require_member
from eventer_mcp.services._validate import clean_optional_text, clean_text

MAX_QUANTITY = 1000

ItemStatus = Literal["open", "partly_claimed", "claimed", "done"]
# The statuses in list order, taken from the Literal above: add a status there and every
# count, summary and page follows.
ITEM_STATUSES: tuple[ItemStatus, ...] = get_args(ItemStatus)


def derive_status(quantity: int, claimed: int, done_at: datetime | None) -> ItemStatus:
    """THE one place an item's status is worked out (items and shopping list both use it)."""
    if done_at is not None:
        return "done"
    if claimed >= quantity:
        return "claimed"
    return "partly_claimed" if claimed > 0 else "open"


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
    remaining: int  # still needs someone (always 0 when done)
    status: ItemStatus
    contains: labels.Labels
    currency: str  # the event's currency, for showing the estimate


@dataclass(frozen=True)
class AddedItem:
    view: ItemView
    same_name: list[Item]  # items already on the list with the same name (a hint, not an error)


@dataclass(frozen=True)
class ClaimOutcome:
    view: ItemView
    my_quantity: int  # how many the caller now brings in total (0 = none)
    had_claim: bool  # did the caller have a claim before this call?


# --- helpers ---------------------------------------------------------------------


def _check_quantity(quantity: int, *, allow_zero: bool = False) -> int:
    low = 0 if allow_zero else 1
    if not low <= quantity <= MAX_QUANTITY:
        raise InvalidInput(f"Quantity must be between {low} and {MAX_QUANTITY}.")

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
    raise NotFound(f"Item '{item_id}' not found. Use shopping_list to see item ids.")


def _lock(session: Session, item: Item) -> None:
    """Lock the item (see module docstring), then reload it: never act on a stale copy."""
    result = session.connection().execute(
        update(Item).where(col(Item.id) == item.id).values(updated_at=utcnow())
    )
    if result.rowcount == 0:  # deleted by someone else since we loaded it (Postgres)
        raise NotFound(f"Item '{item.id}' not found. Use shopping_list to see item ids.")
    session.refresh(item)


def claimed_total(session: Session, item_id: str) -> int:
    """How many units of the item are claimed in total (0 if none)."""
    total = session.exec(
        select(func.coalesce(func.sum(Claim.quantity), 0)).where(Claim.item_id == item_id)
    ).one()

    return int(total)


@dataclass(frozen=True)
class ItemStats:
    """How an event's shopping list is doing (for the event overview)."""

    by_status: dict[ItemStatus, int]  # every status in ITEM_STATUSES order -> count
    est_total_minor: int  # sum of known estimates
    unknown_costs: int  # items without an estimate


def item_stats(session: Session, event_id: str) -> ItemStats:
    """Counts per status and the estimated total, in two queries.
    No permission check: callers check membership first (overview.get_overview)."""
    event_items = session.exec(select(Item).where(Item.event_id == event_id)).all()
    claimed = claimed_totals(session, event_id)
    counts = dict.fromkeys(ITEM_STATUSES, 0)

    for item in event_items:
        counts[derive_status(item.quantity, claimed.get(item.id, 0), item.done_at)] += 1

    return ItemStats(
        by_status=counts,
        est_total_minor=sum(i.est_cost_minor for i in event_items if i.est_cost_minor is not None),
        unknown_costs=sum(1 for i in event_items if i.est_cost_minor is None),
    )


def claimed_totals(session: Session, event_id: str) -> dict[str, int]:
    """Units claimed per item of the event (items nobody claimed are left out).
    The event-wide version of claimed_total: one query instead of one per item."""
    rows = session.exec(
        select(Claim.item_id, func.sum(Claim.quantity))
        .join(Item, col(Item.id) == col(Claim.item_id))
        .where(Item.event_id == event_id)
        .group_by(col(Claim.item_id))
    ).all()

    return {item_id: int(total) for item_id, total in rows}


def _my_claim(session: Session, item_id: str, user_id: str) -> Claim | None:
    return session.get(Claim, {"item_id": item_id, "user_id": user_id})


def item_view(session: Session, item: Item) -> ItemView:
    rows = session.exec(
        select(Claim, User)
        .join(User, col(User.id) == col(Claim.user_id))
        .where(Claim.item_id == item.id)
        .order_by(col(Claim.created_at), col(Claim.user_id))
    ).all()
    claims = [ClaimView(user.id, user.display_name, claim.quantity) for claim, user in rows]
    claimed = sum(c.quantity for c in claims)
    event = session.get(Event, item.event_id)
    if event is None:  # pragma: no cover - impossible: the foreign key guarantees it
        raise LookupError(f"Event {item.event_id} of item {item.id} is missing")
    status = derive_status(item.quantity, claimed, item.done_at)

    return ItemView(
        item=item,
        claims=claims,
        claimed=claimed,
        remaining=0 if status == "done" else max(item.quantity - claimed, 0),
        status=status,
        contains=labels.from_db(item.contains),
        currency=event.currency,
    )


def _same_name(a: str, b: str) -> bool:
    return a.casefold() == b.casefold()


def _clean_category(category: str | None) -> str | None:
    cleaned = clean_optional_text(category, "Category", CATEGORY_MAX)
    # Lower-case so "Drinks" and "drinks" end up in the same shopping-list group.
    return cleaned.lower() if cleaned else None


def _require_owner_or_host(item: Item, membership: Membership, actor_id: str, what: str) -> None:
    if item.created_by != actor_id and membership.role != Role.HOST:
        raise Forbidden(f"Only the person who added this item, or the host, can {what} it.")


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

    `contains`: consumption labels, e.g. ["alcohol"] for wine (labels.py); "pork" also
    adds "meat".
    """
    require_member(session, event_id, actor_id)
    clean_name = clean_text(name, "Item name", ITEM_NAME_MAX)
    existing = session.exec(select(Item).where(Item.event_id == event_id)).all()
    item = Item(
        event_id=event_id,
        name=clean_name,
        quantity=_check_quantity(quantity),
        unit=clean_optional_text(unit, "Unit", UNIT_MAX),
        category=_clean_category(category),
        est_cost_minor=None if est_cost is None else parse_amount(est_cost, allow_zero=True),
        contains=labels.to_db(labels.item_labels(contains)),
        created_by=actor_id,
    )
    session.add(item)
    session.flush()
    return AddedItem(
        view=item_view(session, item),
        same_name=[i for i in existing if _same_name(i.name, clean_name)],
    )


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
    The quantity can't go below what's already claimed, and can't change while the item
    is done (reopen it first).
    """
    item, membership = _get_item(session, actor_id, item_id)
    _require_owner_or_host(item, membership, actor_id, "change")
    if all(v is None for v in (name, quantity, unit, category, est_cost, contains)):
        raise InvalidInput("Nothing to update. Pass at least one field to change.")

    _lock(session, item)  # also bumps updated_at: every change to an item does
    if quantity is not None:
        _check_quantity(quantity)
        if item.done_at is not None:
            raise Conflict(f"'{item.name}' is done; reopen it before changing the quantity.")
        claimed = claimed_total(session, item.id)
        if quantity < claimed:
            raise Conflict(
                f"{claimed} of '{item.name}' are already claimed; quantity can't go lower."
            )
        item.quantity = quantity
    if name is not None:
        item.name = clean_text(name, "Item name", ITEM_NAME_MAX)
    if unit is not None:
        item.unit = clean_optional_text(unit, "Unit", UNIT_MAX)
    if category is not None:
        item.category = _clean_category(category)
    if est_cost is not None:
        item.est_cost_minor = parse_amount(est_cost, allow_zero=True)
    if contains is not None:
        item.contains = labels.to_db(labels.item_labels(contains))
    session.add(item)
    session.flush()
    return item_view(session, item)


def claim_item(
    session: Session, actor_id: str, item_id: str, quantity: int | None = None
) -> ClaimOutcome:
    """ "I'm bringing N of this in total." Sets (doesn't add to) the caller's claim.

    quantity None = everything still unclaimed (on top of what I already bring).
    quantity 0 = drop my claim. Never more than the item's quantity in total.
    """
    item, _ = _get_item(session, actor_id, item_id)
    if quantity is not None:
        _check_quantity(quantity, allow_zero=True)

    # 0. still a member? Checked again UNDER a lock: the host may be removing me right
    #    now, and a claim written after the removal dropped my claims would stay behind.
    if not lock_membership(session, item.event_id, actor_id):
        raise NotFound(f"Item '{item_id}' not found. Use shopping_list to see item ids.")
    _lock(session, item)  # 1. lock + fresh item ...
    if item.done_at is not None:
        raise Conflict(
            f"'{item.name}' is already marked done. The host can reopen it with reopen_item."
        )
    mine = _my_claim(session, item.id, actor_id)
    my_now = mine.quantity if mine else 0
    others = claimed_total(session, item.id) - my_now  # 2. ... then count
    available = item.quantity - others  # the most I can bring in total
    # Others took everything (so I hold nothing). Dropping (0) is still fine; anything
    # else gets "nothing left", never "Only 0 left... Claim 0 or fewer" (0 means "drop").
    if available <= 0 and quantity != 0:
        raise Conflict(
            f"Nothing left to claim: all of '{item.name}' is already taken. "
            "shopping_list(only_open=true) shows what's still needed."
        )
    # None = everything still free; if I already hold it all, nothing changes (safe retry)
    target = available if quantity is None else quantity
    if target > available:
        raise Conflict(
            f"Only {available} of '{item.name}' left to claim. Claim {available} or fewer."
        )

    if target == 0:  # 3. write
        if mine is not None:
            session.delete(mine)
    elif mine is None:
        session.add(Claim(item_id=item.id, user_id=actor_id, quantity=target))
    else:
        mine.quantity = target
        session.add(mine)
    session.flush()
    return ClaimOutcome(
        view=item_view(session, item), my_quantity=target, had_claim=mine is not None
    )


def mark_item_done(session: Session, actor_id: str, item_id: str) -> ItemView:
    """Mark an item bought/brought (see "DONE" in the module docstring). Repeating is harmless."""
    item, membership = _get_item(session, actor_id, item_id)
    _lock(session, item)
    if item.done_at is not None:
        return item_view(session, item)

    is_host = membership.role == Role.HOST
    claimed = claimed_total(session, item.id)
    if _my_claim(session, item.id, actor_id) is None and not is_host:
        raise Forbidden("Only someone bringing this item, or the host, can mark it done.")
    if claimed < item.quantity:
        missing = item.quantity - claimed
        if not is_host:
            raise Conflict(
                f"{missing} of '{item.name}' still unclaimed. Ask the host to close it, or ask "
                "the host or whoever added it to reduce the quantity first."
            )
        if claimed == 0:  # nobody claimed it: the host bought it himself
            session.add(Claim(item_id=item.id, user_id=actor_id, quantity=item.quantity))
        else:  # "we don't need the rest": quantity AND its estimate shrink to what's claimed
            if item.est_cost_minor is not None:
                kept, _dropped = split_by_weights(item.est_cost_minor, [claimed, missing])
                item.est_cost_minor = kept
            item.quantity = claimed
    item.done_at = utcnow()
    session.add(item)
    session.flush()
    return item_view(session, item)


def reopen_item(session: Session, actor_id: str, item_id: str) -> ItemView:
    """Undo "done" (host only): claims and quantity can change again. Repeating is harmless.
    Claims of removed guests are dropped (their units become unclaimed).

    Not a full undo: units dropped when the host closed it don't come back (raise the
    quantity with update_item if they're needed after all).
    """
    item, membership = _get_item(session, actor_id, item_id)
    if membership.role != Role.HOST:
        raise Forbidden("Only the host can reopen an item. Ask the host.")
    _lock(session, item)
    if item.done_at is not None:
        item.done_at = None
        # Claims of people no longer in the event were kept only as a record of who
        # brought it. Now it's live again, so they go: nobody else could remove them.
        members = select(Membership.user_id).where(Membership.event_id == item.event_id)
        for claim in session.exec(
            select(Claim).where(Claim.item_id == item.id, col(Claim.user_id).not_in(members))
        ).all():
            session.delete(claim)
        session.add(item)
        session.flush()
    return item_view(session, item)


def delete_item(session: Session, actor_id: str, item_id: str) -> str:
    """Delete an item and its claims (whoever added it, or the host). Returns its name.
    A done item records who brought what (and, from M4, what was paid): it must be
    reopened by the host first."""
    item, membership = _get_item(session, actor_id, item_id)
    _require_owner_or_host(item, membership, actor_id, "delete")
    _lock(session, item)  # no claim can sneak in while we delete
    if item.done_at is not None:
        raise Conflict(
            f"'{item.name}' is done; the host can reopen it first if it really should go."
        )
    name = item.name
    for claim in session.exec(select(Claim).where(Claim.item_id == item.id)).all():
        session.delete(claim)
    # Money paid for it stays (it was really spent); the expenses just lose the link.
    # Through the ORM (not raw SQL), so loaded objects never keep a stale item_id.
    for expense in session.exec(select(Expense).where(Expense.item_id == item.id)).all():
        expense.item_id = None
        session.add(expense)
    session.delete(item)
    session.flush()
    return name


def delete_claims_of_user(session: Session, event_id: str, user_id: str) -> None:
    """Used when a guest is removed: their claims on NOT-done items go back to the list.
    Claims on done items stay: they record who actually brought what.

    Lock first, then read (CLAUDE.md): find the items, lock them in id order (a fixed
    order, so two removals at once can't deadlock), and only then read the claims.
    """
    item_ids = session.exec(
        select(Claim.item_id)
        .join(Item, col(Item.id) == col(Claim.item_id))
        .where(Claim.user_id == user_id, Item.event_id == event_id)
        .distinct()
        .order_by(col(Claim.item_id))
    ).all()
    for item_id in item_ids:
        item = session.get(Item, item_id)
        if item is None:  # pragma: no cover - deleted between the two statements
            continue
        _lock(session, item)
        claim = _my_claim(session, item.id, user_id)
        if claim is not None and item.done_at is None:
            session.delete(claim)
    session.flush()

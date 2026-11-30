"""Secret Santa: optional per event, one circle, private pairs.

Rules (decided with George - see the brief):
- OPTIONAL: nothing exists until the host runs santa_setup.
- Everyone in the event takes part by default; each person can opt out / back in.
- The draw is one big circle; exclusions (e.g. couples) are respected both ways.
- After the draw, changes REPAIR the circle instead of redrawing (algorithms/santa.py):
  leaving -> only the leaver's giver gets a new target (or ~3 people); joining -> one.
- Wishlists are optional and visible ONLY to that person's Santa.

PRIVACY - the one rule that is never cut: a pair (giver -> receiver) is returned only
to that giver, about their own receiver. Never to the receiver, other members or the
host - not in results, not in summaries, not in error messages.

Every change takes the Santa lock first (UPDATE santa_config.updated_at), then reads
- same "lock, then read" rule as items.
"""

import random
from dataclasses import dataclass

from sqlalchemy import delete, or_, update
from sqlmodel import Session, col, select

from eventer_mcp.algorithms.santa import (
    NoValidAssignment,
    Pairs,
    draw_circle,
    insert_into_circle,
    remove_from_circle,
)
from eventer_mcp.errors import Conflict, InvalidInput
from eventer_mcp.models import (
    WISHLIST_MAX,
    Event,
    Membership,
    SantaConfig,
    SantaExclusion,
    SantaPair,
    SantaParticipant,
    User,
    utcnow,
)
from eventer_mcp.money import AmountInput, parse_amount
from eventer_mcp.services._perms import require_host, require_member
from eventer_mcp.services._validate import clean_optional_text

NOT_SET_UP = "Secret Santa isn't set up for this event. The host can start it with santa_setup."

# Unpredictable draws in production (OS randomness). Tests pass their own seeded rng.
_secure_rng = random.SystemRandom()


@dataclass(frozen=True)
class SantaStatus:
    """What any member may know. Deliberately has NO pair information."""

    set_up: bool
    drawn: bool
    participants: int
    i_take_part: bool
    budget_minor: int | None
    currency: str
    my_wishlist: str | None  # the caller's own wishlist (never anyone else's)


@dataclass(frozen=True)
class SantaTarget:
    """The caller's own receiver - the only pair information that ever leaves."""

    receiver_id: str
    receiver_name: str
    wishlist: str | None  # None = no wishlist: surprise them
    budget_minor: int | None
    currency: str


# --- helpers ---------------------------------------------------------------------


def _require_config(session: Session, event_id: str) -> SantaConfig:
    config = session.get(SantaConfig, event_id)
    if config is None:
        raise Conflict(NOT_SET_UP)
    return config


def _lock(session: Session, config: SantaConfig) -> None:
    """Take the Santa lock for this event, then reload: never act on a stale copy."""
    session.connection().execute(
        update(SantaConfig)
        .where(col(SantaConfig.event_id) == config.event_id)
        .values(updated_at=utcnow())
    )
    session.refresh(config)


def _pairs(session: Session, event_id: str) -> Pairs:
    rows = session.exec(select(SantaPair).where(SantaPair.event_id == event_id)).all()
    return {p.giver_id: p.receiver_id for p in rows}


def _save_pairs(session: Session, event_id: str, pairs: Pairs) -> None:
    """Replace the event's pairs. ORM deletes (not a raw DELETE): rows the session has
    already loaded must leave its identity map too, or re-adding a giver would clash."""
    for old in session.exec(select(SantaPair).where(SantaPair.event_id == event_id)).all():
        session.delete(old)
    session.flush()
    for giver, receiver in pairs.items():
        session.add(SantaPair(event_id=event_id, giver_id=giver, receiver_id=receiver))
    session.flush()


def _exclusions(session: Session, event_id: str) -> set[frozenset[str]]:
    rows = session.exec(select(SantaExclusion).where(SantaExclusion.event_id == event_id)).all()
    return {frozenset({e.user_a, e.user_b}) for e in rows}


def _participant(session: Session, event_id: str, user_id: str) -> SantaParticipant | None:
    return session.get(SantaParticipant, {"event_id": event_id, "user_id": user_id})


def _active_ids(session: Session, event_id: str) -> list[str]:
    rows = session.exec(
        select(SantaParticipant.user_id)
        .where(SantaParticipant.event_id == event_id, col(SantaParticipant.active).is_(True))
        .order_by(col(SantaParticipant.user_id))  # sorted: same seed -> same draw
    ).all()
    return list(rows)


def _member_ids(session: Session, event_id: str) -> set[str]:
    rows = session.exec(select(Membership.user_id).where(Membership.event_id == event_id)).all()
    return set(rows)


def _currency(session: Session, event_id: str) -> str:
    event = session.get(Event, event_id)
    if event is None:  # pragma: no cover - impossible: callers checked membership
        raise LookupError(f"Event {event_id} is missing")
    return event.currency


def _parse_exclusions(
    session: Session, event_id: str, exclusions: list[list[str]]
) -> set[tuple[str, str]]:
    members = _member_ids(session, event_id)
    parsed: set[tuple[str, str]] = set()
    for pair in exclusions:
        if len(pair) != 2 or pair[0] == pair[1]:
            raise InvalidInput(
                "Each exclusion must be two different user ids, e.g. ['usr_a', 'usr_b']."
            )
        for user_id in pair:
            if user_id not in members:
                raise InvalidInput(
                    f"'{user_id}' isn't in this event. Use list_guests for user ids."
                )
        a, b = sorted(pair)
        parsed.add((a, b))
    return parsed


# --- services --------------------------------------------------------------------


def santa_setup(
    session: Session,
    actor_id: str,
    event_id: str,
    *,
    budget: AmountInput | None = None,
    exclusions: list[list[str]] | None = None,
) -> SantaStatus:
    """Turn Secret Santa on for the event, or change its settings (host only).

    First time: every current member takes part (they can opt out).
    budget: suggested amount per gift, in the event's currency; None = leave as is.
    exclusions: pairs of user ids who mustn't draw each other; a list REPLACES the
    current ones. Exclusions can't change after the draw (reset first).
    """
    require_host(session, event_id, actor_id)
    config = session.get(SantaConfig, event_id)
    if config is None:
        config = SantaConfig(event_id=event_id)
        session.add(config)
        session.flush()
        for user_id in sorted(_member_ids(session, event_id)):
            session.add(SantaParticipant(event_id=event_id, user_id=user_id))
    _lock(session, config)

    if budget is not None:
        config.budget_minor = parse_amount(budget, allow_zero=True)
    if exclusions is not None:
        if config.drawn_at is not None:
            raise Conflict(
                "The draw already happened. Reset it (santa_reset) before changing exclusions."
            )
        parsed = _parse_exclusions(session, event_id, exclusions)
        session.connection().execute(
            delete(SantaExclusion).where(col(SantaExclusion.event_id) == event_id)
        )
        for a, b in sorted(parsed):
            session.add(SantaExclusion(event_id=event_id, user_a=a, user_b=b))
    session.add(config)
    session.flush()
    return santa_status(session, actor_id, event_id)


def santa_status(session: Session, actor_id: str, event_id: str) -> SantaStatus:
    """Is Santa on, has the draw happened, how many take part, am I in. Never pairs."""
    require_member(session, event_id, actor_id)
    currency = _currency(session, event_id)
    config = session.get(SantaConfig, event_id)
    if config is None:
        return SantaStatus(False, False, 0, False, None, currency, None)
    me = _participant(session, event_id, actor_id)
    return SantaStatus(
        set_up=True,
        drawn=config.drawn_at is not None,
        participants=len(_active_ids(session, event_id)),
        i_take_part=bool(me and me.active),
        budget_minor=config.budget_minor,
        currency=currency,
        my_wishlist=me.wishlist if me else None,
    )


def set_taking_part(
    session: Session,
    actor_id: str,
    event_id: str,
    take_part: bool,
    *,
    rng: random.Random | None = None,
) -> SantaStatus:
    """Opt out of (or back into) Secret Santa. Repeating is harmless.

    After the draw the circle is repaired (only one or a few targets change). If no
    repair respects the exclusions, the change is refused and the host must redraw.
    """
    require_member(session, event_id, actor_id)
    config = _require_config(session, event_id)
    _lock(session, config)
    me = _participant(session, event_id, actor_id)
    if me is None:  # pragma: no cover - setup/join always create the row
        me = SantaParticipant(event_id=event_id, user_id=actor_id, active=False)
    if me.active == take_part:
        return santa_status(session, actor_id, event_id)

    if config.drawn_at is not None:
        pairs = _pairs(session, event_id)
        exclusions = _exclusions(session, event_id)
        try:
            if take_part:
                repaired = insert_into_circle(pairs, actor_id, exclusions, rng or _secure_rng)
            else:
                repaired = remove_from_circle(pairs, actor_id, exclusions, rng or _secure_rng)
        except NoValidAssignment as error:
            raise Conflict(f"{error} Ask the host.") from None
        _save_pairs(session, event_id, repaired)

    me.active = take_part
    session.add(me)
    session.flush()
    return santa_status(session, actor_id, event_id)


def set_wishlist(session: Session, actor_id: str, event_id: str, text: str | None) -> SantaStatus:
    """Set or clear ("" / None) MY wishlist. Optional; only my Santa will ever see it."""
    require_member(session, event_id, actor_id)
    _require_config(session, event_id)
    me = _participant(session, event_id, actor_id)
    if me is None:  # pragma: no cover - setup/join always create the row
        me = SantaParticipant(event_id=event_id, user_id=actor_id, active=False)
    me.wishlist = clean_optional_text(text, "Wishlist", WISHLIST_MAX)
    session.add(me)
    session.flush()
    return santa_status(session, actor_id, event_id)


def santa_draw(
    session: Session, actor_id: str, event_id: str, *, rng: random.Random | None = None
) -> SantaStatus:
    """Draw the circle (host only). The host learns only THAT it's drawn - no pairs."""
    require_host(session, event_id, actor_id)
    config = _require_config(session, event_id)
    _lock(session, config)
    if config.drawn_at is not None:
        raise Conflict(
            "The draw already happened. To draw again, use santa_reset with confirm=true."
        )
    try:
        pairs = draw_circle(
            _active_ids(session, event_id), _exclusions(session, event_id), rng or _secure_rng
        )
    except NoValidAssignment as error:
        raise Conflict(str(error)) from None
    _save_pairs(session, event_id, pairs)
    config.drawn_at = utcnow()
    session.add(config)
    session.flush()
    return santa_status(session, actor_id, event_id)


def santa_reset(session: Session, actor_id: str, event_id: str, *, confirm: bool) -> SantaStatus:
    """Undo the draw (host only): everyone's target is cleared. Needs confirm=True."""
    require_host(session, event_id, actor_id)
    config = _require_config(session, event_id)
    if not confirm:
        raise InvalidInput(
            "This clears everyone's Secret Santa target. Call again with confirm=true if intended."
        )
    _lock(session, config)
    _save_pairs(session, event_id, {})
    config.drawn_at = None
    session.add(config)
    session.flush()
    return santa_status(session, actor_id, event_id)


def my_santa_target(session: Session, actor_id: str, event_id: str) -> SantaTarget:
    """Who I give a gift to, and their wishlist. The only way a pair is ever revealed."""
    require_member(session, event_id, actor_id)
    config = _require_config(session, event_id)
    if config.drawn_at is None:
        raise Conflict("The Secret Santa draw hasn't happened yet.")
    pair = session.get(SantaPair, {"event_id": event_id, "giver_id": actor_id})
    if pair is None:
        raise Conflict("You're not taking part in this Secret Santa.")
    receiver = session.get(User, pair.receiver_id)
    entry = _participant(session, event_id, pair.receiver_id)
    return SantaTarget(
        receiver_id=pair.receiver_id,
        receiver_name=receiver.display_name if receiver else pair.receiver_id,
        wishlist=entry.wishlist if entry else None,
        budget_minor=config.budget_minor,
        currency=_currency(session, event_id),
    )


# --- hooks: membership changes ------------------------------------------------------


def on_member_joined(session: Session, event_id: str, user_id: str) -> bool:
    """A new member joined. If Santa is on, they take part (decided: in by default).
    After the draw they're slotted into the circle. Returns False if that wasn't
    possible (exclusions): then they're simply not in this round."""
    config = session.get(SantaConfig, event_id)
    if config is None:
        return True
    _lock(session, config)
    me = _participant(session, event_id, user_id) or SantaParticipant(
        event_id=event_id, user_id=user_id
    )
    me.active = True
    if config.drawn_at is not None:
        pairs = _pairs(session, event_id)
        try:
            repaired = insert_into_circle(
                pairs, user_id, _exclusions(session, event_id), _secure_rng
            )
        except NoValidAssignment:  # pragma: no cover - a newcomer has no exclusions yet, so a slot
            # always exists today; kept so future rules (e.g. auto-exclusions) can't break joining
            me.active = False
            session.add(me)
            session.flush()
            return False
        _save_pairs(session, event_id, repaired)
    session.add(me)
    session.flush()
    return True


def on_member_removed(session: Session, event_id: str, user_id: str) -> bool:
    """A member was removed. Repair the circle around them and forget their Santa data.
    Returns False if no repair was possible: the draw is cleared and the host must
    redraw (nobody is left with a target who's gone)."""
    config = session.get(SantaConfig, event_id)
    if config is None:
        return True
    _lock(session, config)
    repaired_ok = True
    pairs = _pairs(session, event_id)
    if config.drawn_at is not None and user_id in pairs:
        try:
            _save_pairs(
                session,
                event_id,
                remove_from_circle(pairs, user_id, _exclusions(session, event_id), _secure_rng),
            )
        except NoValidAssignment:
            _save_pairs(session, event_id, {})
            config.drawn_at = None
            session.add(config)
            repaired_ok = False
    session.connection().execute(
        delete(SantaExclusion).where(
            col(SantaExclusion.event_id) == event_id,
            or_(col(SantaExclusion.user_a) == user_id, col(SantaExclusion.user_b) == user_id),
        )
    )
    me = _participant(session, event_id, user_id)
    if me is not None:
        session.delete(me)
    session.flush()
    return repaired_ok

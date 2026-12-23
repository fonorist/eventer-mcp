"""Secret Santa: optional per event, one circle, private pairs.

Rules (decided with George - see the brief):
- OPTIONAL: nothing exists until the host runs santa_setup.
- Everyone in the event takes part unless they opt out. Only opt-outs (and wishlists)
  are stored: "taking part" = members minus opt-outs, so there is no second list of
  people to keep in step with the members.
- The draw is one big circle; exclusions (e.g. couples) are respected both ways.
- After the draw (decided 2026-12-01):
  * someone leaving (opt out / removed) -> a FRESH circle for everyone taking part.
    A fresh circle depends only on who takes part, never on the old pairs, so nobody
    can work anything out from how their target changed. If no circle is possible,
    the draw is cleared and the host fixes exclusions and draws again.
  * someone joining (or opting back in) -> waits for the NEXT draw: a host reset +
    draw, or a fresh circle drawn because someone left (that includes them).
- Small groups: if someone could work out another person's pair from their own target
  (3 people; 4 with a couple excluded; ...), the draw still happens; status says so
  (`easy_to_guess`, exact for up to 7 people, not checked above) and the host is warned.
- Wishlists are optional and visible ONLY to that person's Santa.

PRIVACY - the one rule that is never cut: a pair (giver -> receiver) is returned only
to that giver, about their own receiver. Never to the receiver, other members or the
host - not in results, not in summaries, not in error messages.

Every change takes the Santa lock first (UPDATE santa_config.updated_at), then reads
- same "lock, then read" rule as items.
"""

import random
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from sqlalchemy import delete, inspect, or_, update
from sqlmodel import Session, col, select

from eventer_mcp.algorithms.santa import NoValidAssignment, Pairs, draw_circle, easy_to_guess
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
from eventer_mcp.services._perms import require_host, require_member, require_member_locked
from eventer_mcp.services._validate import clean_optional_text

NOT_SET_UP = "Secret Santa isn't set up for this event. The host can start it with santa_setup."

# Unpredictable draws in production (OS randomness). Tests pass a seeded rng, or
# monkeypatch this for draws they can't pass one to (e.g. after remove_guest).
_secure_rng: random.Random = random.SystemRandom()

# What a change after the draw did to the circle. Depends only on who takes part and
# the exclusions - never on the pairs - so it's safe to tell everyone.
Redraw = Literal["redrawn", "cleared"]


@dataclass(frozen=True)
class SantaStatus:
    """What any member may know. Deliberately has NO pair information."""

    set_up: bool
    drawn: bool
    drawn_at: datetime | None  # changes when a fresh circle is drawn
    participants: int  # in the current round if drawn, else who'd be drawn now
    i_take_part: bool  # in the current round if drawn, else not opted out
    waiting: int  # taking part but not in the current round (joined / opted in later)
    i_am_waiting: bool  # I'm one of them: in from the next draw
    easy_to_guess: bool  # small group: people can work out the circle from their target
    budget_minor: int | None
    currency: str
    my_wishlist: str | None  # the caller's own wishlist (never anyone else's)
    redraw: Redraw | None = None  # set when THIS call redrew or cleared the circle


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


def _entry(session: Session, event_id: str, user_id: str) -> SantaParticipant:
    """The person's opt-out/wishlist row; a missing row means 'taking part, no wishlist'."""
    found = session.get(SantaParticipant, {"event_id": event_id, "user_id": user_id})
    return found or SantaParticipant(event_id=event_id, user_id=user_id)


def _store(session: Session, entry: SantaParticipant) -> None:
    """Save the row only while it says something (opted out or has a wishlist);
    otherwise remove it - no row = taking part, no wishlist."""
    if not entry.active or entry.wishlist is not None:
        session.add(entry)
    elif inspect(entry).persistent:
        session.delete(entry)
    session.flush()


def _taking_part(session: Session, event_id: str, *, leaving: str | None = None) -> list[str]:
    """Members minus opt-outs (minus `leaving`), sorted: same seed -> same draw."""
    members = session.exec(select(Membership.user_id).where(Membership.event_id == event_id)).all()
    opted_out = set(
        session.exec(
            select(SantaParticipant.user_id).where(
                SantaParticipant.event_id == event_id, col(SantaParticipant.active).is_(False)
            )
        ).all()
    )
    return sorted(m for m in members if m not in opted_out and m != leaving)


def _currency(session: Session, event_id: str) -> str:
    event = session.get(Event, event_id)
    if event is None:  # pragma: no cover - impossible: callers checked membership
        raise LookupError(f"Event {event_id} is missing")
    return event.currency


def _draw(session: Session, config: SantaConfig, people: list[str], rng: random.Random) -> None:
    """Draw a fresh circle over `people` and save it (raises NoValidAssignment)."""
    pairs = draw_circle(people, _exclusions(session, config.event_id), rng)
    _save_pairs(session, config.event_id, pairs)
    config.drawn_at = utcnow()
    session.add(config)
    session.flush()


def _redraw(session: Session, config: SantaConfig, people: list[str], rng: random.Random) -> Redraw:
    """After someone left: fresh circle, or clear the draw if none is possible."""
    try:
        _draw(session, config, people, rng)
    except NoValidAssignment:
        _save_pairs(session, config.event_id, {})
        config.drawn_at = None
        session.add(config)
        session.flush()
        return "cleared"
    return "redrawn"


def _parse_exclusions(
    session: Session, event_id: str, exclusions: list[list[str]]
) -> set[tuple[str, str]]:
    members = set(
        session.exec(select(Membership.user_id).where(Membership.event_id == event_id)).all()
    )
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

    Everyone in the event takes part unless they opt out.
    budget: suggested amount per gift, in the event's currency; None = leave as is,
    "" = no budget. exclusions: pairs of user ids who mustn't draw each other; a list
    REPLACES the current ones. Exclusions can't change after the draw (reset first).
    """
    require_host(session, event_id, actor_id)
    config = session.get(SantaConfig, event_id)
    if config is None:
        config = SantaConfig(event_id=event_id)
        session.add(config)
        session.flush()
    _lock(session, config)

    if budget == "":
        config.budget_minor = None
    elif budget is not None:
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


def santa_status(
    session: Session, actor_id: str, event_id: str, *, redraw: Redraw | None = None
) -> SantaStatus:
    """Is Santa on, has the draw happened, how many take part, am I in. Never pairs.

    (Counting the current round reads the pairs, but only their NUMBER and whether the
    caller is a giver - both things the caller may know.)
    """
    require_member(session, event_id, actor_id)
    currency = _currency(session, event_id)
    config = session.get(SantaConfig, event_id)
    if config is None:
        return SantaStatus(False, False, None, 0, False, 0, False, False, None, currency, None)
    me = _entry(session, event_id, actor_id)
    taking_part = _taking_part(session, event_id)
    if config.drawn_at is not None:
        in_round = set(_pairs(session, event_id))
        participants, i_take_part = len(in_round), actor_id in in_round
        waiting = [p for p in taking_part if p not in in_round]
        guessable = easy_to_guess(in_round, _exclusions(session, event_id))
    else:
        participants, i_take_part, waiting = len(taking_part), me.active, []
        guessable = easy_to_guess(taking_part, _exclusions(session, event_id))
    return SantaStatus(
        set_up=True,
        drawn=config.drawn_at is not None,
        drawn_at=config.drawn_at,
        participants=participants,
        i_take_part=i_take_part,
        waiting=len(waiting),
        i_am_waiting=actor_id in waiting,
        easy_to_guess=guessable,
        budget_minor=config.budget_minor,
        currency=currency,
        my_wishlist=me.wishlist,
        redraw=redraw,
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

    Before the draw: just changes whether you'll be drawn.
    After the draw: opting out always works and, if you were in the round, gives
    everyone taking part a fresh circle (or clears the draw if none is possible).
    Opting back in is saved and you're in from the NEXT draw (status: i_am_waiting).
    """
    require_member(session, event_id, actor_id)
    config = _require_config(session, event_id)
    _lock(session, config)
    # Still a member? Re-checked under the lock: a removal in progress holds the Santa
    # lock, and once it commits my row must not be written back (it deleted it).
    require_member_locked(session, event_id, actor_id)
    me = _entry(session, event_id, actor_id)
    was_in_round = config.drawn_at is not None and actor_id in _pairs(session, event_id)
    me.active = take_part
    _store(session, me)

    redraw: Redraw | None = None
    if was_in_round and not take_part:
        redraw = _redraw(session, config, _taking_part(session, event_id), rng or _secure_rng)
    return santa_status(session, actor_id, event_id, redraw=redraw)


def set_wishlist(session: Session, actor_id: str, event_id: str, text: str | None) -> SantaStatus:
    """Set or clear ("" / None) MY wishlist. Optional; only my Santa will ever see it.
    Doesn't change whether I take part."""
    require_member(session, event_id, actor_id)
    config = _require_config(session, event_id)
    _lock(session, config)
    require_member_locked(session, event_id, actor_id)  # see set_taking_part
    me = _entry(session, event_id, actor_id)
    me.wishlist = clean_optional_text(text, "Wishlist", WISHLIST_MAX)
    _store(session, me)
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
        _draw(session, config, _taking_part(session, event_id), rng or _secure_rng)
    except NoValidAssignment as error:
        raise Conflict(str(error)) from None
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
        raise Conflict(
            "The Secret Santa draw hasn't happened yet. The host draws with santa_draw once "
            "everyone has joined."
        )
    pair = session.get(SantaPair, {"event_id": event_id, "giver_id": actor_id})
    if pair is None:
        if not _entry(session, event_id, actor_id).active:
            raise Conflict(
                "You're not taking part in this Secret Santa (you opted out). "
                "Opt back in with set_santa_participation(take_part=true)."
            )
        raise Conflict(
            "You're not in this round (you joined or opted in after the draw). You'll be in "
            "the next draw - when the host resets and draws again, or when a fresh circle is "
            "drawn because someone left."
        )
    receiver = session.get(User, pair.receiver_id)
    return SantaTarget(
        receiver_id=pair.receiver_id,
        receiver_name=receiver.display_name if receiver else pair.receiver_id,
        wishlist=_entry(session, event_id, pair.receiver_id).wishlist,
        budget_minor=config.budget_minor,
        currency=_currency(session, event_id),
    )


# --- hook: a member is removed ---------------------------------------------------------


def on_member_removed(session: Session, event_id: str, user_id: str) -> Redraw | None:
    """Called when someone stops being in the event (guests._drop_member: remove_guest,
    leave_event, leave_all) BEFORE the membership row is deleted.

    Forgets the person's Santa data (opt-out/wishlist row, exclusions). If they were in
    the current round, everyone else taking part gets a fresh circle (or the draw is
    cleared if none is possible). Returns what happened to the circle, if anything.
    """
    config = session.get(SantaConfig, event_id)
    if config is None:
        return None
    _lock(session, config)
    in_round = config.drawn_at is not None and user_id in _pairs(session, event_id)
    session.connection().execute(
        delete(SantaExclusion).where(
            col(SantaExclusion.event_id) == event_id,
            or_(col(SantaExclusion.user_a) == user_id, col(SantaExclusion.user_b) == user_id),
        )
    )
    entry = session.get(SantaParticipant, {"event_id": event_id, "user_id": user_id})
    if entry is not None:
        session.delete(entry)
    session.flush()
    if not in_round:
        return None
    return _redraw(session, config, _taking_part(session, event_id, leaving=user_id), _secure_rng)

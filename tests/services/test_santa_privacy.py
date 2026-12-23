"""PRIVACY (never cut): a Secret Santa pair is visible ONLY to its giver.

How we prove it, without guessing where a leak could hide:
1. Draw circle A, and record everything every person can see - every read service,
   plus the error messages of calls that fail - as that person, host included.
2. Reset and draw a DIFFERENT circle B, and record everything again.
3. The two recordings must be identical. If any output depended on the pairs, it
   would change when the pairs change - that would be a leak.
The one allowed exception, my_santa_target, is checked separately: it must show the
caller's own receiver and nothing else.

When a new read service or tool is added, add it to `everything_visible_to` below.

Review 2026-12-01 found a gap the comparison above can't see: what someone learns from
how THEIR OWN target changes. Small repairs ("Dana now gives to Alex's old person")
let them work out a pair. So changes after the draw now draw a fresh circle, and the
tests at the bottom prove the new circle doesn't depend on the old one at all.
"""

import random
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest
from sqlmodel import Session

from eventer_mcp.errors import Conflict
from eventer_mcp.services import santa
from eventer_mcp.services.events import list_my_events
from eventer_mcp.services.guests import leave_event, list_guests, remove_guest
from eventer_mcp.services.items import add_item, claim_item
from eventer_mcp.services.overview import (
    EventOverview,
    EventSummary,
    event_summary,
    get_overview,
)
from eventer_mcp.services.shopping import shopping_list

from .helpers import AddGuest, NewEvent, NewUser, Party
from .test_santa import pairs_of

PEOPLE = ("george", "dana", "alex", "maya")


def outcome(call: Callable[[], Any]) -> str:
    """The result, or the error a person would see, as text."""
    try:
        return repr(call())
    except Exception as error:  # noqa: BLE001 - errors are output too: they must not leak
        return f"{type(error).__name__}: {error}"


def _without_draw_time(seen: EventOverview) -> EventOverview:
    """drawn_at = WHEN the draw happened: public, and naturally differs between draws."""
    return replace(seen, santa=replace(seen.santa, drawn_at=None))


def _summary_without_draw_time(seen: EventSummary) -> EventSummary:
    return replace(seen, overview=_without_draw_time(seen.overview))


def everything_visible_to(session: Session, user: str, event: str) -> dict[str, str]:
    """Every read (and every refused change) this person can try, except my_santa_target."""
    return {
        "list_my_events": outcome(lambda: list_my_events(session, user)),
        "overview": outcome(lambda: _without_draw_time(get_overview(session, user, event))),
        "summary": outcome(lambda: _summary_without_draw_time(event_summary(session, user, event))),
        "list_guests": outcome(lambda: list_guests(session, user, event)),
        "shopping_assignee": outcome(lambda: shopping_list(session, user, event)),
        "shopping_category": outcome(
            lambda: shopping_list(session, user, event, group_by="category")
        ),
        # drawn_at = WHEN the draw happened: public, and naturally differs between draws
        "santa_status": outcome(
            lambda: replace(santa.santa_status(session, user, event), drawn_at=None)
        ),
        # refused changes - their error messages are checked too
        "draw_again": outcome(lambda: santa.santa_draw(session, user, event)),
        "reset_unconfirmed": outcome(
            lambda: santa.santa_reset(session, user, event, confirm=False)
        ),
        "setup_exclusions": outcome(lambda: santa.santa_setup(session, user, event, exclusions=[])),
    }


def record(session: Session, four: Party) -> dict[str, dict[str, str]]:
    return {name: everything_visible_to(session, four[name], four["event"]) for name in PEOPLE}


def test_nobody_but_the_giver_can_learn_a_pair(
    session: Session, party: Party, new_user: NewUser, add_guest: AddGuest
) -> None:
    # Arrange - 4 people, George and Dana excluded: exactly two circles are possible
    #   G->A->D->M->G  and  G->M->D->A->G
    maya = new_user("Maya")
    add_guest(party["event"], maya)
    four = {**party, "maya": maya}
    event = four["event"]
    item = add_item(session, four["dana"], event, name="Wine", quantity=2).view.item.id
    claim_item(session, four["alex"], item, quantity=1)
    santa.santa_setup(
        session, four["george"], event, budget="100", exclusions=[[four["george"], four["dana"]]]
    )
    for name in PEOPLE:
        santa.set_wishlist(session, four[name], event, f"{name}'s wishes")
    santa.santa_draw(session, four["george"], event, rng=random.Random(1))
    circle_a = pairs_of(session, event)
    seen_a = record(session, four)
    targets_a = {name: santa.my_santa_target(session, four[name], event) for name in PEOPLE}

    # Act - redraw with seeds until the circle really is different
    seed = 2
    while True:
        santa.santa_reset(session, four["george"], event, confirm=True)
        santa.santa_draw(session, four["george"], event, rng=random.Random(seed))
        if pairs_of(session, event) != circle_a:
            break
        seed += 1
    circle_b = pairs_of(session, event)
    seen_b = record(session, four)
    targets_b = {name: santa.my_santa_target(session, four[name], event) for name in PEOPLE}

    # Assert - nothing anyone sees depends on the pairs...
    assert seen_a == seen_b
    # ...except each giver's own target, which shows exactly their own receiver
    for name in PEOPLE:
        giver = four[name]
        assert (targets_a[name].receiver_id, targets_b[name].receiver_id) == (
            circle_a[giver],
            circle_b[giver],
        )


def test_my_target_reveals_only_my_receiver(session: Session, party: Party) -> None:
    # Arrange
    santa.santa_setup(session, party["george"], party["event"])
    santa.santa_draw(session, party["george"], party["event"], rng=random.Random(4))
    pairs = pairs_of(session, party["event"])
    names = {party["george"]: "George", party["dana"]: "Dana", party["alex"]: "Alex"}

    # Act
    shown = repr(santa.my_santa_target(session, party["dana"], party["event"]))

    # Assert - my receiver is there; nobody else's id or name is (I'm not mentioned either)
    others = [u for u in names if u not in (party["dana"], pairs[party["dana"]])]
    assert (pairs[party["dana"]] in shown, [u in shown or names[u] in shown for u in others]) == (
        True,
        [False],
    )


def test_guest_cannot_peek_by_drawing_or_resetting(session: Session, party: Party) -> None:
    # Arrange
    santa.santa_setup(session, party["george"], party["event"])
    santa.santa_draw(session, party["george"], party["event"], rng=random.Random(4))

    # Act
    draw = outcome(lambda: santa.santa_draw(session, party["dana"], party["event"]))
    reset = outcome(lambda: santa.santa_reset(session, party["dana"], party["event"], confirm=True))

    # Assert - refused, and the draw is untouched
    assert (
        draw.startswith("Forbidden"),
        reset.startswith("Forbidden"),
        santa.santa_status(session, party["george"], party["event"]).drawn,
    ) == (True, True, True)


def test_host_status_has_no_pairs(session: Session, party: Party) -> None:
    # Arrange
    santa.santa_setup(session, party["george"], party["event"])

    # Act
    status = santa.santa_draw(session, party["george"], party["event"], rng=random.Random(4))

    # Assert - the host learns only THAT the draw happened
    shown = repr(status)
    assert [party[n] in shown for n in ("george", "dana", "alex")] == [False, False, False]


def test_conflict_is_the_error_type_for_not_drawn(session: Session, party: Party) -> None:
    # Arrange
    santa.santa_setup(session, party["george"], party["event"])

    # Act
    shown = outcome(lambda: santa.my_santa_target(session, party["dana"], party["event"]))

    # Assert
    assert shown.startswith(Conflict.__name__)


# --- what you learn when YOUR target changes (review 2026-12-01) ------------------------


def _different_circle(session: Session, host: str, event: str, avoid: dict[str, str]) -> None:
    """Reset + draw until the circle differs from `avoid`."""
    for seed in range(100):
        santa.santa_reset(session, host, event, confirm=True)
        santa.santa_draw(session, host, event, rng=random.Random(seed))
        if pairs_of(session, event) != avoid:
            return
    raise AssertionError("couldn't get a different circle")  # pragma: no cover


def test_circle_after_an_opt_out_does_not_depend_on_the_old_circle(
    session: Session, party: Party, new_user: NewUser, add_guest: AddGuest
) -> None:
    """Same people + same randomness after Maya leaves -> same new circle, whatever
    the old circle was. So nobody can learn anything about the old (or new) pairs
    from how their target changed - and everything anyone sees afterwards is equal."""
    # Arrange - 5 people, so 4 remain after Maya leaves (several circles possible)
    for name in ("maya", "eli"):
        add_guest(party["event"], new_user(name.title()))
    people = {**party}
    for name in ("maya", "eli"):
        people[name] = next(
            u.user_id
            for u in list_guests(session, party["george"], party["event"])
            if u.display_name == name.title()
        )
    event, host = people["event"], people["george"]
    santa.santa_setup(session, host, event)
    santa.santa_draw(session, host, event, rng=random.Random(1))
    old_a = pairs_of(session, event)
    santa.set_taking_part(session, people["maya"], event, False, rng=random.Random(9))
    new_a = pairs_of(session, event)
    seen_a = {
        n: santa.santa_status(session, people[n], event) for n in ("george", "dana", "alex", "eli")
    }

    # Act - same story, different starting circle
    santa.santa_reset(session, host, event, confirm=True)
    santa.set_taking_part(session, people["maya"], event, True)
    _different_circle(session, host, event, avoid=old_a)
    santa.set_taking_part(session, people["maya"], event, False, rng=random.Random(9))
    new_b = pairs_of(session, event)
    seen_b = {
        n: santa.santa_status(session, people[n], event) for n in ("george", "dana", "alex", "eli")
    }

    # Assert - drawn_at differs (a later draw), everything else is identical
    def without_time(seen: dict[str, santa.SantaStatus]) -> dict[str, object]:
        return {n: replace(s, drawn_at=None) for n, s in seen.items()}

    assert (new_a, without_time(seen_a)) == (new_b, without_time(seen_b))


@pytest.mark.parametrize("how", ["removed", "left"])
def test_circle_after_a_removal_does_not_depend_on_the_old_circle(
    session: Session,
    new_user: NewUser,
    new_event: NewEvent,
    add_guest: AddGuest,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    """Two events with the same five people and different circles; the same person
    is removed from both (or leaves both, task 6.7), with the same randomness -> the
    same new circle."""
    # Arrange
    people = [new_user(n) for n in ("George", "Dana", "Alex", "Maya", "Eli")]
    events = [new_event(people[0]) for _ in range(2)]
    for event in events:
        for guest in people[1:]:
            add_guest(event, guest)
        santa.santa_setup(session, people[0], event)
    santa.santa_draw(session, people[0], events[0], rng=random.Random(1))
    _different_circle(session, people[0], events[1], avoid=pairs_of(session, events[0]))

    # Act
    new_circles = []
    for event in events:
        monkeypatch.setattr(santa, "_secure_rng", random.Random(9))
        if how == "removed":
            remove_guest(session, people[0], event, people[3])
        else:
            leave_event(session, people[3], event)
        new_circles.append(pairs_of(session, event))

    # Assert
    assert new_circles[0] == new_circles[1]

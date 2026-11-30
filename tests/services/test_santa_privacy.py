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
"""

import random
from collections.abc import Callable
from typing import Any

from sqlmodel import Session

from eventer_mcp.errors import Conflict
from eventer_mcp.services import santa
from eventer_mcp.services.events import get_event, list_my_events
from eventer_mcp.services.guests import list_guests
from eventer_mcp.services.items import add_item, claim_item
from eventer_mcp.services.shopping import shopping_list

from .helpers import AddGuest, NewUser, Party
from .test_santa import pairs_of

PEOPLE = ("george", "dana", "alex", "maya")


def outcome(call: Callable[[], Any]) -> str:
    """The result, or the error a person would see, as text."""
    try:
        return repr(call())
    except Exception as error:  # noqa: BLE001 - errors are output too: they must not leak
        return f"{type(error).__name__}: {error}"


def everything_visible_to(session: Session, user: str, event: str) -> dict[str, str]:
    """Every read (and every refused change) this person can try, except my_santa_target."""
    return {
        "list_my_events": outcome(lambda: list_my_events(session, user)),
        "get_event": outcome(lambda: get_event(session, user, event)),
        "list_guests": outcome(lambda: list_guests(session, user, event)),
        "shopping_assignee": outcome(lambda: shopping_list(session, user, event)),
        "shopping_category": outcome(
            lambda: shopping_list(session, user, event, group_by="category")
        ),
        "santa_status": outcome(lambda: santa.santa_status(session, user, event)),
        # refused changes - their error messages are checked too
        "draw_again": outcome(lambda: santa.santa_draw(session, user, event)),
        "reset_unconfirmed": outcome(
            lambda: santa.santa_reset(session, user, event, confirm=False)
        ),
        "setup_exclusions": outcome(lambda: santa.santa_setup(session, user, event, exclusions=[])),
    }


def failing_opt_outs(session: Session, four: Party) -> dict[str, str]:
    """Alex and Maya can't leave: with George-Dana excluded, no 3-person circle exists.
    This error comes from the repair code, which looks at the pairs - so check it."""
    return {
        name: outcome(
            lambda name=name: santa.set_taking_part(session, four[name], four["event"], False)
        )
        for name in ("alex", "maya")
    }


def record(session: Session, four: Party) -> dict[str, dict[str, str]]:
    seen = {name: everything_visible_to(session, four[name], four["event"]) for name in PEOPLE}
    seen["opt_out_errors"] = failing_opt_outs(session, four)
    return seen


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

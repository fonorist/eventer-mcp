"""Secret Santa services: setup, opting in/out, wishlists, draw, reset, repairs."""

import random

import pytest
from sqlmodel import Session, select

from eventer_mcp.errors import Conflict, Forbidden, InvalidInput, NotFound
from eventer_mcp.models import SantaPair
from eventer_mcp.services import invites, santa
from eventer_mcp.services.guests import remove_guest

from .helpers import AddGuest, NewUser, Party


def pairs_of(session: Session, event_id: str) -> dict[str, str]:
    """TEST-ONLY peek at the secret pairs (no service ever returns them)."""
    rows = session.exec(select(SantaPair).where(SantaPair.event_id == event_id)).all()
    return {p.giver_id: p.receiver_id for p in rows}


def is_one_circle(pairs: dict[str, str]) -> bool:
    if not pairs or set(pairs) != set(pairs.values()):
        return False
    start = current = next(iter(pairs))
    for _ in pairs:
        current = pairs[current]
    seen, node = set(), start
    while node not in seen:
        seen.add(node)
        node = pairs[node]
    return current == start and seen == set(pairs)


@pytest.fixture
def four(session: Session, party: Party, new_user: NewUser, add_guest: AddGuest) -> Party:
    """The party plus Maya: George (host), Dana, Alex, Maya."""
    maya = new_user("Maya")
    add_guest(party["event"], maya)
    return {**party, "maya": maya}


# --- optional per event --------------------------------------------------------------


def test_without_setup_there_is_no_santa(session: Session, party: Party) -> None:
    # Act
    status = santa.santa_status(session, party["dana"], party["event"])

    # Assert
    assert (status.set_up, status.drawn, status.participants) == (False, False, 0)


@pytest.mark.parametrize(
    "call", ["my_santa_target", "set_taking_part", "set_wishlist", "santa_draw"]
)
def test_santa_tools_say_it_is_not_set_up(session: Session, party: Party, call: str) -> None:
    # Arrange
    user = party["george"]
    args = {"set_taking_part": (True,), "set_wishlist": ("books",)}.get(call, ())

    # Act + Assert
    with pytest.raises(Conflict, match="isn't set up"):
        getattr(santa, call)(session, user, party["event"], *args)


# --- setup --------------------------------------------------------------------------


def test_setup_puts_everyone_in_with_a_budget(session: Session, four: Party) -> None:
    # Act
    status = santa.santa_setup(session, four["george"], four["event"], budget="100")

    # Assert
    assert (status.set_up, status.participants, status.budget_minor, status.currency) == (
        True,
        4,
        10000,
        "ILS",
    )


def test_only_the_host_sets_up(session: Session, four: Party) -> None:
    # Act + Assert
    with pytest.raises(Forbidden):
        santa.santa_setup(session, four["dana"], four["event"])


@pytest.mark.parametrize(
    ("pair", "message"),
    [
        (["usr_x", "usr_y"], "isn't in this event"),
        (["same", "same"], "two different"),
        (["one"], "two different"),
    ],
)
def test_bad_exclusions_are_refused(
    session: Session, four: Party, pair: list[str], message: str
) -> None:
    # Arrange - make the invalid-member case use a real first id
    if message == "isn't in this event":
        pair = [four["dana"], "usr_nobody"]

    # Act + Assert
    with pytest.raises(InvalidInput, match=message):
        santa.santa_setup(session, four["george"], four["event"], exclusions=[pair])


# --- opting out / in, wishlists --------------------------------------------------------


def test_opting_out_and_back_in_before_the_draw(session: Session, four: Party) -> None:
    # Arrange
    santa.santa_setup(session, four["george"], four["event"])
    santa.set_taking_part(session, four["alex"], four["event"], False)

    # Act
    out = santa.santa_status(session, four["alex"], four["event"])
    back = santa.set_taking_part(session, four["alex"], four["event"], True)

    # Assert
    assert (out.i_take_part, out.participants, back.i_take_part, back.participants) == (
        False,
        3,
        True,
        4,
    )


def test_opting_out_twice_is_harmless(session: Session, four: Party) -> None:
    # Arrange
    santa.santa_setup(session, four["george"], four["event"])
    santa.set_taking_part(session, four["alex"], four["event"], False)

    # Act
    again = santa.set_taking_part(session, four["alex"], four["event"], False)

    # Assert
    assert (again.i_take_part, again.participants) == (False, 3)


def test_wishlist_is_optional_and_clearable(session: Session, four: Party) -> None:
    # Arrange
    santa.santa_setup(session, four["george"], four["event"])
    santa.set_wishlist(session, four["dana"], four["event"], "books, coffee")

    # Act
    cleared = santa.set_wishlist(session, four["dana"], four["event"], "")

    # Assert
    assert cleared.my_wishlist is None


# --- draw -------------------------------------------------------------------------


def test_draw_makes_one_circle_respecting_exclusions(session: Session, four: Party) -> None:
    # Arrange - Dana and Alex are a couple
    santa.santa_setup(
        session, four["george"], four["event"], exclusions=[[four["dana"], four["alex"]]]
    )

    # Act
    status = santa.santa_draw(session, four["george"], four["event"], rng=random.Random(7))

    # Assert
    pairs = pairs_of(session, four["event"])
    couple = {four["dana"], four["alex"]}
    assert (
        status.drawn,
        is_one_circle(pairs),
        any({g, r} == couple for g, r in pairs.items()),
    ) == (
        True,
        True,
        False,
    )


def test_opted_out_people_are_not_drawn(session: Session, four: Party) -> None:
    # Arrange
    santa.santa_setup(session, four["george"], four["event"])
    santa.set_taking_part(session, four["maya"], four["event"], False)

    # Act
    santa.santa_draw(session, four["george"], four["event"], rng=random.Random(1))

    # Assert
    pairs = pairs_of(session, four["event"])
    assert (four["maya"] in pairs, four["maya"] in pairs.values(), len(pairs)) == (False, False, 3)


def test_drawing_twice_is_refused(session: Session, four: Party) -> None:
    # Arrange
    santa.santa_setup(session, four["george"], four["event"])
    santa.santa_draw(session, four["george"], four["event"], rng=random.Random(1))

    # Act + Assert
    with pytest.raises(Conflict, match="santa_reset"):
        santa.santa_draw(session, four["george"], four["event"])


def test_impossible_draw_is_a_clear_conflict(session: Session, party: Party) -> None:
    # Arrange - 3 people, George excluded with both others
    santa.santa_setup(
        session,
        party["george"],
        party["event"],
        exclusions=[[party["george"], party["dana"]], [party["george"], party["alex"]]],
    )

    # Act + Assert
    with pytest.raises(Conflict, match="too many exclusions"):
        santa.santa_draw(session, party["george"], party["event"])


def test_exclusions_cannot_change_after_the_draw(session: Session, four: Party) -> None:
    # Arrange
    santa.santa_setup(session, four["george"], four["event"])
    santa.santa_draw(session, four["george"], four["event"], rng=random.Random(1))

    # Act + Assert
    with pytest.raises(Conflict, match="Reset it"):
        santa.santa_setup(
            session, four["george"], four["event"], exclusions=[[four["dana"], four["alex"]]]
        )


def test_budget_can_change_after_the_draw(session: Session, four: Party) -> None:
    # Arrange
    santa.santa_setup(session, four["george"], four["event"], budget="100")
    santa.santa_draw(session, four["george"], four["event"], rng=random.Random(1))

    # Act
    status = santa.santa_setup(session, four["george"], four["event"], budget="150")

    # Assert
    assert status.budget_minor == 15000


# --- my target ----------------------------------------------------------------------


def test_my_target_shows_name_wishlist_and_budget(session: Session, four: Party) -> None:
    # Arrange
    santa.santa_setup(session, four["george"], four["event"], budget="100")
    for user in ("george", "dana", "alex", "maya"):
        santa.set_wishlist(session, four[user], four["event"], f"{user}'s wishes")
    santa.santa_draw(session, four["george"], four["event"], rng=random.Random(3))
    receiver = pairs_of(session, four["event"])[four["dana"]]

    # Act
    target = santa.my_santa_target(session, four["dana"], four["event"])

    # Assert
    name = {v: k for k, v in four.items()}[receiver]
    assert (target.receiver_id, target.wishlist, target.budget_minor) == (
        receiver,
        f"{name}'s wishes",
        10000,
    )


def test_no_wishlist_means_surprise(session: Session, four: Party) -> None:
    # Arrange - nobody wrote a wishlist
    santa.santa_setup(session, four["george"], four["event"])
    santa.santa_draw(session, four["george"], four["event"], rng=random.Random(3))

    # Act
    target = santa.my_santa_target(session, four["dana"], four["event"])

    # Assert
    assert target.wishlist is None


def test_target_before_the_draw(session: Session, four: Party) -> None:
    # Arrange
    santa.santa_setup(session, four["george"], four["event"])

    # Act + Assert
    with pytest.raises(Conflict, match="hasn't happened yet"):
        santa.my_santa_target(session, four["dana"], four["event"])


def test_opted_out_person_has_no_target(session: Session, four: Party) -> None:
    # Arrange
    santa.santa_setup(session, four["george"], four["event"])
    santa.set_taking_part(session, four["maya"], four["event"], False)
    santa.santa_draw(session, four["george"], four["event"], rng=random.Random(1))

    # Act + Assert
    with pytest.raises(Conflict, match="not taking part"):
        santa.my_santa_target(session, four["maya"], four["event"])


def test_stranger_gets_not_found(session: Session, four: Party, new_user: NewUser) -> None:
    # Arrange
    stranger = new_user("Stranger")
    santa.santa_setup(session, four["george"], four["event"])

    # Act + Assert
    with pytest.raises(NotFound):
        santa.santa_status(session, stranger, four["event"])


# --- reset ------------------------------------------------------------------------


def test_reset_needs_confirmation(session: Session, four: Party) -> None:
    # Arrange
    santa.santa_setup(session, four["george"], four["event"])
    santa.santa_draw(session, four["george"], four["event"], rng=random.Random(1))

    # Act + Assert
    with pytest.raises(InvalidInput, match="confirm=true"):
        santa.santa_reset(session, four["george"], four["event"], confirm=False)


def test_reset_clears_the_draw(session: Session, four: Party) -> None:
    # Arrange
    santa.santa_setup(session, four["george"], four["event"])
    santa.santa_draw(session, four["george"], four["event"], rng=random.Random(1))

    # Act
    status = santa.santa_reset(session, four["george"], four["event"], confirm=True)

    # Assert
    assert (status.drawn, pairs_of(session, four["event"])) == (False, {})


# --- repairs after the draw ------------------------------------------------------------


def test_opting_out_after_the_draw_changes_only_one_target(session: Session, four: Party) -> None:
    # Arrange
    santa.santa_setup(session, four["george"], four["event"])
    santa.santa_draw(session, four["george"], four["event"], rng=random.Random(5))
    before = pairs_of(session, four["event"])

    # Act
    santa.set_taking_part(session, four["maya"], four["event"], False, rng=random.Random(0))

    # Assert - a 3-person circle; only Maya's giver has a new target
    after = pairs_of(session, four["event"])
    changed = {g for g in after if before[g] != after[g]}
    assert (is_one_circle(after), four["maya"] in after, len(changed)) == (True, False, 1)


def test_opting_in_after_the_draw_changes_only_one_target(session: Session, four: Party) -> None:
    # Arrange
    santa.santa_setup(session, four["george"], four["event"])
    santa.set_taking_part(session, four["maya"], four["event"], False)
    santa.santa_draw(session, four["george"], four["event"], rng=random.Random(5))
    before = pairs_of(session, four["event"])

    # Act
    santa.set_taking_part(session, four["maya"], four["event"], True, rng=random.Random(0))

    # Assert
    after = pairs_of(session, four["event"])
    changed = {g for g in before if before[g] != after[g]}
    assert (is_one_circle(after), four["maya"] in after, len(changed)) == (True, True, 1)


def test_new_guest_joining_after_the_draw_is_slotted_in(
    session: Session, four: Party, new_user: NewUser
) -> None:
    # Arrange
    santa.santa_setup(session, four["george"], four["event"])
    santa.santa_draw(session, four["george"], four["event"], rng=random.Random(5))
    code = invites.create_invite(session, four["george"], four["event"]).invite.code
    eli = new_user("Eli")

    # Act
    invites.join_event(session, eli, code)

    # Assert
    after = pairs_of(session, four["event"])
    assert (is_one_circle(after), eli in after, len(after)) == (True, True, 5)


def test_new_guest_before_the_draw_is_in_by_default(
    session: Session, four: Party, new_user: NewUser
) -> None:
    # Arrange
    santa.santa_setup(session, four["george"], four["event"])
    code = invites.create_invite(session, four["george"], four["event"]).invite.code
    eli = new_user("Eli")

    # Act
    invites.join_event(session, eli, code)

    # Assert
    assert santa.santa_status(session, eli, four["event"]).i_take_part is True


def test_removing_a_guest_after_the_draw_repairs_the_circle(session: Session, four: Party) -> None:
    # Arrange
    santa.santa_setup(session, four["george"], four["event"])
    santa.santa_draw(session, four["george"], four["event"], rng=random.Random(5))

    # Act
    remove_guest(session, four["george"], four["event"], four["maya"])

    # Assert
    after = pairs_of(session, four["event"])
    assert (is_one_circle(after), four["maya"] in after, four["maya"] in after.values()) == (
        True,
        False,
        False,
    )


def test_removal_that_cannot_be_repaired_clears_the_draw(session: Session, four: Party) -> None:
    # Arrange - George and Dana excluded: 4 people can circle (G->A->D->M->G),
    # but without Alex the remaining trio can't
    santa.santa_setup(
        session, four["george"], four["event"], exclusions=[[four["george"], four["dana"]]]
    )
    santa.santa_draw(session, four["george"], four["event"], rng=random.Random(5))

    # Act
    remove_guest(session, four["george"], four["event"], four["alex"])

    # Assert - nobody is left with a target who's gone; the host must redraw
    status = santa.santa_status(session, four["george"], four["event"])
    assert (status.drawn, pairs_of(session, four["event"])) == (False, {})


def test_opting_out_when_no_repair_exists_is_refused(session: Session, four: Party) -> None:
    # Arrange - same setup as above
    santa.santa_setup(
        session, four["george"], four["event"], exclusions=[[four["george"], four["dana"]]]
    )
    santa.santa_draw(session, four["george"], four["event"], rng=random.Random(5))

    # Act + Assert
    with pytest.raises(Conflict, match="Ask the host"):
        santa.set_taking_part(session, four["alex"], four["event"], False)

"""Secret Santa services: setup, opting in/out, wishlists, draw, reset, repairs."""

import contextlib
import random
import threading
from pathlib import Path

import pytest
from sqlmodel import Session, select

from eventer_mcp.db import init_db, make_engine, session_scope
from eventer_mcp.errors import Conflict, Forbidden, InvalidInput, NotFound
from eventer_mcp.models import Membership, Role, SantaExclusion, SantaPair, SantaParticipant
from eventer_mcp.services import invites, santa
from eventer_mcp.services.events import create_event
from eventer_mcp.services.guests import remove_guest
from eventer_mcp.services.users import create_user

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


# --- after the draw: leaving -> fresh circle; joining -> next round ----------------------


@pytest.fixture
def fixed_rng(monkeypatch: pytest.MonkeyPatch) -> None:
    """Redraws that can't be passed an rng (e.g. inside remove_guest) use a seed too."""
    monkeypatch.setattr(santa, "_secure_rng", random.Random(9))


def test_opting_out_after_the_draw_gives_everyone_left_a_fresh_circle(
    session: Session, four: Party
) -> None:
    # Arrange
    santa.santa_setup(session, four["george"], four["event"])
    santa.santa_draw(session, four["george"], four["event"], rng=random.Random(5))

    # Act
    status = santa.set_taking_part(
        session, four["maya"], four["event"], False, rng=random.Random(0)
    )

    # Assert
    after = pairs_of(session, four["event"])
    assert (status.redraw, status.drawn, is_one_circle(after), set(after)) == (
        "redrawn",
        True,
        True,
        {four["george"], four["dana"], four["alex"]},
    )


def test_opting_out_when_no_new_circle_is_possible_clears_the_draw(
    session: Session, four: Party
) -> None:
    # Arrange - George/Dana excluded: 4 people can circle, the trio without Alex can't
    santa.santa_setup(
        session, four["george"], four["event"], exclusions=[[four["george"], four["dana"]]]
    )
    santa.santa_draw(session, four["george"], four["event"], rng=random.Random(5))

    # Act - opting out always works, even then
    status = santa.set_taking_part(session, four["alex"], four["event"], False)

    # Assert
    assert (status.redraw, status.drawn, status.i_take_part, pairs_of(session, four["event"])) == (
        "cleared",
        False,
        False,
        {},
    )


def test_opting_back_in_after_the_draw_counts_from_the_next_draw(
    session: Session, four: Party
) -> None:
    """Review B: opt out -> draw -> opt back in -> reset -> draw: Maya is in again."""
    # Arrange
    santa.santa_setup(session, four["george"], four["event"])
    santa.set_taking_part(session, four["maya"], four["event"], False)
    santa.santa_draw(session, four["george"], four["event"], rng=random.Random(5))
    waiting = santa.set_taking_part(session, four["maya"], four["event"], True)
    santa.santa_reset(session, four["george"], four["event"], confirm=True)

    # Act
    santa.santa_draw(session, four["george"], four["event"], rng=random.Random(5))

    # Assert
    assert (waiting.i_take_part, waiting.i_am_waiting, waiting.waiting) == (False, True, 1)
    assert four["maya"] in pairs_of(session, four["event"])


def test_opting_in_when_already_in_the_round_is_harmless(session: Session, four: Party) -> None:
    # Arrange
    santa.santa_setup(session, four["george"], four["event"])
    santa.santa_draw(session, four["george"], four["event"], rng=random.Random(5))
    before = pairs_of(session, four["event"])

    # Act
    status = santa.set_taking_part(session, four["maya"], four["event"], True)

    # Assert - nothing redrawn
    assert (status.redraw, pairs_of(session, four["event"])) == (None, before)


def test_opted_out_person_opting_out_again_after_the_draw_changes_nothing(
    session: Session, four: Party
) -> None:
    # Arrange
    santa.santa_setup(session, four["george"], four["event"])
    santa.set_taking_part(session, four["maya"], four["event"], False)
    santa.santa_draw(session, four["george"], four["event"], rng=random.Random(5))
    before = pairs_of(session, four["event"])

    # Act
    status = santa.set_taking_part(session, four["maya"], four["event"], False)

    # Assert
    assert (status.redraw, pairs_of(session, four["event"])) == (None, before)


def test_new_guest_after_the_draw_waits_for_the_next_round(
    session: Session, four: Party, new_user: NewUser
) -> None:
    # Arrange
    santa.santa_setup(session, four["george"], four["event"])
    santa.santa_draw(session, four["george"], four["event"], rng=random.Random(5))
    before = pairs_of(session, four["event"])
    code = invites.create_invite(session, four["george"], four["event"]).invite.code
    eli = new_user("Eli")

    # Act
    invites.join_event(session, eli, code)

    # Assert - nobody's target changed; Eli and the host can see Eli is waiting
    mine = santa.santa_status(session, eli, four["event"])
    hosts = santa.santa_status(session, four["george"], four["event"])
    assert (pairs_of(session, four["event"]), mine.i_take_part, mine.i_am_waiting) == (
        before,
        False,
        True,
    )
    assert (hosts.participants, hosts.waiting, hosts.i_am_waiting) == (4, 1, False)
    with pytest.raises(Conflict, match="in the next draw"):
        santa.my_santa_target(session, eli, four["event"])


def test_fresh_circle_after_someone_leaves_includes_waiting_newcomers(
    session: Session, four: Party, new_user: NewUser
) -> None:
    """Review C: a fresh circle is the 'next draw' - people waiting are in it."""
    # Arrange
    santa.santa_setup(session, four["george"], four["event"])
    santa.santa_draw(session, four["george"], four["event"], rng=random.Random(5))
    code = invites.create_invite(session, four["george"], four["event"]).invite.code
    eli = new_user("Eli")
    invites.join_event(session, eli, code)

    # Act
    santa.set_taking_part(session, four["maya"], four["event"], False, rng=random.Random(0))

    # Assert
    status = santa.santa_status(session, eli, four["event"])
    assert (set(pairs_of(session, four["event"])), status.i_take_part, status.waiting) == (
        {four["george"], four["dana"], four["alex"], eli},
        True,
        0,
    )


def test_opting_in_before_the_draw_leaves_no_row(session: Session, four: Party) -> None:
    """Review E: rows exist only for opt-outs and wishlists."""
    # Arrange
    santa.santa_setup(session, four["george"], four["event"])
    santa.set_taking_part(session, four["dana"], four["event"], False)

    # Act
    santa.set_taking_part(session, four["dana"], four["event"], True)

    # Assert
    assert session.exec(select(SantaParticipant)).all() == []


def test_clearing_the_wishlist_of_someone_taking_part_leaves_no_row(
    session: Session, four: Party
) -> None:
    # Arrange
    santa.santa_setup(session, four["george"], four["event"])
    santa.set_wishlist(session, four["dana"], four["event"], "books")

    # Act
    santa.set_wishlist(session, four["dana"], four["event"], "")

    # Assert
    assert session.exec(select(SantaParticipant)).all() == []


def test_small_group_is_flagged_easy_to_guess(session: Session, party: Party) -> None:
    """Decided 2026-12-01: 3 people can always work out the circle - draw, but say so."""
    # Arrange
    santa.santa_setup(session, party["george"], party["event"])

    # Act
    status = santa.santa_draw(session, party["george"], party["event"], rng=random.Random(1))

    # Assert
    assert (status.drawn, status.easy_to_guess) == (True, True)


def test_five_people_are_not_easy_to_guess(
    session: Session, four: Party, new_user: NewUser, add_guest: AddGuest
) -> None:
    # Arrange
    add_guest(four["event"], new_user("Eli"))
    santa.santa_setup(session, four["george"], four["event"])

    # Act
    status = santa.santa_draw(session, four["george"], four["event"], rng=random.Random(1))

    # Assert
    assert status.easy_to_guess is False


def test_new_guest_is_in_the_next_draw(session: Session, four: Party, new_user: NewUser) -> None:
    # Arrange
    santa.santa_setup(session, four["george"], four["event"])
    santa.santa_draw(session, four["george"], four["event"], rng=random.Random(5))
    code = invites.create_invite(session, four["george"], four["event"]).invite.code
    eli = new_user("Eli")
    invites.join_event(session, eli, code)
    santa.santa_reset(session, four["george"], four["event"], confirm=True)

    # Act
    santa.santa_draw(session, four["george"], four["event"], rng=random.Random(5))

    # Assert
    assert eli in pairs_of(session, four["event"])


def test_member_added_without_any_hook_takes_part(
    session: Session, four: Party, new_user: NewUser, add_guest: AddGuest
) -> None:
    # Arrange - review #3: nothing to keep in step; a member is in unless opted out
    santa.santa_setup(session, four["george"], four["event"])
    eli = new_user("Eli")
    add_guest(four["event"], eli)  # plain membership row, no Santa code involved

    # Act
    status = santa.santa_status(session, eli, four["event"])

    # Assert
    assert (status.i_take_part, status.participants) == (True, 5)


def test_writing_a_wishlist_does_not_opt_you_out(session: Session, four: Party) -> None:
    # Arrange
    santa.santa_setup(session, four["george"], four["event"])

    # Act
    status = santa.set_wishlist(session, four["dana"], four["event"], "books")

    # Assert
    assert (status.i_take_part, status.participants) == (True, 4)


def test_removing_a_guest_after_the_draw_redraws_for_everyone_left(
    session: Session, four: Party, fixed_rng: None
) -> None:
    # Arrange
    santa.santa_setup(session, four["george"], four["event"])
    santa.santa_draw(session, four["george"], four["event"], rng=random.Random(5))

    # Act
    removal = remove_guest(session, four["george"], four["event"], four["maya"])

    # Assert
    after = pairs_of(session, four["event"])
    assert (
        removal.santa_redraw,
        is_one_circle(after),
        four["maya"] in after,
        four["maya"] in after.values(),
    ) == (
        "redrawn",
        True,
        False,
        False,
    )


def test_removal_without_a_possible_circle_clears_the_draw(session: Session, four: Party) -> None:
    # Arrange - George and Dana excluded: 4 people can circle (G->A->D->M->G),
    # but without Alex the remaining trio can't
    santa.santa_setup(
        session, four["george"], four["event"], exclusions=[[four["george"], four["dana"]]]
    )
    santa.santa_draw(session, four["george"], four["event"], rng=random.Random(5))

    # Act
    removal = remove_guest(session, four["george"], four["event"], four["alex"])

    # Assert - nobody is left with a target who's gone; the host must redraw
    status = santa.santa_status(session, four["george"], four["event"])
    assert (removal.santa_redraw, status.drawn, pairs_of(session, four["event"])) == (
        "cleared",
        False,
        {},
    )


def test_removing_someone_outside_the_round_changes_nothing(session: Session, four: Party) -> None:
    # Arrange - Maya opted out before the draw
    santa.santa_setup(session, four["george"], four["event"])
    santa.set_taking_part(session, four["maya"], four["event"], False)
    santa.santa_draw(session, four["george"], four["event"], rng=random.Random(5))
    before = pairs_of(session, four["event"])

    # Act
    removal = remove_guest(session, four["george"], four["event"], four["maya"])

    # Assert
    assert (removal.santa_redraw, pairs_of(session, four["event"])) == (None, before)


def test_removal_forgets_the_guests_exclusions(session: Session, four: Party) -> None:
    # Arrange - Alex and Maya excluded; Maya is removed before the draw
    santa.santa_setup(
        session, four["george"], four["event"], exclusions=[[four["alex"], four["maya"]]]
    )
    remove_guest(session, four["george"], four["event"], four["maya"])

    # Act
    rows = session.exec(select(SantaExclusion)).all()

    # Assert
    assert rows == []


def test_budget_can_be_removed(session: Session, four: Party) -> None:
    # Arrange
    santa.santa_setup(session, four["george"], four["event"], budget="100")

    # Act
    status = santa.santa_setup(session, four["george"], four["event"], budget="")

    # Assert
    assert status.budget_minor is None


def test_drawing_twice_at_the_same_moment_draws_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review #4: the host's draw arrives twice at once (e.g. a retry), on a real file DB.

    A barrier after the "already drawn?" check makes both calls pass that check IF the
    code reads before locking. With lock-then-read, the second call waits on the Santa
    lock, the barrier times out, and it then sees the draw and is refused.
    """
    # Arrange
    engine = make_engine(f"sqlite:///{(tmp_path / 'santa-race.db').as_posix()}")
    init_db(engine)
    with session_scope(engine) as s:
        george, dana, alex = (create_user(s, n).user.id for n in ("George", "Dana", "Alex"))
        event_id = create_event(s, george, title="Party", event_date="2026-12-31").id
        for guest in (dana, alex):
            s.add(Membership(event_id=event_id, user_id=guest, role=Role.GUEST))
        s.flush()
        santa.santa_setup(s, george, event_id)

    barrier = threading.Barrier(2, timeout=1)
    real_taking_part = santa._taking_part  # pyright: ignore[reportPrivateUsage]

    def read_then_wait(session: Session, event: str, **kwargs: str | None) -> list[str]:
        people = real_taking_part(session, event, **kwargs)
        with contextlib.suppress(threading.BrokenBarrierError):
            barrier.wait()  # both meet here only if neither is blocked by the lock
        return people

    monkeypatch.setattr(santa, "_taking_part", read_then_wait)
    results: list[str] = []

    def draw() -> None:
        try:
            with session_scope(engine) as s:
                santa.santa_draw(s, george, event_id)
            results.append("ok")
        except Conflict as error:
            results.append("already drawn" if "already happened" in str(error) else str(error))
        except Exception as error:  # noqa: BLE001 - anything else is the bug we look for
            results.append(type(error).__name__)

    threads = [threading.Thread(target=draw) for _ in range(2)]

    # Act
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)

    # Assert - one draw, one clear refusal, and a single valid circle
    with session_scope(engine) as s:
        pairs = pairs_of(s, event_id)
    assert (sorted(results), is_one_circle(pairs), len(pairs)) == (
        ["already drawn", "ok"],
        True,
        3,
    )

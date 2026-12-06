import contextlib
import threading
from pathlib import Path

import pytest
from sqlalchemy.exc import OperationalError
from sqlmodel import Session

from eventer_mcp.db import init_db, make_engine, session_scope
from eventer_mcp.errors import Conflict, Forbidden, InvalidInput, NotFound
from eventer_mcp.models import Membership, Role
from eventer_mcp.services import items
from eventer_mcp.services.events import create_event
from eventer_mcp.services.guests import remove_guest
from eventer_mcp.services.users import create_user

from .helpers import NewUser, Party


def wine(session: Session, party: Party, quantity: int = 2) -> str:
    added = items.add_item(
        session,
        party["george"],
        party["event"],
        name="Wine",
        quantity=quantity,
        unit="bottles",
        category="Drinks",
        est_cost="120",
    )
    return added.view.item.id


# --- add_item ---------------------------------------------------------------------


def test_add_item_cleans_and_stores_everything(session: Session, party: Party) -> None:
    # Act
    added = items.add_item(
        session,
        party["dana"],
        party["event"],
        name="  Greek  salad ",
        quantity=1,
        category="Food",
        est_cost="45.50",
    )

    # Assert - category lower-cased so "Food"/"food" group together
    item = added.view.item
    assert (item.name, item.quantity, item.category, item.est_cost_minor, item.created_by) == (
        "Greek salad",
        1,
        "food",
        4550,
        party["dana"],
    )


def test_same_name_is_reported_not_refused(session: Session, party: Party) -> None:
    # Arrange
    first = wine(session, party)

    # Act
    added = items.add_item(session, party["dana"], party["event"], name="WINE")

    # Assert - added anyway, with a hint about the existing one
    assert [i.id for i in added.same_name] == [first]


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"quantity": 0}, "between 1 and"),
        ({"quantity": 1001}, "between 1 and"),
        ({"name": " "}, "can't be empty"),
    ],
    ids=["zero", "too_many", "no_name"],
)
def test_add_item_rejects_bad_input(
    session: Session, party: Party, kwargs: dict[str, object], message: str
) -> None:
    # Arrange
    fields: dict[str, object] = {"name": "Chips", "quantity": 1, **kwargs}

    # Act + Assert
    with pytest.raises(InvalidInput, match=message):
        items.add_item(session, party["dana"], party["event"], **fields)  # type: ignore[arg-type]


def test_non_member_cannot_add_items(session: Session, party: Party, new_user: NewUser) -> None:
    # Arrange
    stranger = new_user("Stranger")

    # Act + Assert
    with pytest.raises(NotFound):
        items.add_item(session, stranger, party["event"], name="Chips")


# --- claim_item: claims SET your total --------------------------------------------


def test_partial_claims_by_two_people(session: Session, party: Party) -> None:
    # Arrange
    item_id = wine(session, party, quantity=3)
    items.claim_item(session, party["dana"], item_id, 1)

    # Act
    outcome = items.claim_item(session, party["alex"], item_id, 2)

    # Assert
    view = outcome.view
    claims = [(c.display_name, c.quantity) for c in view.claims]
    assert (view.claimed, view.remaining, view.status, outcome.my_quantity, claims) == (
        3,
        0,
        "claimed",
        2,
        [("Dana", 1), ("Alex", 2)],
    )


def test_claim_without_quantity_takes_everything_left(session: Session, party: Party) -> None:
    # Arrange
    item_id = wine(session, party, quantity=5)
    items.claim_item(session, party["dana"], item_id, 2)

    # Act
    outcome = items.claim_item(session, party["alex"], item_id)

    # Assert
    assert (outcome.my_quantity, outcome.view.remaining) == (3, 0)


def test_claiming_the_same_number_again_changes_nothing(session: Session, party: Party) -> None:
    # Arrange - e.g. a client retrying after a timeout
    item_id = wine(session, party, quantity=4)
    items.claim_item(session, party["dana"], item_id, 2)

    # Act
    outcome = items.claim_item(session, party["dana"], item_id, 2)

    # Assert - still 2, not 4
    assert [(c.display_name, c.quantity) for c in outcome.view.claims] == [("Dana", 2)]


def test_claiming_less_reduces_my_claim(session: Session, party: Party) -> None:
    # Arrange
    item_id = wine(session, party, quantity=4)
    items.claim_item(session, party["dana"], item_id, 3)

    # Act
    outcome = items.claim_item(session, party["dana"], item_id, 1)

    # Assert
    assert (outcome.my_quantity, outcome.view.remaining) == (1, 3)


def test_claiming_zero_drops_my_claim(session: Session, party: Party) -> None:
    # Arrange
    item_id = wine(session, party, quantity=2)
    items.claim_item(session, party["dana"], item_id, 2)

    # Act
    outcome = items.claim_item(session, party["dana"], item_id, 0)

    # Assert
    assert (outcome.my_quantity, outcome.view.claims, outcome.view.status) == (0, [], "open")


def test_without_quantity_i_also_take_what_is_left(session: Session, party: Party) -> None:
    # Arrange - I bring 1 of 3 already
    item_id = wine(session, party, quantity=3)
    items.claim_item(session, party["dana"], item_id, 1)

    # Act
    outcome = items.claim_item(session, party["dana"], item_id)

    # Assert - my total becomes everything (1 + the 2 left)
    assert outcome.my_quantity == 3


def test_cannot_claim_more_than_is_available(session: Session, party: Party) -> None:
    # Arrange
    item_id = wine(session, party, quantity=2)
    items.claim_item(session, party["dana"], item_id, 1)

    # Act + Assert
    with pytest.raises(Conflict, match="Only 1 of 'Wine' left"):
        items.claim_item(session, party["alex"], item_id, 2)


def test_fully_claimed_item_says_so(session: Session, party: Party) -> None:
    # Arrange
    item_id = wine(session, party, quantity=1)
    items.claim_item(session, party["dana"], item_id)

    # Act + Assert
    with pytest.raises(Conflict, match="already taken"):
        items.claim_item(session, party["alex"], item_id)


def test_claiming_a_number_when_nothing_is_left_says_nothing_left(
    session: Session, party: Party
) -> None:
    """Review M5 #11: not "Only 0 left... Claim 0 or fewer" - claiming 0 means "drop"."""
    # Arrange
    item_id = wine(session, party, quantity=1)
    items.claim_item(session, party["dana"], item_id)

    # Act + Assert
    with pytest.raises(Conflict, match=r"Nothing left to claim.*shopping_list\(only_open=true\)"):
        items.claim_item(session, party["alex"], item_id, 1)


def test_claiming_zero_when_nothing_is_left_is_harmless(session: Session, party: Party) -> None:
    # Arrange - Alex holds nothing; Dana took everything
    item_id = wine(session, party, quantity=1)
    items.claim_item(session, party["dana"], item_id)

    # Act
    outcome = items.claim_item(session, party["alex"], item_id, 0)

    # Assert - nothing changed: Alex brings none, Dana still everything
    assert (outcome.my_quantity, outcome.had_claim, outcome.view.status) == (0, False, "claimed")


@pytest.mark.parametrize("call", ["claim_item", "mark_item_done", "delete_item"])
def test_non_member_gets_not_found_for_an_item(
    session: Session, party: Party, new_user: NewUser, call: str
) -> None:
    # Arrange
    item_id = wine(session, party)
    stranger = new_user("Stranger")

    # Act + Assert - same message as a missing item
    with pytest.raises(NotFound, match="not found"):
        getattr(items, call)(session, stranger, item_id)


def test_last_unit_cannot_be_claimed_twice_at_the_same_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two threads claim the last bottle at the same moment, on a real database file.

    A barrier inside the 'count what's left' step makes both threads count at the
    same time IF the code counts before locking. With lock-then-count, the second
    thread waits on the lock, the barrier times out, and it then sees 0 left.
    """
    # Arrange
    engine = make_engine(f"sqlite:///{(tmp_path / 'race.db').as_posix()}")
    init_db(engine)
    with session_scope(engine) as s:
        george, dana, alex = (create_user(s, n).user.id for n in ("George", "Dana", "Alex"))
        event_id = create_event(s, george, title="Party", event_date="2026-12-31").id
        for guest in (dana, alex):
            s.add(Membership(event_id=event_id, user_id=guest, role=Role.GUEST))
        item_id = items.add_item(s, george, event_id, name="Wine", quantity=1).view.item.id

    barrier = threading.Barrier(2, timeout=1)
    real_count = items.claimed_total

    def count_then_wait(session: Session, item: str) -> int:
        total = real_count(session, item)
        # Both threads meet here - only possible if neither is blocked by the lock.
        with contextlib.suppress(threading.BrokenBarrierError):
            barrier.wait()
        return total

    monkeypatch.setattr(items, "claimed_total", count_then_wait)
    results: dict[str, str] = {}

    def claim(user_id: str) -> None:
        try:
            with session_scope(engine) as s:
                items.claim_item(s, user_id, item_id, 1)
            results[user_id] = "ok"
        except Conflict:
            results[user_id] = "conflict"
        except OperationalError:
            results[user_id] = "locked"

    threads = [threading.Thread(target=claim, args=(u,)) for u in (dana, alex)]

    # Act
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)

    # Assert - exactly one of them got the bottle, and only 1 is claimed in total
    with session_scope(engine) as s:
        total = real_count(s, item_id)
    assert (sorted(results.values()), total) == (["conflict", "ok"], 1)


# --- done / reopen ----------------------------------------------------------------


def test_claimer_marks_a_fully_claimed_item_done(session: Session, party: Party) -> None:
    # Arrange
    item_id = wine(session, party, quantity=2)
    items.claim_item(session, party["dana"], item_id, 1)
    items.claim_item(session, party["alex"], item_id, 1)

    # Act
    view = items.mark_item_done(session, party["dana"], item_id)

    # Assert
    assert (view.status, view.remaining) == ("done", 0)


@pytest.mark.parametrize("quantity", [None, 0], ids=["claim_more", "drop_claim"])
def test_done_item_is_frozen(session: Session, party: Party, quantity: int | None) -> None:
    # Arrange
    item_id = wine(session, party, quantity=1)
    items.claim_item(session, party["dana"], item_id)
    items.mark_item_done(session, party["dana"], item_id)

    # Act + Assert
    with pytest.raises(Conflict, match=r"already marked done\. The host can reopen it"):
        items.claim_item(session, party["dana"], item_id, quantity)


def test_claimer_cannot_close_a_partly_claimed_item(session: Session, party: Party) -> None:
    # Arrange - 2 of 3 still unclaimed
    item_id = wine(session, party, quantity=3)
    items.claim_item(session, party["dana"], item_id, 1)

    # Act + Assert
    with pytest.raises(Conflict, match="2 of 'Wine' still unclaimed. Ask the host"):
        items.mark_item_done(session, party["dana"], item_id)


def test_host_closing_a_partly_claimed_item_drops_the_rest(session: Session, party: Party) -> None:
    # Arrange - "we needed less"
    item_id = wine(session, party, quantity=3)
    items.claim_item(session, party["dana"], item_id, 1)

    # Act
    view = items.mark_item_done(session, party["george"], item_id)

    # Assert - quantity shrinks to what was claimed; Dana still brings 1
    assert (
        view.status,
        view.item.quantity,
        [(c.display_name, c.quantity) for c in view.claims],
    ) == (
        "done",
        1,
        [("Dana", 1)],
    )


def test_host_closing_an_unclaimed_item_brought_it_himself(session: Session, party: Party) -> None:
    # Arrange
    item_id = items.add_item(
        session, party["dana"], party["event"], name="Ice", quantity=2
    ).view.item.id

    # Act
    view = items.mark_item_done(session, party["george"], item_id)

    # Assert
    assert (view.status, [(c.display_name, c.quantity) for c in view.claims]) == (
        "done",
        [("George", 2)],
    )


def test_marking_done_twice_is_harmless(session: Session, party: Party) -> None:
    # Arrange
    item_id = wine(session, party, quantity=1)
    items.claim_item(session, party["dana"], item_id)
    first = items.mark_item_done(session, party["dana"], item_id)

    # Act
    second = items.mark_item_done(session, party["dana"], item_id)

    # Assert
    assert second.item.done_at == first.item.done_at


def test_guest_without_claim_cannot_mark_done(session: Session, party: Party) -> None:
    # Arrange
    item_id = wine(session, party)

    # Act + Assert
    with pytest.raises(Forbidden, match="Only someone bringing"):
        items.mark_item_done(session, party["alex"], item_id)


def test_host_reopens_a_done_item(session: Session, party: Party) -> None:
    # Arrange
    item_id = wine(session, party, quantity=1)
    items.claim_item(session, party["dana"], item_id)
    items.mark_item_done(session, party["dana"], item_id)

    # Act
    view = items.reopen_item(session, party["george"], item_id)

    # Assert - back to "claimed", and claims can change again
    assert (view.status, view.item.done_at) == ("claimed", None)


def test_guest_cannot_reopen(session: Session, party: Party) -> None:
    # Arrange
    item_id = wine(session, party, quantity=1)
    items.claim_item(session, party["dana"], item_id)
    items.mark_item_done(session, party["dana"], item_id)

    # Act + Assert
    with pytest.raises(Forbidden, match="Only the host can reopen"):
        items.reopen_item(session, party["dana"], item_id)


# --- delete -----------------------------------------------------------------------


def test_creator_deletes_item_and_its_claims(session: Session, party: Party) -> None:
    # Arrange
    item_id = items.add_item(session, party["dana"], party["event"], name="Chips").view.item.id
    items.claim_item(session, party["alex"], item_id)

    # Act
    name = items.delete_item(session, party["dana"], item_id)

    # Assert
    assert (name, items.claimed_total(session, item_id)) == ("Chips", 0)


def test_host_deletes_a_guests_item(session: Session, party: Party) -> None:
    # Arrange
    item_id = items.add_item(session, party["dana"], party["event"], name="Chips").view.item.id

    # Act
    name = items.delete_item(session, party["george"], item_id)

    # Assert
    assert name == "Chips"


def test_other_guest_cannot_delete(session: Session, party: Party) -> None:
    # Arrange
    item_id = items.add_item(session, party["dana"], party["event"], name="Chips").view.item.id

    # Act + Assert
    with pytest.raises(Forbidden, match="Only the person who added"):
        items.delete_item(session, party["alex"], item_id)


# --- removing a guest -------------------------------------------------------------


def test_removing_a_guest_reopens_their_open_claims(session: Session, party: Party) -> None:
    # Arrange
    item_id = wine(session, party, quantity=2)
    items.claim_item(session, party["dana"], item_id)

    # Act
    remove_guest(session, party["george"], party["event"], party["dana"])

    # Assert
    assert items.claimed_total(session, item_id) == 0


def test_removing_a_guest_keeps_claims_on_done_items(session: Session, party: Party) -> None:
    # Arrange - Dana already brought the wine
    item_id = wine(session, party, quantity=1)
    items.claim_item(session, party["dana"], item_id)
    items.mark_item_done(session, party["dana"], item_id)

    # Act
    remove_guest(session, party["george"], party["event"], party["dana"])

    # Assert - history of who brought what stays
    assert items.claimed_total(session, item_id) == 1


def test_removing_a_guest_leaves_their_other_events_alone(
    session: Session, party: Party, new_event: object
) -> None:
    # Arrange - Dana hosts her own event too, with a claim there
    own_event = new_event(party["dana"])  # type: ignore[operator]
    own_item = items.add_item(session, party["dana"], own_event, name="Cake").view.item.id
    items.claim_item(session, party["dana"], own_item)

    # Act
    remove_guest(session, party["george"], party["event"], party["dana"])

    # Assert
    assert items.claimed_total(session, own_item) == 1

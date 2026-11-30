import contextlib
import threading
from collections.abc import Callable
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

NewUser = Callable[[str], str]
NewEvent = Callable[[str], str]
AddGuest = Callable[[str, str], None]


@pytest.fixture
def party(
    session: Session, new_user: NewUser, new_event: NewEvent, add_guest: AddGuest
) -> dict[str, str]:
    """George hosts; Dana and Alex are guests. Returns their ids and the event id."""
    george, dana, alex = new_user("George"), new_user("Dana"), new_user("Alex")
    event_id = new_event(george)
    add_guest(event_id, dana)
    add_guest(event_id, alex)
    return {"george": george, "dana": dana, "alex": alex, "event": event_id}


def wine(session: Session, party: dict[str, str], quantity: int = 2) -> str:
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
    return added.item.id


# --- add_item ---------------------------------------------------------------------


def test_add_item_cleans_and_stores_everything(session: Session, party: dict[str, str]) -> None:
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
    item = added.item
    assert (item.name, item.quantity, item.category, item.est_cost_minor, item.created_by) == (
        "Greek salad",
        1,
        "food",
        4550,
        party["dana"],
    )


def test_same_name_is_reported_not_refused(session: Session, party: dict[str, str]) -> None:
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
    session: Session, party: dict[str, str], kwargs: dict[str, object], message: str
) -> None:
    # Arrange
    fields: dict[str, object] = {"name": "Chips", "quantity": 1, **kwargs}

    # Act + Assert
    with pytest.raises(InvalidInput, match=message):
        items.add_item(session, party["dana"], party["event"], **fields)  # type: ignore[arg-type]


def test_non_member_cannot_add_items(
    session: Session, party: dict[str, str], new_user: NewUser
) -> None:
    # Arrange
    stranger = new_user("Stranger")

    # Act + Assert
    with pytest.raises(NotFound):
        items.add_item(session, stranger, party["event"], name="Chips")


# --- claim_item -------------------------------------------------------------------


def test_partial_claims_add_up(session: Session, party: dict[str, str]) -> None:
    # Arrange
    item_id = wine(session, party, quantity=3)
    items.claim_item(session, party["dana"], item_id, 1)

    # Act
    outcome = items.claim_item(session, party["alex"], item_id, 2)

    # Assert
    view = outcome.view
    assert (view.claimed, view.remaining, view.status, outcome.my_quantity) == (3, 0, "claimed", 2)
    assert [(c.display_name, c.quantity) for c in view.claims] == [("Dana", 1), ("Alex", 2)]


def test_claim_without_quantity_takes_everything_left(
    session: Session, party: dict[str, str]
) -> None:
    # Arrange
    item_id = wine(session, party, quantity=5)
    items.claim_item(session, party["dana"], item_id, 2)

    # Act
    outcome = items.claim_item(session, party["alex"], item_id)

    # Assert
    assert (outcome.my_quantity, outcome.view.remaining) == (3, 0)


def test_claiming_again_adds_to_my_claim(session: Session, party: dict[str, str]) -> None:
    # Arrange
    item_id = wine(session, party, quantity=4)
    items.claim_item(session, party["dana"], item_id, 1)

    # Act
    outcome = items.claim_item(session, party["dana"], item_id, 2)

    # Assert - one claim row with 3, not two rows
    assert [(c.display_name, c.quantity) for c in outcome.view.claims] == [("Dana", 3)]


def test_cannot_claim_more_than_is_left(session: Session, party: dict[str, str]) -> None:
    # Arrange
    item_id = wine(session, party, quantity=2)
    items.claim_item(session, party["dana"], item_id, 1)

    # Act + Assert
    with pytest.raises(Conflict, match="Only 1 of 'Wine' left"):
        items.claim_item(session, party["alex"], item_id, 2)


def test_fully_claimed_item_says_so(session: Session, party: dict[str, str]) -> None:
    # Arrange
    item_id = wine(session, party, quantity=1)
    items.claim_item(session, party["dana"], item_id)

    # Act + Assert
    with pytest.raises(Conflict, match="already taken"):
        items.claim_item(session, party["alex"], item_id)


def test_non_member_gets_not_found_for_an_item(
    session: Session, party: dict[str, str], new_user: NewUser
) -> None:
    # Arrange
    item_id = wine(session, party)
    stranger = new_user("Stranger")

    # Act + Assert - same message as a missing item
    with pytest.raises(NotFound, match="not found"):
        items.claim_item(session, stranger, item_id)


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
        item_id = items.add_item(s, george, event_id, name="Wine", quantity=1).item.id

    barrier = threading.Barrier(2, timeout=1)
    real_count = items.claimed_total

    def count_then_wait(session: Session, item: str) -> int:
        total = real_count(session, item)
        # Both threads meet here - only possible if neither is blocked by the lock.
        # If one is blocked, the barrier times out (BrokenBarrierError) and we go on.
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

    # Act
    threads = [threading.Thread(target=claim, args=(u,)) for u in (dana, alex)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)

    # Assert - exactly one of them got the bottle, and only 1 is claimed in total
    with session_scope(engine) as s:
        total = real_count(s, item_id)
    assert (sorted(results.values()), total) == (["conflict", "ok"], 1)


# --- unclaim, done, delete ----------------------------------------------------------


def test_unclaim_frees_the_units(session: Session, party: dict[str, str]) -> None:
    # Arrange
    item_id = wine(session, party, quantity=2)
    items.claim_item(session, party["dana"], item_id)

    # Act
    view = items.unclaim_item(session, party["dana"], item_id)

    # Assert
    assert (view.claimed, view.remaining, view.status) == (0, 2, "open")


def test_unclaim_without_a_claim(session: Session, party: dict[str, str]) -> None:
    # Arrange
    item_id = wine(session, party)

    # Act + Assert
    with pytest.raises(NotFound, match="haven't claimed"):
        items.unclaim_item(session, party["dana"], item_id)


def test_claimer_marks_done_and_it_is_frozen(session: Session, party: dict[str, str]) -> None:
    # Arrange
    item_id = wine(session, party, quantity=2)
    items.claim_item(session, party["dana"], item_id, 1)

    # Act
    view = items.mark_item_done(session, party["dana"], item_id)

    # Assert - done; no more claims or unclaims
    assert view.status == "done"
    with pytest.raises(Conflict, match="already marked done"):
        items.claim_item(session, party["alex"], item_id)


def test_host_can_mark_done_without_a_claim(session: Session, party: dict[str, str]) -> None:
    # Arrange
    item_id = items.add_item(session, party["dana"], party["event"], name="Ice").item.id

    # Act
    first = items.mark_item_done(session, party["george"], item_id)
    second = items.mark_item_done(session, party["george"], item_id)  # harmless repeat

    # Assert
    assert (first.status, second.item.done_at) == ("done", first.item.done_at)


def test_guest_without_claim_cannot_mark_done(session: Session, party: dict[str, str]) -> None:
    # Arrange
    item_id = wine(session, party)

    # Act + Assert
    with pytest.raises(Forbidden, match="Only someone bringing"):
        items.mark_item_done(session, party["alex"], item_id)


def test_creator_deletes_item_and_its_claims(session: Session, party: dict[str, str]) -> None:
    # Arrange
    item_id = items.add_item(session, party["dana"], party["event"], name="Chips").item.id
    items.claim_item(session, party["alex"], item_id)

    # Act
    name = items.delete_item(session, party["dana"], item_id)

    # Assert
    assert (name, items.claimed_total(session, item_id)) == ("Chips", 0)
    with pytest.raises(NotFound):
        items.claim_item(session, party["alex"], item_id)


def test_other_guest_cannot_delete(session: Session, party: dict[str, str]) -> None:
    # Arrange
    item_id = items.add_item(session, party["dana"], party["event"], name="Chips").item.id

    # Act + Assert
    with pytest.raises(Forbidden, match="Only the person who added"):
        items.delete_item(session, party["alex"], item_id)


def test_removing_a_guest_reopens_their_claims(session: Session, party: dict[str, str]) -> None:
    # Arrange
    item_id = wine(session, party, quantity=2)
    items.claim_item(session, party["dana"], item_id)

    # Act
    remove_guest(session, party["george"], party["event"], party["dana"])

    # Assert
    assert items.claimed_total(session, item_id) == 0


def test_done_item_cannot_be_unclaimed(session: Session, party: dict[str, str]) -> None:
    # Arrange
    item_id = wine(session, party)
    items.claim_item(session, party["dana"], item_id)
    items.mark_item_done(session, party["dana"], item_id)

    # Act + Assert
    with pytest.raises(Conflict, match="can't be unclaimed"):
        items.unclaim_item(session, party["dana"], item_id)

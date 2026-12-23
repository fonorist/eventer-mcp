"""A guest acts WHILE the host is removing them (review of PR #6, fix 3).

Every write that remove_guest cleans up - the membership row, the guest's Santa entry
(opt-out / wishlist), their claims - must re-check membership UNDER the membership lock
(_perms.require_member_locked / lock_membership). Otherwise the write passes a plain
"still a member?" check a moment before the removal, waits for it, and then lands after
it: a wishlist or claim of someone no longer in the event, or a raw database error.

These tests really overlap the two requests: the removal does its work and holds its
transaction open while the guest's request starts; the guest's write has to wait for
it. Run on a SQLite file and on Postgres (race_engine).

Mutation-checked: without the lock, the membership-update and claim tests fail on both
databases. The two plain Santa tests still pass without it - the Santa services end with
santa_status, whose fresh membership read raises NotFound and rolls the write back - so
test_santa_writes_rely_on_the_lock_not_on_the_final_status_read switches that read off:
there the lock is the only protection, and the test fails without it.
"""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

import pytest
from pytest_check import check
from sqlalchemy import Engine
from sqlmodel import Session, select

from eventer_mcp.db import session_scope
from eventer_mcp.errors import NotFound
from eventer_mcp.models import Claim, Membership, RemovedGuest, Role, SantaParticipant
from eventer_mcp.services import items, santa
from eventer_mcp.services.events import create_event
from eventer_mcp.services.guests import (
    leave_all,
    leave_event,
    remove_guest,
    update_my_membership,
)
from eventer_mcp.services.users import create_user

# How long the removal keeps its transaction open after doing its work. The guest's
# request starts inside this window, so it has to wait for the removal's locks.
HOLD_SECONDS = 0.5


@dataclass(frozen=True)
class Overlap:
    error: BaseException | None  # what the guest's request raised (None = it went through)
    overlapped: bool  # the guest's request started before the removal committed


@dataclass(frozen=True)
class Scene:
    engine: Engine
    george: str  # host
    dana: str  # the guest being removed
    event_id: str
    item_id: str


@pytest.fixture
def scene(race_engine: Engine) -> Scene:
    """George's event with Dana in it, an item, and Secret Santa set up."""
    with session_scope(race_engine) as s:
        george, dana = (create_user(s, n).user.id for n in ("George", "Dana"))
        event_id = create_event(s, george, title="Party", event_date="2026-12-31").id
        s.add(Membership(event_id=event_id, user_id=dana, role=Role.GUEST))
        item_id = items.add_item(s, george, event_id, name="Wine", quantity=2).view.item.id
        santa.santa_setup(s, george, event_id)
    return Scene(race_engine, george, dana, event_id, item_id)


def during_removal(scene: Scene, guest_request: Callable[[Session], object]) -> Overlap:
    """Run `guest_request` (in its own session) while the host's removal of Dana is in
    progress: done, flushed, its locks held, not yet committed."""
    removing = threading.Event()
    committed_at: list[float] = []

    def remove() -> None:
        with session_scope(scene.engine) as s:
            remove_guest(s, scene.george, scene.event_id, scene.dana)  # flushes: locks held
            removing.set()
            time.sleep(HOLD_SECONDS)  # keep the transaction open while Dana acts
        committed_at.append(time.monotonic())

    host = threading.Thread(target=remove)
    host.start()
    assert removing.wait(timeout=10), "the removal never got going"
    started = time.monotonic()
    error: BaseException | None = None
    try:
        with session_scope(scene.engine) as s:
            guest_request(s)
    except Exception as raised:  # noqa: BLE001 - the test inspects what came out
        error = raised
    host.join(timeout=10)
    return Overlap(error=error, overlapped=started < committed_at[0])


def _danas_santa_rows(scene: Scene) -> list[SantaParticipant]:
    with Session(scene.engine) as s:
        return list(s.exec(select(SantaParticipant).where(SantaParticipant.user_id == scene.dana)))


def _danas_claims(scene: Scene) -> list[Claim]:
    with Session(scene.engine) as s:
        return list(s.exec(select(Claim).where(Claim.user_id == scene.dana)))


def test_wishlist_set_during_removal_is_refused_and_leaves_nothing(scene: Scene) -> None:
    # Act
    outcome = during_removal(
        scene, lambda s: santa.set_wishlist(s, scene.dana, scene.event_id, "socks")
    )

    # Assert - Dana is told the event is gone, and no Santa row of hers survives
    with check:
        assert outcome.overlapped
    with check:
        assert isinstance(outcome.error, NotFound)
    with check:
        assert _danas_santa_rows(scene) == []


def test_opting_out_during_removal_is_refused_and_leaves_nothing(scene: Scene) -> None:
    # Act
    outcome = during_removal(
        scene, lambda s: santa.set_taking_part(s, scene.dana, scene.event_id, False)
    )

    # Assert
    with check:
        assert outcome.overlapped
    with check:
        assert isinstance(outcome.error, NotFound)
    with check:
        assert _danas_santa_rows(scene) == []


def test_updating_my_details_during_removal_says_not_found(scene: Scene) -> None:
    """Without the lock: the UPDATE hits the row being deleted -> StaleDataError, a raw
    error instead of a message the guest's assistant can act on."""
    # Act
    outcome = during_removal(
        scene,
        lambda s: update_my_membership(s, scene.dana, scene.event_id, dietary="vegetarian"),
    )

    # Assert
    with check:
        assert outcome.overlapped
    with check:
        assert isinstance(outcome.error, NotFound)


def test_claim_during_removal_waits_for_it_and_leaves_nothing(scene: Scene) -> None:
    """The overlapping version of test_regressions' claim test: the claim starts while
    the removal is still open and must wait for it (review item 6)."""
    # Act
    outcome = during_removal(scene, lambda s: items.claim_item(s, scene.dana, scene.item_id, 1))

    # Assert
    with check:
        assert outcome.overlapped
    with check:
        assert isinstance(outcome.error, NotFound)
    with check:
        assert _danas_claims(scene) == []


@pytest.mark.parametrize(
    "santa_write",
    [
        lambda sc: lambda s: santa.set_wishlist(s, sc.dana, sc.event_id, "socks"),
        lambda sc: lambda s: santa.set_taking_part(s, sc.dana, sc.event_id, False),
    ],
    ids=["set_wishlist", "set_taking_part"],
)
def test_santa_writes_rely_on_the_lock_not_on_the_final_status_read(
    scene: Scene,
    monkeypatch: pytest.MonkeyPatch,
    santa_write: Callable[[Scene], Callable[[Session], object]],
) -> None:
    """Review round 2: with santa_status's membership read gone (a stub here), only the
    lock stands between a removal in progress and a leftover Santa row."""
    # Arrange - the final status read no longer checks anything
    monkeypatch.setattr(santa, "santa_status", lambda *_args, **_kwargs: None)

    # Act
    outcome = during_removal(scene, santa_write(scene))

    # Assert
    with check:
        assert outcome.overlapped
    with check:
        assert isinstance(outcome.error, NotFound)
    with check:
        assert _danas_santa_rows(scene) == []


def test_leaving_while_being_removed_says_not_found_and_records_one_removal(
    scene: Scene,
) -> None:
    """Task 6.7: Dana leaves at the moment George removes her. Her request must wait for
    the removal, then see her membership gone - not a raw database error from deleting
    a row that's already gone, and not a second entry on the removed list."""
    # Act
    outcome = during_removal(scene, lambda s: leave_event(s, scene.dana, scene.event_id))

    # Assert - told "not found"; on the list once, as removed by the host
    with Session(scene.engine) as s:
        rows = s.exec(select(RemovedGuest).where(RemovedGuest.user_id == scene.dana)).all()
    with check:
        assert outcome.overlapped
    with check:
        assert isinstance(outcome.error, NotFound)
    with check:
        assert [r.left_themselves for r in rows] == [False]


def test_forget_while_being_removed_skips_that_event(scene: Scene) -> None:
    """Review of PR #9: the admin forget's leave_all meets a removal in progress. It must
    wait, then skip that event (she's out of it either way) - no error, no second entry."""
    # Act
    left: list[object] = []
    outcome = during_removal(scene, lambda s: left.extend(leave_all(s, scene.dana)))

    # Assert
    with Session(scene.engine) as s:
        rows = s.exec(select(RemovedGuest).where(RemovedGuest.user_id == scene.dana)).all()
    with check:
        assert outcome.overlapped
    with check:
        assert (outcome.error, left) == (None, [])
    with check:
        assert [r.left_themselves for r in rows] == [False]

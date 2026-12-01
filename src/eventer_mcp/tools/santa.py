"""Secret Santa tools. Thin: one service call inside run_tool(), then a schema.

PRIVACY: only my_santa_target returns a pair, and only the caller's own. Docstrings
tell the model never to guess or reveal pairs (it can't - the data isn't there).
"""

from typing import Annotated

from mcp.server import MCPServer
from pydantic import Field
from sqlmodel import Session

from eventer_mcp import schemas
from eventer_mcp.services import santa
from eventer_mcp.tools._hints import ADDITIVE, OVERWRITES, READ_ONLY, UPDATES_MINE
from eventer_mcp.tools._run import run_tool

EventId = Annotated[str, Field(description="Event id, e.g. 'evt_k3x9pa' (from list_my_events).")]


def register(mcp: MCPServer) -> None:
    """Add all Secret Santa tools to the server."""

    @mcp.tool(title="Set up Secret Santa", annotations=OVERWRITES)
    def santa_setup(
        event_id: EventId,
        budget: Annotated[
            str | float | None,
            Field(
                description="Suggested amount per gift, e.g. '100'. '' removes it; "
                "omit to keep as is."
            ),
        ] = None,
        exclusions: Annotated[
            list[list[str]] | None,
            Field(
                description="Pairs of USER IDS who must not draw each other (e.g. couples), "
                "e.g. [['usr_a1', 'usr_b2']]. Get ids from list_guests. A list REPLACES the "
                "current exclusions; omit to keep them."
            ),
        ] = None,
    ) -> schemas.SantaStatusResult:
        """Turn on Secret Santa for an event, or change its budget/exclusions. Host only.

        Secret Santa is optional: nothing happens until this is called. Everyone in the
        event takes part unless they opt out. Exclusions can't change after the draw
        (santa_reset first). Next step: santa_draw.
        """

        def action(session: Session, actor_id: str) -> schemas.SantaStatusResult:
            status = santa.santa_setup(
                session, actor_id, event_id, budget=budget, exclusions=exclusions
            )
            return schemas.santa_status_result(status, "Secret Santa settings saved.")

        return run_tool(action)

    @mcp.tool(title="Secret Santa status", annotations=READ_ONLY)
    def santa_status(event_id: EventId) -> schemas.SantaStatusResult:
        """Is Secret Santa on, has the draw happened, how many take part, am I in.

        Never shows who gives to whom - not even to the host. For your own target use
        my_santa_target.
        """
        return run_tool(
            lambda session, actor_id: schemas.santa_status_result(
                santa.santa_status(session, actor_id, event_id)
            )
        )

    # OVERWRITES (destructive): after the draw, opting out redraws everyone's targets.
    @mcp.tool(title="Take part in Secret Santa", annotations=OVERWRITES)
    def set_santa_participation(
        event_id: EventId,
        take_part: Annotated[bool, Field(description="false = opt out, true = opt back in")],
    ) -> schemas.SantaStatusResult:
        """Opt yourself out of (or back into) the event's Secret Santa.

        Before the draw: just changes whether you'll be drawn. After the draw: opting
        out gives everyone else a fresh circle (they should check my_santa_target
        again); opting back in isn't possible until the host resets and draws again.
        Confirm with the user before opting out after the draw.
        """

        def action(session: Session, actor_id: str) -> schemas.SantaStatusResult:
            status = santa.set_taking_part(session, actor_id, event_id, take_part)
            done = "Done."
            if status.redraw == "redrawn":
                done = (
                    "You're out. Everyone else got a fresh Secret Santa circle - they should"
                    " check my_santa_target again."
                )
            elif status.redraw == "cleared":
                done = (
                    "You're out. A new circle isn't possible with the current exclusions, so"
                    " the draw was cleared - the host needs to fix that and draw again."
                )
            return schemas.santa_status_result(status, done)

        return run_tool(action)

    @mcp.tool(title="Set my Secret Santa wishlist", annotations=UPDATES_MINE)
    def set_santa_wishlist(
        event_id: EventId,
        wishlist: Annotated[
            str, Field(description="Gift ideas, up to 500 characters. '' removes it.")
        ],
    ) -> schemas.SantaStatusResult:
        """Write, change or remove YOUR wishlist. Optional - only your Santa will see it."""

        def action(session: Session, actor_id: str) -> schemas.SantaStatusResult:
            status = santa.set_wishlist(session, actor_id, event_id, wishlist)
            done = "Wishlist saved." if status.my_wishlist else "Wishlist removed."
            return schemas.santa_status_result(status, done)

        return run_tool(action)

    @mcp.tool(title="Draw Secret Santa", annotations=ADDITIVE)
    def santa_draw(event_id: EventId) -> schemas.SantaStatusResult:
        """Draw who gives a gift to whom (one big circle). Host only; works once.

        Nobody - including the host - is told the pairs; each person asks
        my_santa_target for their own. To draw again: santa_reset first.
        """
        return run_tool(
            lambda session, actor_id: schemas.santa_status_result(
                santa.santa_draw(session, actor_id, event_id),
                "Drawn! Everyone can now ask who their person is.",
            )
        )

    @mcp.tool(title="Reset Secret Santa draw", annotations=OVERWRITES)
    def santa_reset(
        event_id: EventId,
        confirm: Annotated[bool, Field(description="Must be true. Ask the user first.")] = False,
    ) -> schemas.SantaStatusResult:
        """Undo the draw so it can be done again. Host only.

        Clears EVERYONE's target - people who already know theirs will get a new one.
        Always confirm with the user before calling with confirm=true.
        """
        return run_tool(
            lambda session, actor_id: schemas.santa_status_result(
                santa.santa_reset(session, actor_id, event_id, confirm=confirm),
                "Draw cleared.",
            )
        )

    @mcp.tool(title="My Secret Santa target", annotations=READ_ONLY)
    def my_santa_target(event_id: EventId) -> schemas.SantaTargetResult:
        """Who YOU give a gift to, their wishlist and the budget. Private to you.

        Only ever shows the caller's own target; there is no way to see anyone else's.
        """
        return run_tool(
            lambda session, actor_id: schemas.santa_target_result(
                santa.my_santa_target(session, actor_id, event_id)
            )
        )

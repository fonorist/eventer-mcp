"""Resources and the prompt: context Claude (or the person) can attach, read-only.

Resources go through run_resource - the same identity, transaction and permission
checks as tools - so a non-member gets "Event not found" here too, and they're part
of the Santa privacy check (tests/e2e/test_santa_tools.py).
"""

from typing import Annotated

from mcp.server import MCPServer
from pydantic import Field
from sqlmodel import Session

from eventer_mcp import labels
from eventer_mcp.services import overview, shopping
from eventer_mcp.tools import _markdown
from eventer_mcp.tools._run import run_resource


def register(mcp: MCPServer) -> None:
    """Add the resources and the prompt to the server."""

    @mcp.resource(
        "event://{event_id}/summary",
        name="event_summary",
        title="Event summary",
        description="The event at a glance: details, guests and what they don't consume, "
        "shopping-list progress, money and your balance, Secret Santa status.",
        mime_type="text/markdown",
    )
    def event_summary(event_id: str) -> str:
        def action(session: Session, actor_id: str) -> str:
            return _markdown.event_summary(overview.event_summary(session, actor_id, event_id))

        return run_resource(action)

    @mcp.resource(
        "event://{event_id}/shopping-list",
        name="shopping_list",
        title="Shopping list",
        description="The shopping list grouped by who's buying, with estimates and what's paid.",
        mime_type="text/markdown",
    )
    def shopping_list(event_id: str) -> str:
        def action(session: Session, actor_id: str) -> str:
            return _markdown.shopping_list(shopping.shopping_list(session, actor_id, event_id))

        return run_resource(action)

    @mcp.prompt(
        title="Plan an event",
        description="Step-by-step help planning a group event with these tools.",
    )
    def plan_event(
        what: Annotated[str, Field(description="What it is, e.g. 'New Year party'")] = "",
        when: Annotated[str, Field(description="When, e.g. 'Dec 31' or '2026-12-31'")] = "",
    ) -> str:
        """A recipe for the model: create, invite, plan the list, Santa, money."""
        about = " ".join(part for part in (what, f"on {when}" if when else "") if part)
        event = f"a group event ({about})" if about else "a group event"

        return f"""Help me plan {event} with the eventer tools.
Ask me one short question at a time; don't guess details I haven't given.

1. Create it: create_event (title, date, place, budget, currency - set the currency
   before any prices). Then create_invite and give me the code to share.
2. The list: suggest what we need (food, drinks, setup). add_item for each, with an
   estimate and `contains` labels ({labels.ALL_LABELS}) so people who don't
   consume something won't pay for it. Guests claim things with claim_item.
3. Secret Santa (optional - ask first): santa_setup with a budget; exclusions for
   couples need user ids from list_guests. Draw with santa_draw once everyone has
   joined. Never tell anyone who has whom - each person asks my_santa_target.
4. Money: whoever pays records it with add_expense (labels again), or for an item they
   brought, add_expense with item_id. At the end, settle_up shows who pays whom.

Use get_event or the event://<id>/summary resource to see where things stand."""

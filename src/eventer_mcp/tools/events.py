"""Event, invite and guest tools.

Each tool is thin: parse nothing itself, call one service function inside run_tool(),
and turn the result into a schema. Docstrings are written for the MODEL: they say what
the tool does and when to use it, because that's how the model chooses tools.
"""

from typing import Annotated

from mcp.server import MCPServer
from pydantic import Field
from sqlmodel import Session

from eventer_mcp import labels, schemas
from eventer_mcp.models import Role
from eventer_mcp.services import events, guests, invites, overview
from eventer_mcp.tools._hints import (
    ADDITIVE,
    IDEMPOTENT_ADD,
    OVERWRITES,
    READ_ONLY,
    REMOVES,
    UPDATES_MINE,
)
from eventer_mcp.tools._run import run_tool

# Shared parameter types: the descriptions go into the tool's input schema.
EventId = Annotated[str, Field(description="Event id, e.g. 'evt_k3x9pa' (from list_my_events).")]
Amount = Annotated[
    str | float | None,
    Field(description="Amount like '1500' or '1,500.50' (dot for decimals). Omit for none."),
]


def register(mcp: MCPServer) -> None:
    """Add all event/guest tools to the server."""

    @mcp.tool(title="Create event", annotations=ADDITIVE)
    def create_event(
        title: Annotated[str, Field(description="e.g. 'New Year party'")],
        date: Annotated[str, Field(description="YYYY-MM-DD, e.g. '2026-12-31'")],
        location: Annotated[str | None, Field(description="e.g. 'My place, Tel Aviv'")] = None,
        budget: Amount = None,
        currency: Annotated[str | None, Field(description="ILS (default), USD, EUR or GBP")] = None,
        notes: Annotated[str | None, Field(description="Anything guests should know")] = None,
    ) -> schemas.EventResult:
        """Create a new event. The calling user becomes its host.

        Use when the user wants to plan a new gathering. Afterwards, offer to create
        an invite code (create_invite) so guests can join.
        """

        def action(session: Session, actor_id: str) -> schemas.EventResult:
            event = events.create_event(
                session,
                actor_id,
                title=title,
                event_date=date,
                location=location,
                budget=budget,
                currency=currency,
                notes=notes,
            )
            out = schemas.event_out(event, Role.HOST)
            return schemas.EventResult(
                summary=f"Created '{out.title}' on {out.date} ({out.id}). You're the host.",
                event=out,
            )

        return run_tool(action)

    @mcp.tool(title="List my events", annotations=READ_ONLY)
    def list_my_events() -> schemas.MyEventsResult:
        """List the events the user hosts or is a guest of, soonest first.

        Use this to find an event id before calling other event tools.
        """

        def action(session: Session, actor_id: str) -> schemas.MyEventsResult:
            mine = events.list_my_events(session, actor_id)
            items = [
                schemas.EventListItem(
                    id=m.event.id,
                    title=m.event.title,
                    date=m.event.event_date.isoformat(),
                    my_role=m.role,
                )
                for m in mine
            ]
            summary = (
                f"You're in {len(items)} event(s)."
                if items
                else "You're not in any events yet. Create one or join with an invite code."
            )
            return schemas.MyEventsResult(summary=summary, events=items)

        return run_tool(action)

    @mcp.tool(title="Get event details", annotations=READ_ONLY)
    def get_event(event_id: EventId) -> schemas.EventDetailsResult:
        """The event at a glance: date, place, budget, host, how many people are in, your
        role, how the shopping list is doing (counts + estimate vs budget), money spent and
        YOUR balance, and Secret Santa status (never who has whom)."""
        return run_tool(
            lambda session, actor_id: schemas.event_details_result(
                overview.get_overview(session, actor_id, event_id)
            )
        )

    @mcp.tool(title="Update event", annotations=OVERWRITES)
    def update_event(
        event_id: EventId,
        title: Annotated[str | None, Field(description="New name of the event")] = None,
        date: Annotated[str | None, Field(description="YYYY-MM-DD")] = None,
        location: Annotated[str | None, Field(description="'' clears it")] = None,
        budget: Annotated[
            str | float | None,
            Field(description="Amount like '1500' (dot for decimals); '' removes the budget."),
        ] = None,
        currency: Annotated[
            str | None,
            Field(description="e.g. 'USD'. Only possible while the event has no prices yet."),
        ] = None,
        notes: Annotated[str | None, Field(description="'' clears it")] = None,
    ) -> schemas.EventResult:
        """Change an event's details. Host only. Pass only the fields to change."""

        def action(session: Session, actor_id: str) -> schemas.EventResult:
            event = events.update_event(
                session,
                actor_id,
                event_id,
                title=title,
                event_date=date,
                location=location,
                budget=budget,
                currency=currency,
                notes=notes,
            )
            out = schemas.event_out(event, Role.HOST)
            return schemas.EventResult(summary=f"Updated '{out.title}' ({out.id}).", event=out)

        return run_tool(action)

    @mcp.tool(title="Create invite code", annotations=ADDITIVE)
    def create_invite(
        event_id: EventId,
        max_uses: Annotated[
            int | None, Field(description="How many people can use it. Omit for unlimited.")
        ] = None,
        expires_in_days: Annotated[
            int | None,
            Field(
                description="1-365. Omit: valid until the day after the event (at least 30 days)."
            ),
        ] = None,
    ) -> schemas.InviteResult:
        """Create an invite code guests can use to join the event. Host only.

        Give the code to the user to share. By default it has no use limit and is valid
        until the day after the event (moving the event later extends it)."""

        def action(session: Session, actor_id: str) -> schemas.InviteResult:
            created = invites.create_invite(
                session, actor_id, event_id, max_uses=max_uses, expires_in_days=expires_in_days
            )
            return schemas.invite_result(created.invite, created.event_title)

        return run_tool(action)

    @mcp.tool(title="Join event", annotations=IDEMPOTENT_ADD)  # joining twice is harmless
    def join_event(
        invite_code: Annotated[str, Field(description="The code from the host, e.g. 'X7K2P9AB'")],
        dietary: Annotated[
            str | None, Field(description="e.g. 'vegetarian'. Visible to everyone in the event.")
        ] = None,
        excludes: Annotated[
            list[str] | None,
            Field(
                description=f"What you don't consume. {labels.HELP} e.g. vegetarian: "
                "['meat','fish','pork']; doesn't drink: ['alcohol']"
            ),
        ] = None,
    ) -> schemas.JoinedEvent:
        """Join an event with an invite code from its host.

        If the user mentions what they don't eat or drink, pass it as `excludes` so they
        aren't charged for those items later.
        """

        def action(session: Session, actor_id: str) -> schemas.JoinedEvent:
            result = invites.join_event(
                session, actor_id, invite_code, dietary=dietary, excludes=excludes
            )
            out = schemas.event_out(result.event, result.membership.role)
            summary = (
                f"You're already in '{out.title}' ({out.date})."
                if result.already_member
                else f"You joined '{out.title}' on {out.date} ({out.id})."
            )
            return schemas.JoinedEvent(
                summary=summary,
                event=out,
                already_member=result.already_member,
                host_user_id=result.host_user_id,
            )

        return run_tool(action)

    @mcp.tool(title="List guests", annotations=READ_ONLY)
    def list_guests(event_id: EventId) -> schemas.GuestsResult:
        """Who is in the event: host first, with dietary needs and what they don't consume.

        Use it to get user ids (for Santa exclusions, split_among / exclude on expenses,
        record_payment, remove_guest).

        A guest's notes are only shown to the host and to that guest.
        """

        def action(session: Session, actor_id: str) -> schemas.GuestsResult:
            people = guests.list_guests(session, actor_id, event_id)
            out = [
                schemas.GuestOut(
                    user_id=g.user_id,
                    display_name=g.display_name,
                    role=g.role,
                    dietary=g.dietary,
                    excludes=labels.as_list(g.excludes),
                    notes=g.notes,
                )
                for g in people
            ]
            dietary = [f"{g.display_name}: {g.dietary}" for g in out if g.dietary]
            summary = f"{len(out)} people in the event." + (
                f" Dietary: {'; '.join(dietary)}." if dietary else ""
            )
            return schemas.GuestsResult(summary=summary, guests=out)

        return run_tool(action)

    @mcp.tool(title="Update my details", annotations=UPDATES_MINE)
    def update_my_membership(
        event_id: EventId,
        dietary: Annotated[str | None, Field(description="'' clears it")] = None,
        notes: Annotated[
            str | None, Field(description="Seen only by you and the host. '' clears it")
        ] = None,
        excludes: Annotated[
            list[str] | None,
            Field(description=f"What you don't consume. {labels.HELP} [] clears it."),
        ] = None,
    ) -> schemas.MembershipResult:
        """Change YOUR dietary needs, what you don't consume, or notes for one event.

        e.g. "I'm vegetarian now" -> excludes ['meat', 'fish', 'pork'] (and dietary
        'vegetarian'). New expenses then skip you for those; old shares stay as they are."""

        def action(session: Session, actor_id: str) -> schemas.MembershipResult:
            m = guests.update_my_membership(
                session, actor_id, event_id, dietary=dietary, notes=notes, excludes=excludes
            )
            return schemas.MembershipResult(
                summary="Your details for this event are updated.",
                event_id=event_id,
                dietary=m.dietary,
                excludes=labels.as_list(labels.from_db(m.excludes)),
                notes=m.notes,
            )

        return run_tool(action)

    @mcp.tool(title="Remove guest", annotations=REMOVES)
    def remove_guest(
        event_id: EventId,
        user_id: Annotated[str, Field(description="The guest's user id (from list_guests)")],
    ) -> schemas.DoneResult:
        """Remove a guest from the event. Host only. This is FINAL: they can't rejoin.

        Their expenses, shares and payments stay in the books (settle_up keeps showing
        them). Always confirm with the user before calling: it can't be undone.
        """

        def action(session: Session, actor_id: str) -> schemas.DoneResult:
            removal = guests.remove_guest(session, actor_id, event_id, user_id)
            summary = f"Removed {removal.name} from the event."
            if removal.net_minor:
                summary += " " + schemas.removed_guest_money(
                    removal.name, removal.net_minor, removal.currency
                )
            summary += schemas.santa_after_removal(removal.santa_redraw, host_view=True)
            return schemas.DoneResult(summary=summary)

        return run_tool(action)

    @mcp.tool(title="Leave event", annotations=REMOVES)
    def leave_event(event_id: EventId) -> schemas.DoneResult:
        """Leave an event you're a guest in. This is FINAL: you can't rejoin it later.

        Before calling: run settle_up and tell the user what they owe or are owed - after
        leaving they can't see the event's money any more (it stays in the books for the
        others). Then confirm with the user: it can't be undone.

        Your claims on items not yet done become open again (done items keep who brought
        them). If you were in a drawn Secret Santa round, everyone else gets a new person.
        The host can't leave.
        """

        def action(session: Session, actor_id: str) -> schemas.DoneResult:
            removal = guests.leave_event(session, actor_id, event_id)
            summary = "You left the event."
            if removal.net_minor:
                summary += (
                    f" Your money stays in settle_up: "
                    f"{schemas.balance_words(removal.net_minor, removal.currency)}."
                )
            summary += schemas.santa_after_removal(removal.santa_redraw, host_view=False)
            return schemas.DoneResult(summary=summary)

        return run_tool(action)

"""What tools return: Pydantic models = structured output the model can rely on.

Every result starts with `summary`: one plain sentence the model can show the user
as-is. The other fields carry the details. Built from database objects INSIDE the
transaction (tools/_run.py), so nothing is read after the session closes.
"""

from datetime import datetime

from pydantic import BaseModel

from eventer_mcp.models import Event, Invite, Role
from eventer_mcp.money import format_amount


class EventOut(BaseModel):
    id: str
    title: str
    date: str  # ISO "2026-12-31"
    location: str | None
    budget: str | None  # formatted, e.g. "₪1,500.00"
    budget_minor: int | None  # exact amount in agorot/cents
    currency: str
    notes: str | None
    my_role: Role


class EventListItem(BaseModel):
    id: str
    title: str
    date: str
    my_role: Role


class GuestOut(BaseModel):
    user_id: str
    display_name: str
    role: Role
    dietary: str | None
    notes: str | None  # only shown to the host and to the guest themselves


class EventResult(BaseModel):
    summary: str
    event: EventOut


class MyEventsResult(BaseModel):
    summary: str
    events: list[EventListItem]


class EventDetailsResult(BaseModel):
    summary: str
    event: EventOut
    host_name: str
    member_count: int


class InviteResult(BaseModel):
    summary: str
    code: str
    event_id: str
    expires_at: str  # ISO timestamp, UTC
    max_uses: int | None


class JoinResult(BaseModel):
    summary: str
    event: EventOut
    already_member: bool


class GuestsResult(BaseModel):
    summary: str
    guests: list[GuestOut]


class MembershipResult(BaseModel):
    summary: str
    event_id: str
    dietary: str | None
    notes: str | None


class DoneResult(BaseModel):
    summary: str


def event_out(event: Event, my_role: Role) -> EventOut:
    return EventOut(
        id=event.id,
        title=event.title,
        date=event.event_date.isoformat(),
        location=event.location,
        budget=None
        if event.budget_minor is None
        else format_amount(event.budget_minor, event.currency),
        budget_minor=event.budget_minor,
        currency=event.currency,
        notes=event.notes,
        my_role=my_role,
    )


def iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def invite_result(invite: Invite, event_title: str) -> InviteResult:
    expires = iso(invite.expires_at) if invite.expires_at else ""
    uses = "unlimited uses" if invite.max_uses is None else f"up to {invite.max_uses} uses"
    return InviteResult(
        summary=(
            f"Invite code {invite.code} for '{event_title}' ({uses}, expires {expires[:10]}). "
            "Share it with guests; they join with join_event."
        ),
        code=invite.code,
        event_id=invite.event_id,
        expires_at=expires,
        max_uses=invite.max_uses,
    )

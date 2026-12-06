"""Markdown for the resources (event summary, shopping list).

Presentation only, like schemas.py: services gather the data (with their permission
checks), these functions turn it into text the model can read as context.
"""

from eventer_mcp import labels
from eventer_mcp.models import Role
from eventer_mcp.money import format_amount
from eventer_mcp.schemas import balance_words, santa_status_result
from eventer_mcp.services.events import EventSummary
from eventer_mcp.services.guests import Guest
from eventer_mcp.services.shopping import ShoppingLine, ShoppingList

STATUS_WORDS = {
    "open": "open",
    "partly_claimed": "partly claimed",
    "claimed": "claimed",
    "done": "done",
}


def event_summary(details: EventSummary, guests: list[Guest]) -> str:
    """The event at a glance, as seen by the caller (no Santa pairs, no others' notes)."""
    event, cur = details.event, details.event.currency
    lines = [f"# {event.title} — {event.event_date.isoformat()}", ""]
    facts = [f"Host: {details.host_name}", f"your role: {details.my_role.value}"]

    if event.location:
        facts.insert(0, event.location)

    lines.append(" · ".join(facts))
    money = []

    if event.budget_minor is not None:
        money.append(f"budget {format_amount(event.budget_minor, cur)}")

    money.append(f"estimated {format_amount(details.items.est_total_minor, cur)}")
    money.append(f"spent {format_amount(details.spent_minor, cur)}")
    money.append(balance_words(details.my_net_minor, cur))
    lines.append("Money: " + " · ".join(money))

    if event.notes:
        lines += ["", event.notes]

    lines += ["", f"## Guests ({len(guests)})"]

    for g in guests:
        extra = []

        if g.role == Role.HOST:
            extra.append("host")

        if g.dietary:
            extra.append(g.dietary)

        if g.excludes:
            extra.append("doesn't consume: " + ", ".join(labels.as_list(g.excludes)))

        if g.notes:  # only present for the caller's own entry (or the host)
            extra.append(f"notes: {g.notes}")

        lines.append(f"- {g.display_name}" + (f" — {'; '.join(extra)}" if extra else ""))

    counts = details.items.by_status
    lines += ["", "## Shopping list"]

    if any(counts.values()):
        lines.append(", ".join(f"{n} {STATUS_WORDS[s]}" for s, n in counts.items()))

        if details.items.unknown_costs:
            lines.append(f"{details.items.unknown_costs} item(s) without an estimate.")

        lines.append(f"Details: event://{event.id}/shopping-list")
    else:
        lines.append("Nothing on the list yet.")

    lines += ["", "## Secret Santa", santa_status_result(details.santa).summary]

    if details.santa.drawn and details.santa.i_take_part:
        lines.append("Use my_santa_target to see who YOU give a gift to.")

    return "\n".join(lines) + "\n"


def _line(line: ShoppingLine, currency: str) -> str:
    unit = f" {line.unit}" if line.unit else ""
    text = f"- {line.name} ×{line.quantity}{unit} ({STATUS_WORDS[line.status]})"

    if line.est_cost_minor is not None:
        text += f" — est. {format_amount(line.est_cost_minor, currency)}"

    if line.paid_minor is not None:
        text += f", paid {format_amount(line.paid_minor, currency)}"

    if line.contains:
        text += f" [{', '.join(labels.as_list(line.contains))}]"

    return text


def shopping_list(result: ShoppingList, title: str) -> str:
    """The list grouped by who's buying, with estimates (and what's been paid)."""
    cur = result.currency
    lines = [f"# Shopping list — {title}", ""]

    if not result.groups:
        return "\n".join([*lines, "Nothing on the list yet."]) + "\n"

    for group in result.groups:
        lines.append(f"## {group.label}")
        lines += [_line(line, cur) for line in group.lines]
        lines.append("")

    total = format_amount(result.est_total_minor, cur)
    unknown = f" ({result.unknown_costs} without an estimate)" if result.unknown_costs else ""
    lines.append(f"Estimated total: {total}{unknown}. Still needs someone: {result.open_items}.")

    return "\n".join(lines) + "\n"

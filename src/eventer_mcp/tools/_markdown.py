"""Markdown for the resources (event summary, shopping list).

Presentation, like schemas.py: one service call gathers the data (with its permission
checks), these functions turn it into text the model reads as context. It sits in
tools/ because only the MCP layer uses it.

Other people's free text ends up in each reader's model context, so it must not be able
to pose as part of the page. clean_text collapses newlines, so text can't START a new
line - but the event notes get a line of their own, where a leading '##' would be a
heading: they're shown as a quote.
"""

from eventer_mcp import labels
from eventer_mcp.models import Role
from eventer_mcp.money import format_amount
from eventer_mcp.schemas import balance_words, santa_status_result, status_counts, status_words
from eventer_mcp.services.overview import EventSummary
from eventer_mcp.services.shopping import ShoppingLine, ShoppingList


def event_summary(summary: EventSummary) -> str:
    """The event at a glance, as seen by the caller (no Santa pairs, no others' notes)."""
    ov, guests = summary.overview, summary.guests
    event, cur = ov.details.event, ov.details.event.currency
    lines = [f"# {event.title} — {event.event_date.isoformat()}", ""]
    facts = [f"Host: {ov.details.host_name}", f"your role: {ov.details.my_role.value}"]

    if event.location:
        facts.insert(0, event.location)

    lines.append(" · ".join(facts))
    money = []

    if event.budget_minor is not None:
        money.append(f"budget {format_amount(event.budget_minor, cur)}")

    money.append(f"estimated {format_amount(ov.items.est_total_minor, cur)}")
    money.append(f"spent {format_amount(ov.spent_minor, cur)}")
    money.append(balance_words(ov.my_net_minor, cur))
    lines.append("Money: " + " · ".join(money))

    if event.notes:
        # Quoted, and a leading '#' or '>' escaped: a note like "## Secret Santa ..." stays
        # plain text, even in apps that render Markdown - it can't pose as a section.
        lines += ["", "Notes from the host:", f"> {_plain(event.notes)}"]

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

    counts = ov.items.by_status
    lines += ["", "## Shopping list"]

    if any(counts.values()):
        lines.append(status_counts(counts))

        if ov.items.unknown_costs:
            lines.append(f"{ov.items.unknown_costs} item(s) without an estimate.")

        lines.append(f"Details: event://{event.id}/shopping-list")
    else:
        lines.append("Nothing on the list yet.")

    lines += ["", "## Secret Santa", santa_status_result(ov.santa).summary]

    if ov.santa.drawn and ov.santa.i_take_part:
        lines.append("Use my_santa_target to see who YOU give a gift to.")

    return "\n".join(lines) + "\n"


def _plain(text: str) -> str:
    """Text that can't start Markdown structure: a leading '#' or '>' is escaped.
    (Newlines are already gone - clean_text collapses them.)"""
    return "\\" + text if text.startswith(("#", ">")) else text


def _line(line: ShoppingLine, currency: str) -> str:
    unit = f" {line.unit}" if line.unit else ""
    text = f"- {line.name} ×{line.quantity}{unit} ({status_words(line.status)})"

    if line.est_cost_minor is not None:
        text += f" — est. {format_amount(line.est_cost_minor, currency)}"

    if line.paid_minor is not None:
        text += f", paid {format_amount(line.paid_minor, currency)}"

    if line.contains:
        text += f" [{', '.join(labels.as_list(line.contains))}]"

    return text


def shopping_list(result: ShoppingList) -> str:
    """The list grouped by who's buying, with estimates (and what's been paid)."""
    cur = result.currency
    lines = [f"# Shopping list — {result.title}", ""]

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

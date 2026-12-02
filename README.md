# eventer-mcp

A **multi-user MCP server for planning group events** — guests, invites, who brings what, a shopping
list with cost estimates, a private Secret Santa, and fair shared expenses with settle-up.
Use it from Claude Desktop / Claude Code, or as the tool layer of an AI event agent.

> Work in progress — see [`docs/PLAN.md`](docs/PLAN.md). Full write-up, demo GIF and install via
> `uvx` arrive with the first release (milestone M7).

## What works today

| Area | Tools |
|---|---|
| Events & invites | `create_event`, `list_my_events`, `get_event`, `update_event`, `create_invite`, `join_event` |
| Guests | `list_guests`, `update_my_membership`, `remove_guest` |
| Items & shopping | `add_item`, `update_item`, `claim_item` (sets your total; 0 = drop), `mark_item_done`, `reopen_item`, `delete_item`, `shopping_list` |
| Expenses & settle-up | `add_expense` (fair split by labels), `update_expense`, `delete_expense`, `list_expenses`, `record_payment`, `delete_payment`, `settle_up` |
| Secret Santa (optional) | `santa_setup`, `santa_status`, `set_santa_participation`, `set_santa_wishlist`, `santa_draw`, `santa_reset`, `my_santa_target` |

Coming: resources + prompt (M5), hosted HTTP + Postgres (M6).

## Design highlights

- **Identity from the connection, never from tool arguments.** Each user has a personal token; the model
  can't "act as" someone else. Over HTTP, a request without a valid token is refused (fail closed).
- **Privacy by default.** Non-members get "not found" (no probing of ids); notes are visible only to the
  host and the guest; Secret Santa pairs are never returned to anyone but the giver. Tests draw two different circles and check that
  every tool shows every user (host included) exactly the same; and when someone leaves after the draw, a fresh
  circle is drawn that provably doesn't depend on the old one, so nobody learns a pair from how their own target changed.
- **Race-safe by design.** Claiming the last bottle or the last invite spot is decided under a lock
  (lock, refresh, then check) — proven with a two-thread test that fails against the naive code.
- **Exact money.** Integer agorot, strict parsing (`"12,50"` is refused, never guessed), and one
  largest-remainder split algorithm so shares always add up to the last agora.
- **Fair splitting.** Expenses say what they contain (`alcohol`, `meat`, ...) and people say what they don't
  consume, so vegetarians don't pay for the meat and non-drinkers don't pay for the wine. Settle-up turns
  everything into a short list of transfers (greedy: never more than people − 1), property-tested.
- **Layered:** thin MCP tools → services (rules + permissions) → pure algorithms → SQLModel.

## Try it locally (development)

Requires [uv](https://docs.astral.sh/uv/) and Python 3.12.

```bash
uv sync
uv run pytest                                   # ~270 tests
uv run eventer-mcp user create --name George    # prints a personal token once
```

Claude Desktop (`Settings → Developer → Edit Config`):

```json
"eventer": {
  "command": "uv",
  "args": ["--directory", "/path/to/eventer-mcp", "run", "eventer-mcp"],
  "env": { "EVENTER_TOKEN": "<token from user create>" }
}
```

Without `EVENTER_TOKEN`, a local user "Me" is created automatically.

## Tech

Python 3.12 · official MCP Python SDK v2 (`MCPServer`) · SQLModel + SQLite (Postgres when hosted) ·
pytest + Hypothesis · ruff · pyright · GitHub Actions on Ubuntu and Windows.

## License

MIT

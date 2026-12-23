# eventer-mcp

[![CI](https://github.com/fonorist/eventer-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/fonorist/eventer-mcp/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

**Multi-user event planning for AI agents.** An MCP server that lets Claude (or your own agent) run a
group event for several people at once: guests and invites, who brings what, a shopping list with cost
estimates, a private Secret Santa, and fair shared expenses with a settle-up plan.

Every person has their own token, so the server always knows *who* is asking: the host can remove a
guest, a guest can't; Dana sees her Santa target, nobody else ever does.

![Demo: George and Dana plan a party in Claude Desktop](docs/images/demo.gif)

What happens in the demo (Claude Desktop, one server entry per person):

```text
George: Plan a New Year party at my place on Dec 31, budget 1500 shekels. Add 3 bottles of wine,
        1.5 kg of meat and a big salad, and make an invite code.
Claude: Done. Guests join with code R3NN6QHM. The list comes to about ₪315, leaving ₪1,185 of the
        budget. The wine is marked as alcohol and the meat as meat.
Dana:   Join the party with that code. I'm vegetarian, and I'll bring the salad.
Claude: Dana has joined and is bringing the salad. As a vegetarian she won't pay toward the meat.
George: I paid 480 for the meat and 120 for the wine. Who owes what?
Claude: Dana owes George ₪60: the meat is George's alone, the wine is split between the two of them.
```

## Contents

- [Quick start (Claude Desktop)](#quick-start-claude-desktop)
- [What it can do](#what-it-can-do)
- [Hosted mode (HTTP)](#hosted-mode-http)
- [Architecture](#architecture)
- [Design decisions](#design-decisions)
- [Quality](#quality)
- [Development](#development)

## Quick start (Claude Desktop)

You need [uv](https://docs.astral.sh/uv/getting-started/installation/). Nothing else: no database to
set up, no account.

Open Claude Desktop → **Settings → Developer → Edit Config** and add the server:

```json
{
  "mcpServers": {
    "eventer": {
      "command": "uvx",
      "args": ["eventer-mcp"]
    }
  }
}
```

> Before the first PyPI release, use `"args": ["--from", "git+https://github.com/fonorist/eventer-mcp", "eventer-mcp"]`.

The config file lives at:

| OS | Path |
|---|---|
| Windows | `%APPDATA%\Claude\claude_desktop_config.json` |
| macOS | `~/Library/Application Support/Claude/claude_desktop_config.json` |

Restart Claude Desktop and ask: *"Plan a dinner for 6 next Friday"*. On first run the server creates a
local user ("Me") and a SQLite file at `~/.eventer-mcp/eventer.db` (Windows:
`%USERPROFILE%\.eventer-mcp\eventer.db`).

### Try it with several people on one computer

Create a user per person; each command prints that person's token **once**:

```bash
uvx eventer-mcp user create --name George
uvx eventer-mcp user create --name Dana
```

Then add one server entry per person, each with its own token:

```json
{
  "mcpServers": {
    "eventer-host": { "command": "uvx", "args": ["eventer-mcp"], "env": { "EVENTER_TOKEN": "etk_..." } },
    "eventer-dana": { "command": "uvx", "args": ["eventer-mcp"], "env": { "EVENTER_TOKEN": "etk_..." } }
  }
}
```

Now say *"As George, create a party and an invite. As Dana, join it and claim the wine."* Claude uses
the right server for each person, and the permission rules apply as if they were two real people.
(Because one chat plays everyone, *you* see all the answers, Dana's Santa target too. The host's tools
never return it.)

Other user commands: `eventer-mcp user list` (ids and names, never tokens) and
`eventer-mcp user rotate-token --id usr_...` (new token; the old one stops working at once).

## What it can do

32 tools, 2 resources and 1 prompt.

| Area | Tools |
|---|---|
| Events & invites | `create_event`, `list_my_events`, `get_event`, `update_event`, `create_invite`, `join_event` |
| Guests | `list_guests`, `update_my_membership`, `leave_event`, `remove_guest` |
| Items & shopping | `add_item`, `update_item`, `claim_item` (sets your total; 0 = drop), `mark_item_done`, `reopen_item`, `delete_item`, `shopping_list` |
| Expenses & settle-up | `add_expense`, `update_expense`, `delete_expense`, `list_expenses`, `record_payment`, `delete_payment`, `settle_up` |
| Secret Santa | `santa_setup`, `santa_status`, `set_santa_participation`, `set_santa_wishlist`, `santa_draw`, `santa_reset`, `my_santa_target` |
| Health | `ping` |

- **Resources:** `event://{event_id}/summary` and `event://{event_id}/shopping-list` (Markdown pages).
- **Prompt:** `plan_event(what?, when?)` starts a planning conversation.
- `get_event` gives the event at a glance: items by status, estimate vs. budget, money spent, *your*
  balance and the Santa status.

Every tool returns structured output plus a one-line summary, has read-only / destructive annotations,
and turns a refused action into an error that says how to fix it ("Only 1 bottle left to claim").

## Hosted mode (HTTP)

The same server runs as a web service for many users, for example as the tool layer of a chat agent
(this repo's first real user is a Telegram party agent).

```bash
eventer-mcp run --transport http
```

- **Auth:** every request needs `Authorization: Bearer <token>`. No token or an unknown one → 401.
  Unlike stdio, there is no fallback user.
- **Creating users:** `POST /admin/users` with header `X-Admin-Key` and `{"name": "Dana"}` →
  `{user_id, name, token}`. Plain HTTP, not an MCP tool, so no model can create users or see tokens.
  Off unless `EVENTER_ADMIN_KEY` (32+ characters) is set.
- **Forgetting users:** `POST /admin/users/{user_id}/forget` (same key) ends the user's access for
  good (their token dies first and can never be replaced) and takes them out of every event they're
  a guest in. It doesn't erase them: their name and money stay in the books, so the others still see
  who owes whom. Refused with nothing changed while they host an event. Errors carry a `code`.
- **Health:** `GET /health` (no token, no database) for keep-alive pings.
- **Transport:** stateless Streamable HTTP with JSON responses, so any number of instances can serve.

Settings (environment variables; see [`.env.example`](.env.example)):

| Variable | What it does |
|---|---|
| `DATABASE_URL` | Postgres (e.g. `postgresql://...?sslmode=require`) or SQLite. Required on a public host. |
| `EVENTER_ADMIN_KEY` | Turns on `POST /admin/users`. At least 32 characters. |
| `EVENTER_ALLOWED_HOSTS` | Public host name(s), comma-separated. Required on a public host. |
| `HOST`, `PORT` | Default `127.0.0.1:8000` (only this computer can connect). |
| `EVENTER_TOKEN` | stdio only: act as this user. |

The server checks its settings *before* touching the database and refuses to start with a clear
one-line error when something is unsafe (a public host without a database or allowed-hosts list, a
short admin key).

### Docker

```bash
docker build -t eventer-mcp .
docker run -p 8000:8000 \
  -e EVENTER_ADMIN_KEY -e EVENTER_ALLOWED_HOSTS="localhost:*" \
  -e DATABASE_URL=sqlite:////home/eventer/eventer.db \
  eventer-mcp
```

Two-stage image, runs as a non-root user, has a health check. Deployed the same way on Render, with
Neon Postgres. Database tables are created and updated by Alembic migrations at startup.

Check a running server end to end (two users, one event, an invite and a claim):

```bash
EVENTER_ADMIN_KEY=... uv run python scripts/smoke_http.py http://localhost:8000
```

## Architecture

```mermaid
flowchart TD
    A["Claude Desktop / Claude Code<br/>(stdio, one local user)"] --> T
    B["Agent backend, e.g. Telegram bot<br/>(HTTP + Bearer token per person)"] --> H
    H["http_app.py<br/>token → user, allowed hosts, admin routes"] --> T
    T["tools/ - MCP layer<br/>parse args, call a service, map errors, build output"] --> S
    I["identity.py<br/>who is calling? (never from tool args)"] -.-> T
    S["services/ - business rules + permissions<br/>service(session, actor_id, ...)"] --> G
    S --> D
    G["algorithms/ - pure functions<br/>santa draw, split, settle-up"]
    D[("models.py + db.py<br/>SQLModel · SQLite or Postgres · Alembic")]
```

- **tools/** is thin: no rules live there. **services/** don't import MCP, so another Python app can
  call them directly. **algorithms/** have no database and no I/O, so they're easy to test with
  random inputs.
- One database transaction per tool call. Every change that could race (the last bottle, the last
  invite spot, two edits of one expense) takes a row lock first, then re-reads, then checks.

## Design decisions

**Identity comes from the connection, never from tool arguments.** There is no `user_id` parameter
anywhere, so a model can't "act as" someone else, even by mistake. Over HTTP the token decides; over
stdio the `EVENTER_TOKEN` of the process does. Tokens are random (`etk_` + 32 bytes), shown once,
stored only as a SHA-256 hash, and can be rotated.

**Privacy by default.** Someone who isn't a member gets "event not found", not "forbidden", so event
ids can't be probed. Notes are visible only to the host and that guest. Wrong invite codes are limited
to 10 per hour per user.

**Secret Santa pairs never leak, not even to the host.** Each person learns only whom *they* give to.
The test for this doesn't search outputs for names: it draws two *different* circles and checks that
every read tool and resource shows every user exactly the same thing in both worlds. If a pair leaked
anywhere (a field, an error message, a count), the two worlds would differ. When someone leaves after
the draw, a fresh circle is drawn that provably doesn't depend on the old one, so nobody can work out a
pair from how their own target changed.

**Exact money.** Amounts are integer agorot (1/100 of a shekel) with a currency. Input like `"340"`,
`"12.50"` or `"1,500"` is parsed with `Decimal`; an ambiguous `"12,50"` is refused, never guessed.
One largest-remainder split is used everywhere, so shares always add up to the last agora.

**Fair splitting.** Items and expenses say what they contain (`meat`, `fish`, `pork`, `alcohol`,
`dairy`), and people say what they don't consume. The vegetarian doesn't pay for the steak, the
non-drinker doesn't pay for the wine. Shares are fixed when an expense is added (like Splitwise), and a
guest who leaves stays in the books until they're even.

**Settle-up in few transfers.** Balances turn into a plan with at most *people − 1* transfers
(largest debtor pays largest creditor, ties broken by id, so the same input always gives the same plan).

**No LLM calls inside the server.** The server is deterministic: it stores, checks and calculates. The
model talks. That keeps it cheap, testable and usable from any agent.

## Quality

- **600+ tests**, ~99% coverage. CI runs lint, format, type checks and the tests on Ubuntu and
  Windows, the whole suite again on Postgres 16, and builds and smoke-tests the Docker image.
- **Property tests (Hypothesis)** for the algorithms: shares always sum to the amount, settle-up always
  ends with everyone at zero, the Santa draw is always one circle with no one drawing themselves.
- **Race tests** run two real requests at the same moment (threads, and 4 real processes for
  migrations), on SQLite and on Postgres.
- **Tests of the tests:** for every race or bug test, the buggy code was put back on purpose to confirm
  the test fails.
- **Tool quality test:** fails if any tool, parameter, resource or prompt is missing a description or
  annotations.

## Development

```bash
git clone https://github.com/fonorist/eventer-mcp && cd eventer-mcp
uv sync
uv run pytest                     # all tests (in-memory SQLite)
uv run ruff check && uv run ruff format --check && uv run pyright
uv run mcp dev src/eventer_mcp/app.py   # MCP Inspector
```

Run the tests on Postgres too: `EVENTER_TEST_POSTGRES_URL=postgresql://... uv run pytest`.
**Use a throwaway database: the tests empty its tables.**

Read more: [`docs/EVENT_MCP_BRIEF.md`](docs/EVENT_MCP_BRIEF.md) (the product),
[`docs/PLAN.md`](docs/PLAN.md) (architecture and task log), [`CLAUDE.md`](CLAUDE.md) (rules for AI
pair programming in this repo).

## Tech

Python 3.12 · official MCP Python SDK v2 (`MCPServer`) · SQLModel + Alembic · SQLite / Postgres
(psycopg 3) · uvicorn · pytest + Hypothesis · ruff · pyright · Docker · GitHub Actions · Render + Neon

## License

MIT

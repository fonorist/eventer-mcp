# eventer-mcp — notes for Claude Code

Multi-user MCP server for planning group events (guests, who-brings-what, shopping list, Secret Santa, expenses).
Read `docs/PLAN.md` (architecture + task list) and `docs/EVENT_MCP_BRIEF.md` (scope, tools, data model) first.
George writes this code with you and must be able to explain every line in interviews: explain non-obvious choices briefly.

## Commands
- `uv sync` — install
- `uv run pytest` — tests (`--cov=eventer_mcp` for coverage)
- `uv run ruff check . && uv run ruff format .` — lint + format
- `uv run pyright` — types
- `uv run mcp dev src/eventer_mcp/app.py` — MCP Inspector. It doesn't pass your shell's EVENTER_TOKEN on: add it in the Inspector's server settings (env rows), or it acts as the local user "Me"
- `EVENTER_TOKEN=<token> uv run python scripts/check_server.py [event_id]` — the real server as a real user
- `uv run eventer-mcp run --transport stdio|http` — run server (http: 127.0.0.1:8000/mcp, bearer token required)
- `uv run eventer-mcp user create --name <n>` / `user list` / `user rotate-token --id <usr_...>` — manage users (tokens printed once)
- `uv run alembic revision --autogenerate -m "what changed"` — new migration after changing `models.py` (read the file it makes; the server applies it at startup). `uv run alembic check` = is a migration missing? (both use DATABASE_URL, or the local SQLite file)
- Tests on Postgres too (Docker): `docker run -d --name eventer-pg -e POSTGRES_PASSWORD=dev -p 5432:5432 postgres:16`, then `EVENTER_TEST_POSTGRES_URL=postgresql+psycopg://postgres:dev@localhost:5432/postgres uv run pytest` (it WIPES that database)
- The hosted image locally: `docker build -t eventer-mcp .` then `docker run --rm -p 8000:8000 -e EVENTER_ADMIN_KEY=<key> -e EVENTER_ALLOWED_HOSTS="localhost:*" -e DATABASE_URL=sqlite:////home/eventer/eventer.db eventer-mcp` (a public HOST refuses to start without DATABASE_URL: name the throwaway SQLite file on purpose)
- `EVENTER_ADMIN_KEY=<key> uv run python scripts/smoke_http.py <url>` — smoke test a RUNNING HTTP server (container or hosted): two new users edit one event (leaves `smoke-*` users behind)
- HTTP extras: `GET /health` (no auth); `POST /admin/users` with header `X-Admin-Key: $EVENTER_ADMIN_KEY`, body `{"name": "Dana"}` → `{user_id, name, token}` (endpoint off unless the key is set, ≥32 chars); `POST /admin/users/{user_id}/forget` (same header) → their token dies first in its own transaction (`users.end_access`, sets `forgotten_at`; 409 + nothing changed if they host an event), then they leave every event they're a guest in (`guests.leave_all`); safe to repeat. Admin errors are `{error, code}`: programs read `code`

## SDK version — important
We use the official MCP Python SDK **v2** (`mcp>=2.3,<3`), class `MCPServer` from `mcp.server`.
v1 code (`from mcp.server.fastmcp import FastMCP`) is outdated — do not use it. Check https://py.sdk.modelcontextprotocol.io/ for exact syntax.

## Rules
- Layers: `tools/` (thin MCP layer) → `services/` (logic + permissions, no MCP imports) → `algorithms/` (pure functions) → `models.py`/`db.py`.
- Tools and resources never check permissions or query the database themselves: one service call inside `run_tool` / `run_resource`, then build the schema / Markdown. If they need more data, the service returns it (the "at a glance" reads live in `services/overview.py`, so `events.py` stays plain CRUD).
- Services take `(session, actor_id, ...)`. Identity comes from `identity.current_user_id()`, **never from a tool argument**.
- Service helpers WITHOUT `actor_id` (`net_of`, `claimed_total`, `item_stats`, ...) don't check permissions: call them only after a membership check (`require_member` or a service that does it).
- Changing an item or its claims: lock the item first (`items._lock`: UPDATE + refresh), THEN read and check. Never decide on a copy loaded before the lock.
- Writes that `remove_guest` cleans up (the membership row itself, the person's Santa entry, their claims) re-check membership UNDER its lock: `_perms.require_member_locked` (or `lock_membership`), else they can land after a removal. Lock order everywhere = remove_guest's: Santa lock → membership → items (so in Santa services, after `_lock(config)`). Money (expenses, payments) and items stay in the books by design and need no re-check. Race tests: `tests/services/test_removal_races.py::during_removal`. Leaving (`leave_event`, `leave_all`) goes through the SAME `guests._drop_member` as `remove_guest` (final; `RemovedGuest.left_themselves` only changes join_event's message) - never a second copy of the removal steps.
- Project 2 matches some refusal texts word for word (e.g. join_event's "The host removed you from this event, so you can't rejoin it."; its `front.REFUSALS`): change those only together with Project 2.
- Group/identify people by user id, never by display name (names aren't unique).
- Money = integer agorot + currency. Never floats. Parse only via `money.parse_amount` (refuses ambiguous commas, caps the size).
- Consumption labels live only in `labels.py` (enum + help text); add a label there and nowhere else.
- Money splits use `algorithms/split.py` only (one rounding rule).
- Every change to the tables in `models.py` needs a migration (`migrations/versions/`); `tests/unit/test_migrations.py` fails until there is one. A migration never imports from `models.py` (it must stay frozen). `db.init_db` runs all migrations in ONE transaction under a lock (Postgres advisory lock, SQLite `BEGIN IMMEDIATE`) - don't commit inside a migration. On SQLite foreign keys are OFF while migrating (so Alembic's table rebuilds work) and checked at the end: a migration that leaves a NEW broken link is rolled back (`MigrationFailed`); links already broken before are only logged.
- Database differences: Postgres returns `SUM(...)` as a `Decimal` - wrap sums in `int(...)`. Write SQL with `text("... :name")` parameters, never a driver's own `?`.
- The Docker image gets only what `.dockerignore` allows (an allow-list, so `.env` can never slip in). A new top-level file the app needs at runtime goes into `.dockerignore` AND the Dockerfile.
- Database URLs: hosts' driverless `postgresql://` / `postgres://` URLs get psycopg 3 in `db.make_engine` - never add psycopg2.
- Race tests take the `race_engine` fixture: they then run on a SQLite file AND on Postgres (CI), where requests really run in parallel.
- Length limits live once in `models.py` (`NAME_MAX`, `DIETARY_MAX`, ...); services import them, never redefine them.
- No `assert` for real checks (`python -O` removes them): use `if ...: raise`.
- Non-members get "not found", not "forbidden".
- Secret Santa pairs are never returned except giver → own receiver. Not even to the host. Not in errors.
  Also not by INFERENCE: a change that alters someone's target must not let them work out another pair
  (that's why leaving after the draw = fresh circle, never a small repair). Prove it by comparison tests.
- Errors: raise `DomainError` subclasses in services; tools turn them into actionable `ToolError` messages.
- Every new service function gets tests (happy path + permission check). Algorithms get hypothesis property tests.
- Test layout - every test has three blocks, each marked with a comment:
  `# Arrange` (set up), `# Act` (do ONE thing), `# Assert` (check). Leave out a block that would
  be empty (e.g. no Arrange when inputs come from parametrize). For expected errors use
  `# Act + Assert` with `pytest.raises`.
- Several independent checks in one test: prefer comparing a whole object (`assert settings ==
  Settings(...)`, one assert, full diff). Otherwise use soft asserts so all failures are reported:
  `from pytest_check import check` then `with check: assert ...` (like JUnit's assertAll).
- Never commit secrets, tokens or `*.db`. Use `.env` (see `.env.example`).
- Don't publish, deploy or create accounts without George's explicit OK.
- Work one task from `docs/PLAN.md` at a time; tick it only when its ✅ check really passed (incl. manual Claude Desktop checks and merges).
- Race/bug-reproduction tests: confirm they FAIL against the naive code (mutation check) before trusting them.
- On Windows the working tree is CRLF; when inspecting from Linux use `git -c core.autocrlf=true status`.

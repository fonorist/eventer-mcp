# eventer-mcp — Architecture, Setup & Task Plan

> Companion to `EVENT_MCP_BRIEF.md` (the *what*). This file is the *how* and the *order*.
> Put a copy in the repo as `docs/PLAN.md`. Tick tasks as you go.
> Agreed 2026-11-23. Pace: evenings ~2.5 h, ~6 evenings/week. Target: ~Dec 25 (was Dec 15; since 2026-12-07 in parallel with Project 2).

---

## 0. Decisions (2026-11-23)

| Topic | Decision |
|---|---|
| Name | `eventer-mcp` (PyPI free). Tagline: "multi-user event planning for AI agents". Registry: `io.github.<you>/eventer-mcp` |
| Primary consumer | Project 2 backend. Secondary: you + recruiters in Claude Desktop. Guests never call MCP directly. |
| Scope | All 4 modules. Order: events → items → **Santa → expenses** |
| Identity | Per-user bearer tokens. P2 creates a user per guest (admin endpoint) and calls with that guest's token. |
| First run | Local stdio mode auto-creates a default user + SQLite file. Zero setup for recruiters. |
| Code | `D:\projects\eventer-mcp` (PyCharm project) → GitHub. You implement with Claude Code. |
| Hosting | **Render (web service, free) + Neon (Postgres, free)** — decided 2026-12-06 (task 6.0). Nothing host-specific in code: Dockerfile + `DATABASE_URL`. |
| Order | ~~Finish P1 fully before P2~~ → since 2026-12-07 **in parallel**: P1 does what P2 needs first (6.2–6.4), publish (M7) after P2's launch. |
| SDK | **Official MCP Python SDK v2** (`mcp>=2.3,<3`, class `MCPServer`). Not the separate `fastmcp` package. |

**Important (checked 2026-11-23):** `pip install mcp` now gives SDK **v2**. `FastMCP` was renamed `MCPServer`.
Most tutorials and Claude's training data show v1 code (`from mcp.server.fastmcp import FastMCP`) — **don't copy v1 snippets**.
Use the v2 docs: https://py.sdk.modelcontextprotocol.io/ (Tools, Structured Output, Handling errors, Testing, Authorization, Deploy).

---

## 1. Architecture

### 1.1 Layers

```
 Claude Desktop / Claude Code / Project 2 backend   (MCP clients)
        │ stdio (local)          │ Streamable HTTP + Bearer token (hosted)
        ▼                        ▼
 ┌─────────────────────────────────────────────────────────────┐
 │ tools/  (MCP layer)   thin: arg parsing, call service,      │
 │                       map errors → ToolError, build output  │
 │ identity.py           "who is calling?" → user_id           │
 ├─────────────────────────────────────────────────────────────┤
 │ services/  (business logic)  permissions + rules            │
 │   every function: service(session, actor_id, ...)          │
 │   no MCP imports → Project 2 can import it directly         │
 ├─────────────────────────────────────────────────────────────┤
 │ algorithms/  pure functions: santa_draw, split, settle_up   │
 │   no DB, no I/O → unit + property tests                     │
 ├─────────────────────────────────────────────────────────────┤
 │ models.py + db.py   SQLModel tables; SQLite local,          │
 │                     Postgres hosted (DATABASE_URL)          │
 └─────────────────────────────────────────────────────────────┘
```

### 1.2 How one call flows ("I'll bring the wine")

1. Claude calls tool `claim_item(item_id="itm_4f9k2a", quantity=2)`.
2. `tools/items.py` asks `identity.current_user_id()` → `usr_x7…` (never from tool args).
3. Calls `services.items.claim_item(session, actor_id, item_id, 2)`.
4. Service checks: item exists, actor is a member of the event, quantity not over what's left → writes `Claim`.
5. Tool returns a Pydantic model (structured output) + a one-line summary.
6. Any `DomainError` → `ToolError` with a fix-it message ("Only 1 bottle left to claim").

### 1.3 Identity (the main interview topic)

| Mode | How the user is found |
|---|---|
| **stdio** (local) | Env `EVENTER_TOKEN` → user. If not set → get-or-create a default local user ("Me"). Demo trick: two Claude Desktop entries ("eventer-host", "eventer-dana") with different tokens = two users on one PC. |
| **HTTP** (hosted) | SDK `TokenVerifier` reads `Authorization: Bearer …`, looks up the token hash → returns `AccessToken(client_id=user_id)`. Tools read it with `get_access_token()`. The stdio fallback is **disabled** in HTTP mode. |
| **Tests** | In-memory client skips auth → `identity.override(user_id)` context manager for tests only. |

- Tokens: `secrets.token_urlsafe(32)` with prefix `etk_`; store only SHA-256 hash; show once.
- Users are created by CLI (`eventer-mcp user create --name Dana`) or, for P2, an admin HTTP endpoint protected by `EVENTER_ADMIN_KEY` (M6). `join_event` does **not** create users or tokens.
- Non-members get "Event not found" (not "Forbidden") so event IDs don't leak.
- Note from SDK docs: auth only protects HTTP; stdio security = whoever launched the process.

### 1.4 Data & conventions

- Data model: see brief §7 (unchanged).
- IDs: prefix + 6 random lowercase base32 chars: `usr_`, `evt_`, `itm_`, `exp_`, `pay_`. Invite codes: 8 chars (~10¹², hard to brute-force), uppercase, no look-alikes (no 0/O/1/I). Default expiry: until the day after the event (min 30, max 365 days); moving the event later extends active codes.
- Money: integer agorot + currency (default `ILS`), 64-bit columns, max 10,000,000 per amount. Input accepts `"340"`, `340`, `"12.50"`, `"1,500"` → parsed with `Decimal`; a comma anywhere but a thousands position (`"12,50"`) is refused, never guessed. Output gives both `amount_minor` and `"₪340.00"`.
- Dates: ISO `YYYY-MM-DD`; timestamps stored UTC.
- DB: sync SQLModel engine. Local default path: `%USERPROFILE%\.eventer-mcp\eventer.db` (via `platformdirs` or `Path.home()`), override with `DATABASE_URL`. Tables via `create_all` until M6, then Alembic.
- Errors (`errors.py`): `NotFound`, `Forbidden`, `Conflict`, `InvalidInput`, `Unauthenticated` → all subclass `DomainError`.
- Items: status (open / partly_claimed / claimed / done) is derived from claims + `done_at`, never stored. `claim_item(N)` SETS the caller's total. Every change to an item or its claims: lock (UPDATE `updated_at`) → refresh → check → write.
- Consumption labels (`labels.py`): `meat, fish, pork, alcohol, dairy`; items `contains`, members `excludes`; item `pork` implies `meat`. Stored as text, so a new label = one enum line.
- Money splits: `algorithms/split.py` (largest remainder, exact to the agora) — shopping-list estimates now, expenses in M4.

### 1.5 Repo layout

✅ = exists, the rest is planned.

```
eventer-mcp/
├─ pyproject.toml ✅       deps, [project.scripts] eventer-mcp = "eventer_mcp.cli:main", ruff/pyright/pytest/coverage config
├─ README.md ✅  LICENSE ✅  CLAUDE.md ✅  .gitignore ✅  .env.example ✅
├─ docs/  PLAN.md ✅  EVENT_MCP_BRIEF.md ✅  images/demo.gif (M7; the architecture diagram is Mermaid in README.md)
├─ alembic.ini ✅          for the `alembic` CLI only (new migrations); the server configures Alembic in code
├─ Dockerfile ✅  .dockerignore ✅   the hosted image (uv build stage → slim non-root runtime); server.json (M7)
├─ .github/workflows/ci.yml ✅
├─ src/eventer_mcp/
│  ├─ app.py ✅            build_server(): MCPServer with every tool, resource and the prompt
│  ├─ cli.py ✅            run --transport stdio|http, user create | list | rotate-token
│  ├─ runtime.py ✅        settings + transport + engine, built by cli.py before serving
│  ├─ config.py ✅  db.py ✅  models.py ✅  schemas.py ✅  errors.py ✅
│  ├─ ids.py ✅  money.py ✅  tokens.py ✅  identity.py ✅  labels.py ✅  ratelimit.py ✅
│  ├─ http_app.py ✅      HTTP mode: token check (401), allowed hosts, stateless Streamable HTTP
│  ├─ admin.py ✅         HTTP-only routes: GET /health, POST /admin/users (X-Admin-Key)
│  ├─ migrations/ ✅      Alembic: env.py, versions/0001_initial_tables.py (run by db.init_db at startup)
│  ├─ tools/      _run.py ✅  _hints.py ✅  _markdown.py ✅ (resource pages)  events.py ✅  items.py ✅
│  │              santa.py ✅  expenses.py ✅  resources.py ✅ (+ prompt)
│  ├─ services/   _perms.py ✅  _validate.py ✅  users.py ✅  events.py ✅  invites.py ✅  guests.py ✅
│  │              items.py ✅  shopping.py ✅  santa.py ✅  expenses.py ✅  balances.py ✅
│  │              overview.py ✅ (the event at a glance: get_event + summary resource)
│  └─ algorithms/ split.py ✅  santa.py ✅  settle.py ✅
├─ scripts/check_server.py ✅   talk to the REAL server as a real user (passes EVENTER_TOKEN on; report() tested)
├─ scripts/smoke_http.py ✅     smoke test of a RUNNING HTTP server (container / hosted URL): two users, one event
└─ tests/
   ├─ conftest.py ✅        safety net (in-memory DB), engine/session fixtures
   ├─ unit/ ✅  algorithms/ ✅  services/ ✅ (helpers.py, shared fixtures)  e2e/ ✅ (harness.py: real tokens)
```

---

## 2. Setup & technologies

| Tool | What it's for | Notes |
|---|---|---|
| Python 3.12 | language | installed by uv |
| uv | installs packages, runs project, builds package | `winget install astral-sh.uv` |
| `mcp` (SDK v2) | the MCP server | `uv add "mcp[cli]>=2.3,<3"` |
| SQLModel | DB tables as Python classes | `uv add sqlmodel` |
| psycopg | Postgres driver | M6 only: `uv add "psycopg[binary]"` |
| pytest, anyio, hypothesis, pytest-cov | tests (SDK tests are async → anyio) | `uv add --dev …` |
| ruff | lint + format | |
| pyright | type check (basic mode) | |
| GitHub Actions | runs checks on every push | |
| Node.js LTS | needed by MCP Inspector (`npx`) | `uv run mcp dev …` opens Inspector |
| Claude Desktop | real end-to-end test | config: `%APPDATA%\Claude\claude_desktop_config.json` |
| Claude Code | your pair programmer | reads `CLAUDE.md` + `docs/PLAN.md` |
| Docker Desktop | build the hosting image | M6 only |

Exact syntax for MCP things (annotations, structured output, `ToolError`, running stdio/HTTP, `TokenVerifier`) → check the v2 docs page when you reach that task; don't trust memory.

---

## 3. Tasks

Each task ≈ 30–90 min. ✅ = done-when check. Tasks marked **[OK]** need your explicit go-ahead (they use your accounts).
After each session: commit, push, CI green, add 2 lines to `PROJECT_MEMORY.md` progress log.

### M0 — Setup & skeleton (2 sessions, → Nov 25)

- [x] **0.1 Install tools.** Git, uv, Node LTS, Claude Desktop, Claude Code. Create GitHub repo `eventer-mcp` (public, MIT). ✅ `uv --version`, `node -v`, `git --version` work.
- [x] **0.2 Scaffold.** `uv init --package eventer-mcp` (src layout); add deps above; ruff/pyright/pytest config in `pyproject.toml`; `.gitignore` (incl. `.env`, `*.db`); `.env.example`; LICENSE; copy `CLAUDE.md` + `docs/PLAN.md` + `docs/EVENT_MCP_BRIEF.md`. ✅ `uv run pytest` runs one dummy test.
- [x] **0.3 Hello server.** `app.py` with `MCPServer("eventer")` + a `ping` tool; `cli.py` with `run --transport stdio`. ✅ `ping` works in MCP Inspector.
- [x] **0.4 First e2e test.** `tests/e2e/test_ping.py` using the in-memory `Client` (see Testing docs). ✅ passes.
- [x] **0.5 CI.** `.github/workflows/ci.yml`: `uv sync` → `ruff check` → `ruff format --check` → `pyright` → `pytest --cov` (fails under 80% for the whole package; since M5 also a separate ≥ 80% check on services + algorithms). Run on ubuntu + windows. Protect `main`: merge via PR only when CI is green. ✅ green on GitHub.
- [x] **0.6 Claude Desktop.** Add `eventer` to the config (`uv --directory <repo> run eventer-mcp run`). ✅ Claude calls `ping`.

### M1 — Events, identity, invites (3 sessions, → Nov 28) ✅ done Nov 30 (PR #1 merged)

- [x] **1.1 Foundations.** `config.py` (env settings), `db.py` (engine, session, `create_all`), `ids.py`, `money.py` (+ unit tests: `"12.5"`→1250, rejects negatives/3 decimals), `errors.py`. ✅ tests pass.
- [x] **1.2 Models.** `User`, `Event`, `Invite`, `Membership`. ✅ tables created in a test SQLite DB.
- [x] **1.3 Identity.** `tokens.py` (make + hash), `services/users.py` (create, find by token, get-or-create local user), `identity.py` (stdio rules + test override), CLI `user create --name`. ✅ tests: right user from token; unknown token rejected; local user auto-created once.
- [x] **1.4 Event services.** `create_event`, `list_my_events`, `get_event`, `update_event`; `_perms.py` (`require_member`, `require_host`). ✅ tests incl. non-member → NotFound, guest can't update.
- [x] **1.5 Invites & guests services.** `create_invite`, `join_event` (expiry, max uses, joining twice is harmless), `list_guests`, `update_my_membership`, `remove_guest`. ✅ tests.
- [x] **1.6 Tools** (≈1.5–2 h; can split into A + B).
  - [x] **1.6a Tools + tests** (≈1 h).
    - `schemas.py`: Pydantic output models for the 9 tools (built *inside* the transaction).
    - `tools/events.py`: `create_event`, `list_my_events`, `get_event`, `update_event`, `create_invite`, `join_event`, `list_guests`, `update_my_membership`, `remove_guest`.
    - Each tool: docstring written for the model (what it does + when to use it), annotations (read-only for list/get, destructive for `remove_guest`), structured output + one-line summary ("Created *New Year party* on 2026-12-31 (evt_k3x9pa). You're the host.").
    - One `session_scope` per call; identity via `identity.current_user_id(transport=…)`.
    - Errors: `DomainError` → `ToolError` with the same message; raw `IntegrityError` (e.g. two simultaneous joins) → Conflict "please try again".
    - e2e tests (in-memory `Client`, `identity.override` for two users): scenario 1–2 flow, permission errors reach the model as `is_error`, annotations present.
    - ✅ all checks green; reviewed and committed.
  - [x] **1.6b Claude Desktop + merge** (≈45 min).
    - Delete local DB; `user create` George + Dana; two config entries `eventer-host` / `eventer-dana` with their `EVENTER_TOKEN`s.
    - Run scenarios 1–2 for real; fix tool descriptions/messages Claude misreads.
    - ✅ scenarios 1–2 work; PR `m1-events` → `main` green on Ubuntu + Windows; merged = **M1 done**.

### M2 — Items & shopping list (2 sessions, → Dec 1) ✅ done (PR #2 merged; Claude Desktop check passed in 5.3 on 2026-12-06)

- [x] **2.1 Item services.** Models `Item`, `Claim`; `add_item` (warn on same name), `claim_item` (partial, no over-claim), `unclaim_item` (later folded into `claim_item(0)`), `mark_item_done`, `delete_item`. ✅ tests incl. permissions.
- [x] **2.2 Shopping list.** Group by assignee or category, `only_open`, estimated totals. ✅ tests.
- [x] **2.3 Labels, update_item, tools + e2e.** ✅ Claude Desktop check (scenarios 3–4) passed in 5.3, 2026-12-06.
  - Consumption labels (fixed list: `meat`, `fish`, `pork`, `alcohol`, `dairy`): `Item.contains` (set by whoever adds/updates the item; the model suggests them, e.g. wine → alcohol) and `Membership.excludes` (set via `join_event` / `update_my_membership`; e.g. vegetarian → meat, fish, pork). Free-text `dietary` stays for details. Unknown labels refused with the list.
  - `update_item` (creator or host): name, quantity (not below what's claimed), unit, category, estimate, labels.
  - `tools/items.py`: `add_item`, `update_item`, `claim_item` (0 = drop), `mark_item_done`, `reopen_item`, `delete_item`, `shopping_list`. Lines show labels.
  - ✅ scenarios 3–4 in Claude Desktop; labels round-trip in e2e tests.

### M3 — Secret Santa (3 sessions, → Dec 4) ✅ done (PR #3 merged)

- [x] **3.1 Draw algorithm.** `algorithms/santa.py` (pure, seedable): `draw_circle(participants, exclusions, rng)` → ONE circle, no self, no excluded pair (symmetric), `NoValidAssignment` on impossible input (fast checks + step budget over 5 fresh random starts, never hangs; a loop, not recursion, so 1500 people are fine). ✅ unit + hypothesis: one cycle covering everyone, no self, no exclusions, same seed → same result. *(The repair functions `remove_from_circle`/`insert_into_circle` were removed after the review — see 3.2.)*
- [x] **3.2 Santa services.** Models (only opt-outs + wishlists stored; taking part = members − opt-outs); `santa_setup` (budget `''` removes it), `set_taking_part`, `set_wishlist`, `santa_draw`, `santa_reset(confirm)`, `santa_status`, `my_santa_target`. After the draw: leaving = fresh circle for everyone taking part (or draw cleared); joining / opting back in = in from the next draw (a fresh circle includes them); status counts who's waiting; small groups flagged `easy_to_guess` and the host warned. Every change takes the Santa lock. ✅ tests incl. draw twice refused + two-thread "draw twice at once" test (fails without the lock).
- [x] **3.3 Privacy tests.** After a draw, call **every** read tool/service as each user (host included) and assert no other person's pair shows up anywhere, including error messages. ✅ passes. *(Never cut.)* — Method: draw two different circles; everything everyone sees (reads, refused changes, results of changes, the host's draw result) must be identical, and `my_santa_target` names only your own receiver. Service level (`tests/services/test_santa_privacy.py`) + real tools (`tests/e2e/test_santa_tools.py`); a guard test fails if a new read-only tool isn't in the check. 8 planted leaks, all caught. After review: + proof that the circle drawn after someone leaves (opt out or removal) doesn't depend on the old circle — the old small repairs fail it.
- [x] **3.4 Tools + e2e.** `tools/santa.py` (7 tools); `remove_guest` tells the host if the draw had to be cleared. ✅ scenario 6 in e2e and in Claude Desktop (2026-11-30, 4 users: exclusion respected, host couldn't see Dana's target, second draw refused).

### M4 — Expenses & settle-up (3 sessions, → Dec 8) ✅ done (PR #4 merged; scenario 5 re-checked on final code in 5.3 ✅)

- [x] **4.1 Algorithms.** Shares: reuse `algorithms/split.py` (`split_by_weights`, largest remainder — already used by the shopping list; one rounding rule everywhere). `settle.py`: `net_balances(paid, owed, payments)` + `settle(balances)` = greedy largest-debtor ↔ largest-creditor, ties by user id. ✅ tests + hypothesis: shares sum to amount; ≤ n−1 transfers; everyone ends at 0; nobody both pays and receives; same plan whatever the input order; split → net → settle pipeline ends even. Mutation-checked (3 planted bugs caught). *(Never cut.)*
- [x] **4.2 Expense services.** Models `Expense` (optional `Item` link), `ExpenseSplit` (only/except choice), `ExpenseShare` (FIXED shares, decided 2026-12-02 after review), `Payment`. `add_expense` / `update_expense` (amount only → same people; labels/lists → re-decided; item link/unlink) / `delete_expense` (payer or host), `list_expenses`, `record_payment` (sent: to_user, or received: from_user — e.g. cash from a removed guest) / `delete_payment` (sender, receiver or host). Re-deciding keeps removed guests' shares; the host can override with split_among / exclude. **Fair split:** labels exclude non-consumers; `split_among` (overrides labels) / `exclude`; nobody qualifying = refused. Item link: each person records what THEY paid. Shopping list shows `paid` (also on unclaimed lines + open-only view). Removed guests stay in the books. Currency rule counts expenses + payments. Edits take the expense's row lock (`expenses._lock`; race test on Postgres in M6). Removed guests can only lose shares, never gain new ones. ✅ tests incl. label exclusions, "nobody left", the review's removal/dodging scenarios; planted bugs caught.
- [x] **4.3 Balances & settle-up services.** `services/balances.settle_up`: everyone's paid / share / sent / received / net from stored shares (removed guests with money included, `in_event=False`) + transfers from `algorithms/settle.py`; `net_of` for remove_guest's summary. ✅ tests incl. payments reducing debts, overpaying reverses the debt, late joiner owes nothing for earlier costs, nets always sum to 0.
- [x] **4.4 Tools + e2e.** `tools/expenses.py`: `add_expense`, `update_expense`, `delete_expense`, `list_expenses`, `record_payment` (sent or received), `delete_payment`, `settle_up` (balances + transfers in one tool). ✅ scenario 5 in Claude Desktop (2026-12-02: meat except Dana, wine auto-labelled alcohol, plan = Alex pays George ₪125) - NOTE: that run used the code from before stored shares (its data has no share rows, so balances read from it today are wrong); the final code is covered by e2e, and 5.3 re-runs scenario 5 in Desktop from a fresh DB; Santa privacy guard covers the new read tools.

### M5 — Make it work well with Claude (2 sessions, → Dec 10) ✅ done Dec 6 (PR `m5-polish` merged after 2 review rounds)

- [x] **5.1 Resources & prompt.** `event://{event_id}/summary` + `event://{event_id}/shopping-list` (Markdown, `tools/resources.py` + `tools/_markdown.py`, errors via `run_resource`; one service call each: `overview.event_summary`, `shopping.shopping_list`), prompt `plan_event(what?, when?)`. `get_event` now returns item counts by status, estimate vs budget, money spent, YOUR balance and Santa status (built by `services/overview.py`; `events.py` stays plain CRUD). Resources are in the Santa privacy check (guard test covers resource templates and fixed resources; a planted leak is caught). ✅ visible + working through the real server over stdio (2026-12-06, `scripts/check_server.py` - the MCP Inspector doesn't pass your shell's EVENTER_TOKEN on; without it in the Inspector's env settings it acts as the local user "Me"; the server now warns at startup, URL password hidden).
- [x] **5.2 Tool review.** Every tool: clear name, docstring says when to use it, annotations right, output = structured + one-line summary, errors say how to fix. ✅ checklist done (2026-12-06): all 31 tools scanned as Claude sees them; filled 4 parameter descriptions + ping's title; "when to use / what next" added to list_guests, create_invite, update_my_membership, mark_item_done; 6 error messages now say what to do next and name the tool. Enforced from now on by `tests/e2e/test_tool_quality.py` (tools, resources and the prompt; fails on any gap; mutation-checked); exact hint values pinned in `test_event_tools.py`.
- [x] **5.3 Full run.** All 6 scenarios in Claude Desktop from a fresh DB; fix what breaks; note screenshots for README. ✅ all pass; coverage ≥ 80% on services + algorithms. ✅ 2026-12-06: all 6 + bonus passed first try, nothing to fix. Settle-up: Maya→George ₪143.33, Alex→George ₪53.33, Dana ₪0. Coverage ~99%. Screenshots: shopping list, settle-up, Dana's Santa reveal (for M7 README).

### M6 — Remote hosting (3 sessions, → Dec 14) ✅ done Dec 9 (PR #6 merged after 3 review rounds; Render deploys from `main`; smoke test on `main` PASSED). 6.6 hardening ✅ Dec 12 (PR #7).

*Calendar since 2026-12-07 (Project 2 runs in parallel and needs 6.2–6.4 first): 6.2 Dec 7 → 6.3 Dec 11 → 6.4 Dec 14. 6.5 cut (maybe after the party).*

- [x] **6.0 Pick host** (15 min): Railway vs Render free + Supabase. Write decision in memory. **[OK]** for account signup. ✅ 2026-12-06: **Render free + Neon free.** Why: Render's free Postgres expires after 30 days and Supabase free pauses after a week idle (a recruiter in February would find it off); Neon free never expires and wakes in ~ms. Railway: Oct 2026 breach of customer env vars. Known cost: Render free sleeps after 15 min idle, ~1 min to wake. Plan: try a "wake up" call from Project 2 when a guest opens the chat; if waiting is still annoying, George moves the web service to Render Starter ($7/month). George signs up himself at 6.4 (nothing needed before that: CI tests Postgres in a container).
- [x] **6.1 HTTP mode.** ✅ 2026-12-07: checked by hand in the MCP Inspector v2.13 over Streamable HTTP - no header -> refused (401), George's token -> his events, Dana's token -> hers. George's leaked local token rotated. *Done: `app.build_server()` factory (stdio and HTTP share every tool); `http_app.py` (`UserTokenVerifier`: token hash -> user, unknown -> 401; stateless JSON Streamable HTTP; host check from `EVENTER_ALLOWED_HOSTS`, refuses to start on a public HOST without it); `run --transport http` via uvicorn (HOST/PORT from env); `user list` + `user rotate-token --id` (old token dead at once); wrong invite codes limited to 10/hour per user (`ratelimit.py`, in memory - decided 2026-12-07; only unknown codes count, a success doesn't reset); claim/remove race closed (`_perms.lock_membership` re-checks under a lock; removal deletes the membership before the claims; lock order membership -> items, no deadlock; regression test fails without it). e2e over real HTTP: 401 cases, two tokens = two users, never "Me", wrong Host -> 421. 536 tests.* `TokenVerifier` → user (`AccessToken.client_id` = user id; `identity.current_user_id(transport="http")` already fails closed); `cli.py` must call `set_runtime(build_runtime("http"))` before serving (test it: no token → refused, never "Me"); check the token's user still exists; token revoke/rotate (`user rotate-token`); limit failed `join_event` attempts per user; `AuthSettings`; `transport_security` allowed hosts from env; `run --transport http`. ✅ two tokens act as two users via Inspector locally; no token → 401. Known rare race to close here (many concurrent users): a guest claiming an item while being removed can keep that claim — fix by deleting the membership first (takes its lock) and re-checking membership in `claim_item` after `_lock`. Same family on Postgres: an expense added at the moment its payer is removed (harmless now: removed guests stay in the books). Two edits of one expense are serialized by its row lock (`expenses._lock`) — SQLite queues writers anyway, so a race test can only fail on Postgres: add one there.
- [x] **6.2 Admin endpoint for P2.** `POST /admin/users` (header `X-Admin-Key`) → `{user_id, token}`. ✅ tests: wrong key refused. ✅ 2026-12-07: `admin.py` - plain HTTP routes, not MCP tools (no model can create users): `POST /admin/users` `{"name"}` → 201 `{user_id, name, token}` + `Cache-Control: no-store`; missing/wrong key → 401 (constant-time compare; a guest's bearer token doesn't count); no key configured → 404 (off); bad body → 400 with a fix-it message; `EVENTER_ADMIN_KEY` shorter than 32 chars → server refuses to start. Plus `GET /health` (no token, no DB) for Project 2's keep-alive pings. 14 new tests, 2 planted bugs caught; 550 tests. (P2's other ask - the caller's role in `get_event` - already existed: `event.my_role`.)
- [x] **6.3 Postgres + Alembic.** *Done 2026-12-07 (CI green: checks ubuntu + windows + the new `postgres` job; next: add `postgres` to main's required checks): psycopg 3 + Alembic; migrations inside the package (`migrations/`, first one `0001_initial_tables` = the 6.2 schema, autogenerated and read by hand; no import from models.py); `db.init_db` runs them at every startup - under a Postgres advisory lock (two servers at once: the second waits), on SQLite one retry when another process won the race (Claude Desktop starts 4 servers at once); a database made by create_all before migrations is "stamped" at 0001 and keeps its data; `pool_pre_ping` for Neon. Tests: everyday tests stay on fast in-memory SQLite (create_all); `test_migrations.py` proves migrations = models (defaults compared on Postgres), adoption, re-run, downgrade/upgrade, both races; `EVENTER_TEST_POSTGRES_URL` runs the whole suite on Postgres (schema by the real migrations, tables emptied per test) - found 1 real bug (Postgres returns SUM as Decimal → `get_event` crashed formatting "spent") + 1 SQLite-only test. Race tests now take `race_engine` = SQLite file AND Postgres: last bottle, last invite spot, Santa twice, two repayments, stale item, claim during removal, + NEW two edits of one expense (row lock). Planted bugs caught on Postgres: no migration lock, no adoption, no expense row lock, no membership lock. CI: new `postgres` job (service container postgres:16). 557 tests on SQLite (8 Postgres-only skipped), all pass on Postgres 16.* `DATABASE_URL` for Postgres; first Alembic migration; CI also runs tests against a Postgres service container. ✅ green. Use **psycopg 3** (`psycopg[binary]`): `is_race` reads `.sqlstate` (psycopg2 has `.pgcode` instead, which would silently never match). First migration: add server defaults (`contains`, `excludes`, `auto_expiry`).
- [x] **6.4 Docker + deploy.** ✅ 2026-12-07: live at https://eventer-mcp.onrender.com (Render free web service, Docker, deploying from `main` since the merge on Dec 9; Neon free Postgres, direct connection; secrets only in Render's settings + George's password manager). `scripts/smoke_http.py https://eventer-mcp.onrender.com` PASSED: /health, no token → 401, two new users via the admin key, host event + item + invite, guest join + claim, host's shopping list shows it. *Part 1 (image): `Dockerfile` (python:3.12-slim build stage with uv 0.13.9 → `uv sync --locked --no-dev --no-editable` into /app/.venv; runtime stage = slim + venv only, user `eventer` uid 10001, HOST=0.0.0.0, PORT 8000 or Render's, HEALTHCHECK on /health, CMD `eventer-mcp run --transport http`), `.dockerignore` as an allow-list (no .env/.venv/.git/*.db can enter); `scripts/smoke_http.py` = this task's done-check as a script (waits up to 2 min for /health, no token → 401, 2 users via the admin key, host: event + item + invite, guest: join + claim, host's shopping list shows it; tested in-process, planted bug caught); hosts' driverless `postgresql://` URLs now get psycopg 3 (`db._with_our_driver`; Neon's URL can be pasted as-is). Checked: the package installed the image's way (non-editable, no dev) passes the smoke test on SQLite and on Postgres with a Neon-style URL. CI: new `docker` job (build, run, smoke, Docker healthy). 567 tests. Image built + healthy in Docker Desktop; CI `docker` job green.* *PR #6 review fixes (2026-12-08): (1) a public HOST without DATABASE_URL refuses to start - its fallback SQLite file inside the container would lose everything at the next restart - and all HTTP settings are checked BEFORE the database is touched (`http_app.check_settings`; a bad PORT is now a clean error, and ignored in stdio); the local/CI `docker run` names its SQLite file on purpose; (2) migrations compare column defaults on Postgres only (`db.migration_options`, shared by env.py and the tests; on SQLite autogenerate added 4 fake table rebuilds), `alembic check` clean; (3) every write that remove_guest cleans up re-checks membership under its lock (`_perms.require_member_locked`: update_my_membership, set_wishlist, set_taking_part; claim_item already did) + rule in CLAUDE.md; `tests/services/test_removal_races.py` REALLY overlaps the two requests (removal holds its transaction open) - membership update + claim fail without the lock on SQLite and Postgres; the Santa ones were already saved by their final status read, the lock makes it deliberate. Nits: `RateLimited` error, `/admin/users` logs id + name (never the token), `user list` never migrates, race-test database dropped, stale comments. Rest → 6.6. Review round 2 (2026-12-09, all checks re-run, Postgres suite 3× stable): the Santa lock now has its own test (final status read switched off → fails without the lock on both databases); `Settings.database_url_given` defaults to False (fail closed: Settings built in code count as "no database chosen"); `user list` doesn't create a missing SQLite file. 588 tests on SQLite, 603 on Postgres 16.* Dockerfile (uv, non-root, uvicorn), secrets set on host. **[OK]** before deploying. ✅ two users edit the same event through the hosted URL.

- [x] **6.6 Hardening from the PR #6 review.** ✅ 2026-12-12: PR #7 green (4 CI jobs) and merged (8496bce); Render redeployed from `main`; `smoke_http.py` against https://eventer-mcp.onrender.com PASSED. (`user delete` dropped by George: the only users to delete are the few `smoke-*` test rows - harmless; a safe delete needs rules for hosted events + money and an admin HTTP route → "Maybe later"):
  - **SQLite migrations in one piece.** `db._lock_for_migrations`: on SQLite `BEGIN IMMEDIATE` (only on the migration connection, waiting up to 60 s, then back to 5 s) = a real transaction (a crash halfway leaves the file as it was) AND the file's write lock (a second process waits, then finds the work done); the lucky "retry once" is gone. Postgres keeps its advisory lock. ✅ a "migration" that crashes after a CREATE leaves no table; 4 real processes migrating one new file at once (race widened on purpose) all succeed - both fail without the lock (3/3 runs). The same test found a real bug: a new connection switching a new file to WAL got "database is locked" at once while another process wrote → `db._use_wal` waves "locked" through (WAL is only speed; a later connection switches) + a deterministic test.
  - **Adoption checks the old database** against migration 0001's tables (built on a throwaway in-memory DB, NOT today's models): a missing column or table → `DatabaseTooOld` naming them, nothing stamped; the CLI prints one "Error:" line (exit 2). ✅ tests: missing `membership.excludes`, missing table `santapair`, CLI message; fails without the check.
  - **Wrong-code limiter: check + count in one step.** `FailureLimiter.attempt()` counts the try under the lock as it checks; a real code is taken back with `Attempt.succeeded()`; refused tries don't extend the wait. ✅ 30 parallel tries → exactly 10 through; the old "check, look up, count" lets all 30 through. (Limiter stays a module global - moving it onto Runtime was optional.)
  - Review of 6.6 (2026-12-10): **SQLite migrations run with foreign keys OFF** (`db._sqlite_migration_mode`, switched before BEGIN - SQLite ignores it inside a transaction), every link checked once before commit (`PRAGMA foreign_key_check` → rollback), and foreign keys + the 5 s wait restored in a `finally` (also after a failure or a lock timeout). Without it, the next migration that changes a column of `user`/`event` (Alembic rebuilds the table on SQLite) failed on any file with data: "FOREIGN KEY constraint failed" on DROP TABLE - reproduced first. ✅ batch rebuild of `user` on a file with a party keeps the data; a migration leaving a broken link is rolled back; the connection is back to normal after success and failure - each fails without its part of the fix. `Attempt.succeeded()` works once (a second call could take back another try with the same timestamp; tested). Known, accepted limits: a database error during the code lookup counts as a wrong code (harmless at 10/hour); adoption compares column NAMES only (an old DB without 0001's server defaults is still adopted - the app always fills those values).
  - Review round 2 of 6.6 (2026-12-10): the link check blamed EVERY broken row on the migration, so one old row written with foreign keys off (sqlite3 command line, an old version) stopped every startup - reproduced first. Now `db._broken_links` counts broken links per (table, parent) before and after; only NEW ones roll the migration back (`errors.MigrationFailed`), old ones are logged as a warning. Counted, not matched by rowid (a rebuild may renumber rows). `errors.StartupError` (base of DatabaseTooOld + MigrationFailed) → the CLI's one "Error:" line for both. A failing settings restore no longer hides the migration's error, and that connection (foreign keys OFF) is thrown away (`connection.invalidate()`). Tests: old broken row + restart starts and warns; failing restore keeps the real error and the next connection has foreign keys on; CLI one-liner; "after failure" now asserts the failure happened - each fails without its fix. Flaky `test_list_users_oldest_first` (from 6.1b, on main: two users created in the same clock tick, then ordered by random id) fixed with explicit times (25/25 runs green).
  - 604 tests on SQLite (99.41%), 619 on Postgres 16; ruff + pyright clean.

- [ ] **6.7 Leave + forget (Project 2's asks; built 2026-12-22 in parallel with the party, deployed only at a quiet time with Render auto-deploy off).** Decided by George: leaving is FINAL like a removal; a drawn Santa round gets a fresh circle (the same rule as removal / opt-out); forgetting someone who hosts an event is refused with nothing changed.
  - `leave_event` tool (guests.leave_event; the host can't leave) - destructive annotation, "confirm first" in its docstring. Shares ONE `guests._drop_member` with remove_guest: Santa data out (fresh circle if in a drawn round), membership re-checked UNDER its lock, claims dropped, removed-list entry, money stays in the books. New: the re-check under the lock also protects remove_guest (a guest leaving at the moment the host removes them -> NotFound, one entry, not a raw database error).
  - Migration **0002**: `removedguest.left_themselves` (boolean, default false; a plain ADD COLUMN, no table rebuild): join_event now says "You left this event, and leaving is final" vs the unchanged "The host removed you..." (Project 2 matches that text).
  - `POST /admin/users/{user_id}/forget` (X-Admin-Key): (first version: `users.forget_user`, one transaction - split in the review, below) = leave every guest event (in event-id order: no deadlock between two forgets) + a fresh unknown token hash (the old token is dead at once; the user row stays for the books). 200 `{user_id, left: [{event_id, title, santa}]}`; 404 unknown user; 409 + nothing changed while they host; repeating it is harmless. Logs the id + count only.
  - `join_event` returns `host_user_id` (additive) - Project 2 tells the host who joined without a second call.
  - Tests: services (`tests/services/test_leaving.py`), tools + admin e2e, Santa privacy (the circle after LEAVING doesn't depend on the old circle, like after a removal), migration (0002 keeps old removals as removals; the adoption tests now build the real 0001 schema instead of today's create_all), race (leave during a removal, SQLite file + Postgres). Mutation-checked: no lock re-check (race test fails on both databases), no host check in forget, no token revoke, no host check in leave, wrong join message, left_themselves not stored, wrong host id - all caught.
  - **Review of PR #9 (2026-12-23), fixed:** (1) admin errors are `{error, code}` (`admin_off`, `bad_admin_key`, `bad_body`, `bad_name`, `unknown_user`, `hosts_event`) - a 404 alone meant three things; an event the user drops out of during the forget (the host removes them at that moment) is skipped, not an error. (2) Forget = TWO transactions: `users.end_access` (token dies, committed) THEN `guests.leave_all`, so no new request with the old token starts during the leaves (a request already past the token check can still land: about one request long, accepted - Project 2 handles each person's messages in order); tested by the order of the two steps in two sessions. (3) Migration **0003** `user.forgotten_at`: `rotate-token` refuses forgotten users (their access can't quietly come back), `user list` marks them (and still reads a database from before 0003: it never migrates); the name stays in the books (George: keep it) and README/docstrings now say so honestly. (6) leave_event's docstring: run settle_up first and tell the user the money; done items keep who brought them. (7) expense messages say "is no longer in the event" (removed OR left). (8) the host lookup moved from `_perms` to invites. (9) `guests.leave_all` instead of looping over leave_event (one host check: end_access's Conflict). (10) Santa hook comment + why the Santa step before the lock re-check is safe. Tests: forget racing a removal (skipped, SQLite + Postgres), santa "redrawn" in the admin answer, the log line with the user in an event, CLI marks + refuses, test layout fixes. Mutation-checked: one transaction instead of two, no rotate refusal, no forgotten_at, wrong error code, forgotten_at read on an old table, leave_all raising on a vanished membership - all caught. Not done (George): no undo and no extra `confirm` argument for leave_event (the guards are Project 2's Confirm tap and Claude Desktop's approval). Kept: migration 0002's boolean (George's local database already ran 0002, so it isn't rewritten; production goes 0001 -> 0003 in one start). 641 tests on SQLite (99%), 659 on Postgres 16.
  - **Project 2 follow-ups (for its repo):** read `code`, not the status; after `/forget`, when an event says `santa: "redrawn"`, tell EVERYONE in it to check their person again (someone may have bought a gift already) - not only "Dana left" to the host; update its pinned destructive-tool list (`leave_event`); decide whether the bot offers `leave_event` at all.
  - ✅ when: PR green (4 jobs) and merged; deployed at a quiet time AFTER the party (Render auto-deploy off until then: the bot would offer leave_event to guests); smoke test passes; then Project 2 bumps its pin and does its follow-ups.

- [ ] **6.5 (stretch, CUT 2026-12-07 - maybe after the party) Row-level security for Santa pairs.** Postgres RLS on `santapair`: the server sets the caller per request (`SET LOCAL app.user_id = …`) and a policy lets a user read only rows where `giver_id` = that user. A bug in our code then still can't leak someone else's pair (privacy in two layers). ✅ test: a raw `SELECT * FROM santapair` as user A returns only A's row. *Only if M6 is on time; first thing to cut.*

### M7 — Ship (2 sessions, → Dec 24–25; moved after Project 2's launch, LinkedIn post in January)

- [x] **7.1 README.** ✅ 2026-12-14: PR #8 green (4 CI jobs) and merged (8bcfbca); GIF + Mermaid diagram checked on GitHub by George. Pitch, demo GIF, install (`uvx eventer-mcp`), Claude Desktop config (Windows + macOS), tool table, architecture diagram, design decisions (identity, money, algorithms, privacy).
  - 2026-12-12: README draft written on `m7-ship` (pitch + example chat, quick start with `uvx` + the git fallback until PyPI, several users on one PC, tool/resource/prompt table, hosted mode + settings + Docker + smoke script, architecture as a Mermaid diagram (GitHub renders it; replaces `architecture.png`), design decisions, quality). The hosted URL is NOT in the README (strangers pinging it would burn Render free hours). Demo GIF recorded by George (ScreenToGif, 39 s, 1.2 MB: George plans the party, Dana joins as a vegetarian, settle-up "Dana owes ₪60") and shown at the top; the example chat matches it. Known cosmetic flaws, accepted: the old local "New Year party" shows up in two answers, and Claude Desktop on Windows draws ₪ as a box. Left for 7.2: switch the install line to plain `uvx eventer-mcp` once it is on PyPI.
- [ ] **7.2 PyPI.** Release workflow with trusted publishing on git tag. **[OK]** ✅ `uvx eventer-mcp` works on a clean machine.
- [ ] **7.3 MCP registry.** `server.json` + `mcp-publisher` (follow the registry quickstart at that time). **[OK]** ✅ listed.
- [ ] **7.4 Wrap-up.** LinkedIn post draft, add to LinkedIn Projects, update `PROJECT_MEMORY.md`. ✅ done.

---

## 4. Quality plan

**Rule: tests are written in the same task as the code.** A task is done only when its tests pass. There is no "testing phase" at the end.

| Layer | What it checks | When written | How it runs |
|---|---|---|---|
| 1. Algorithm tests | santa draw, split, settle-up are correct for *any* input | **before** the code (test-first) — rules are clear | pytest + hypothesis (random inputs), milliseconds |
| 2. Service tests | business rules + permissions (guest can't draw, non-member sees "not found") | with each service task | pytest, in-memory SQLite, one fresh DB per test |
| 3. MCP tests (e2e) | tools work as Claude calls them: names, inputs, outputs, error text; multi-user flows | at the end of each milestone's tool task | SDK in-memory `Client`, `identity.override()` to switch users |
| 4. Scenario checks | the real model understands the tools and does the right thing | end of each milestone + full run at 5.3, hosted at 6.4 | manual, the 6 scenarios in Claude Desktop |

Each service function gets at least: 1 happy path, 1 permission test, 1 edge case.

**Special tests (never cut):** Santa privacy leak test (3.3); settle-up property tests (4.1).

**Automatic gate — CI on every push/PR:** ruff (lint + format) → pyright (types) → pytest → coverage ≥ 80% for the whole `eventer_mcp` package (`fail_under = 80` in pyproject.toml) AND, as a separate CI step, ≥ 80% on `services/` + `algorithms/` alone (a whole-package average could hide weak services). Build fails below either. From M6 also against Postgres.

**Workflow:** one branch + PR per milestone; merge only when CI is green. Before merging, ask Claude Code to review the diff.

**Bugs:** found a bug by hand? First write a test that fails because of it, then fix. It can never come back silently.

**Tests of tests (mutation check):** for every race/concurrency or bug-reproduction test, temporarily put the naive/buggy code back and confirm the test FAILS. Done for: invite last spot, last bottle (thread + barrier), stale item after lock, Santa draw twice at once (thread + barrier), Santa repairs and privacy leaks, currency rule; since 6.3 also on Postgres: migration lock, expense row lock, membership lock (claim during removal); since 6.6: SQLite migration transaction + lock (real processes), WAL switch while locked, adoption check, atomic wrong-code limiter, foreign keys off while migrating + final link check + settings restored.

**Independent review:** a separate reviewer agent reviews each PR before merge; Claude fixes, the reviewer only reviews.

**Final check (before M7 publish):**
1. Fresh clone → `uv sync` → all checks green.
2. `uvx eventer-mcp` on a clean machine/venv works with zero setup.
3. All 6 scenarios in Claude Desktop, local and against the hosted URL.
4. Two users on one event through the hosted URL; Santa privacy checked by hand.
5. Follow the README word for word as a stranger would.

---

**Maybe later (not planned):** `readmit_guest` (host lets a removed guest back in; today removal is final) · `set_my_name` (rename, refusing names already used in your events) · `user delete` (needs rules for hosted events + money, and an admin HTTP route - the CLI never points at production; would also clean up `smoke-*` test users).

**If behind:** cut 5.1 polish → Postgres (stay SQLite on a volume) → Windows CI. **Never cut** 3.3 privacy tests or 4.1 settle-up tests.

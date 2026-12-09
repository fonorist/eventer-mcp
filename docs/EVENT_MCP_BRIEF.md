# Project 1 — eventer-mcp (Event MCP Server): Agent Brief

> Starting point for any agent (Claude Code etc.) picking up Project 1.
> Read this file, `PLAN.md` (architecture, setup, step-by-step tasks) and `PROJECT_MEMORY.md` first. Keep replies to George short.
> Status (2026-12-06): M0–M5 merged (M5: resources, prompt, tool review, full Claude Desktop run - all 6 scenarios passed from a fresh DB; 2 review rounds). M6 (hosting) on `m6-hosting`: 6.0 ✅ Render free + Neon free; 6.1 ✅ HTTP mode (bearer tokens, 401, allowed hosts, rotate-token, invite-code limit); next 6.2 admin endpoint.
> Target ship date: ~2026-12-25 (evenings, ~2.5 h; since 2026-12-07 in parallel with Project 2 - see PLAN M6/M7).

---

## 1. Why this project exists

George (full-stack dev, strongest in Java/C++/Python backend) is building a 6-month portfolio to get hired as a
**Full-Stack AI Engineer** (Claude API, agents, MCP). Project 1 must prove he can design, test, host and publish a
real MCP server, not a toy wrapper.

It also has a second job: **it becomes the tool layer for Project 2** — a Telegram "event agent" used by real guests
at George's New Year party (Dec 31, 2026). Project 2's backend is the **primary consumer** of this server; recruiters
trying it in Claude Desktop are secondary. Guests never call the MCP server directly. So: design it as a reusable backend, not a demo.

## 2. One-line pitch

A multi-user MCP server for planning group events: guests, who-brings-what, shopping list, shared expenses with
settle-up, and a private Secret Santa — usable from Claude Desktop / Claude Code, and as the tool layer for an AI event agent.

## 3. Differentiation (checked 2026-11-23)

- Existing: "Gatherings MCP" (abutbul) — expense splitting only, single user, stdio only.
- The MCP registry has dozens of "events" servers, almost all for *discovering* events — ours is for *planning* them.
- Ours adds:
  1. **Multi-user identity + permissions** — every call acts as a specific user; e.g. a guest sees only their own Secret Santa target; only the host can run the draw. This is the main interview talking point.
  2. **Full planning** — items, claims, shopping list, Secret Santa, wishlists, expenses.
  3. **Remote hosting** (Streamable HTTP) in addition to stdio.
  4. **Engineering quality** — layered design, tested algorithms, CI, published package + registry entry.

## 4. Scope

### In scope (v1)
Events, invites, guests, items/claims, shopping list, Secret Santa (setup, exclusions, draw, private reveal, wishlists),
expenses, balances, settle-up, payments, two resources, one prompt, stdio + Streamable HTTP, admin endpoint for Project 2, publish.

### Non-goals (v1) — do NOT build
- No LLM calls inside the server (the client is the AI; the server is deterministic).
- No web UI (that's Project 2).
- No Spotify, no receipt OCR, no notifications/email, no real payments.
- No full OAuth flow unless time allows (see §8).

## 5. User scenarios (use these as end-to-end tests in Claude Desktop)

1. **Host plans:** "Create a New Year party on Dec 31 at my place, budget ₪1500, and give me an invite code."
2. **Guest joins:** "Join event with code X7K2P9 as Dana, I'm vegetarian."
3. **Who brings what:** "What's still missing? I'll bring 2 bottles of wine and the salad."
4. **Shopping:** "Show the shopping list grouped by who's buying, with estimated cost."
5. **Expenses:** "I paid ₪340 for meat, split between everyone except Dana." → "Who owes whom? Minimum transfers."
6. **Secret Santa:** Host: "Set up Secret Santa, ₪100 budget, Alex and Maya are a couple so exclude them, then draw."
   Guest: "Who's my Secret Santa target and what's on their wishlist?" — must reveal only the caller's own target.

## 6. Architecture

Full version with call flow, identity table and repo layout: `PLAN.md` §1.

```
MCP client (Claude Desktop / Claude Code / Project 2 backend)
        │  stdio  or  Streamable HTTP (+ bearer token)
        ▼
tools/      — thin MCP layer: tool/resource/prompt definitions, input parsing, identity lookup, error mapping
        ▼
services/   — pure Python business logic + permission checks (reusable directly by Project 2)
        ▼
algorithms/ — pure functions: santa_draw, split, settle_up (no DB, fully unit/property tested)
        ▼
db.py / models.py — SQLModel; SQLite locally, Postgres when hosted
```

Rules:
- MCP layer has **no business logic**; services have **no MCP imports**.
- Identity comes from the **transport/auth context, never from a tool argument** (never let the model pass "act as user X").
- Money stored as **integers in minor units (agorot)** + currency code (default ILS). Never floats.
- All IDs are short, human-friendly strings (e.g. `evt_8k2p`), safe to show to the model.

## 7. Data model (draft)

- **User**: id, display_name, token_hash, created_at
- **Event**: id, title, event_date, location, budget_minor, currency, notes, created_at (the host is stored only as Membership.role = host; one host per event, enforced by a unique index)
- **Invite**: code, event_id, created_by, expires_at, max_uses, uses
- **Membership**: event_id, user_id, role (host|guest), dietary (free text), excludes (labels this person doesn't consume), notes, joined_at
- **RemovedGuest**: event_id, user_id, removed_at (join_event refuses removed guests; removal is final in v1)
- **Item**: id, event_id, name, quantity, unit, category, est_cost_minor, contains (labels), created_by, created_at, updated_at, done_at (status is derived from claims + done_at)
- **Claim**: item_id, user_id, quantity
- **Expense**: id, event_id, paid_by, amount_minor, description, item_id (optional link), contains (labels), created_at, updated_at
- **ExpenseSplit**: expense_id, user_id, shares (true = "only these people", false = "everyone except these") - the
  choice, kept so edits can re-apply it
- **ExpenseShare**: expense_id, user_id, amount_minor - FIXED when the expense is added/edited; sums to the amount
  exactly (leftover agorot in user-id order)
- **Payment**: id, event_id, from_user, to_user, amount_minor, created_at
- **SantaConfig**: event_id, budget_minor, drawn_at (set = drawn), updated_at (the Santa lock)
- **SantaExclusion**: event_id, user_a, user_b (symmetric)
- **SantaParticipant**: event_id, user_id, active (false = opted out), wishlist (optional)
- **SantaPair**: event_id, giver_id, receiver_id  (never returned except giver → own receiver)

## 8. Identity & auth (decided 2026-11-23)

- **Per-user bearer tokens** for everyone. Store only SHA-256 hashes; show a token once.
  - stdio: token from env `EVENTER_TOKEN`; if unset, auto-create a default local user (zero setup for recruiters).
  - HTTP: SDK v2 `TokenVerifier` resolves `Authorization: Bearer <token>` → user; tools read it via `get_access_token()`.
    The stdio fallback is disabled in HTTP mode.
  - Users created via CLI (`eventer-mcp user create --name Dana`) or, for Project 2, an admin endpoint protected by
    `EVENTER_ADMIN_KEY`. `join_event` does **not** create users or tokens.
  - Project 2 creates a user per guest at signup, stores that guest's token, and calls the server with it.
- **Stretch:** MCP-spec OAuth so guests can add it as a Claude custom connector. Verify current SDK v2 auth support and Claude connector requirements before starting — don't assume.

## 9. Tools (v1)

Annotate each tool (read-only / destructive / idempotent hints). Return structured output (Pydantic models)
plus a short human-readable summary. Errors must be actionable for the model ("Only the host can run the draw").

| Area | Tool | Who | Notes |
|---|---|---|---|
| Events | `create_event(title, date, location?, budget?, currency?, notes?)` | any user | caller becomes host |
| | `list_my_events()` | user | read-only |
| | `get_event(event_id)` | member | details, item counts by status, estimate vs budget, money spent, your balance, Santa status (never pairs) |
| | `update_event(event_id, …)` | host | `budget=''` removes it; currency only while the event has no amounts |
| | `create_invite(event_id, max_uses?, expires_in_days?)` | host | returns code |
| | `join_event(invite_code, dietary?, excludes?)` | any user | no renaming on join (prevents impersonation); refused if removed by the host |
| Guests | `list_guests(event_id)` | member | includes dietary |
| | `update_my_membership(event_id, dietary?, notes?, excludes?)` | member | |
| | `remove_guest(event_id, user_id)` | host | destructive, **final in v1** (removed guests can't rejoin; no undo) |
| Items | `add_item(event_id, name, quantity, unit?, category?, est_cost?, contains?)` | member | same-name hint; `pork` adds `meat` |
| | `update_item(item_id, name?, quantity?, unit?, category?, est_cost?, contains?)` | creator or host | quantity ≥ claimed; frozen while done |
| | `claim_item(item_id, quantity?)` | member | SETS your total; omit = everything left; 0 = drop (no separate unclaim tool) |
| | `mark_item_done(item_id)` | claimer (fully claimed) or host | host closing: drops the rest / brought it |
| | `reopen_item(item_id)` | host | undo done; drops removed guests' claims; dropped units stay dropped |
| | `delete_item(item_id)` | creator or host | destructive; refused while done (reopen first) |
| | `shopping_list(event_id, group_by="assignee"\|"category", only_open?)` | member | totals of est. cost |
| Santa | `santa_setup(event_id, budget?, exclusions?)` | host | optional per event; everyone in unless opted out; `budget=''` removes it; exclusions = user-id pairs, locked after the draw |
| | `santa_draw(event_id)` | host | refuses if already drawn unless `santa_reset(confirm=True)` first |
| | `santa_reset(event_id, confirm)` | host | destructive |
| | `my_santa_target(event_id)` | participant | ONLY caller's own receiver + their wishlist |
| | `set_santa_wishlist(event_id, wishlist)` | member | optional; '' removes it; only your Santa sees it |
| | `set_santa_participation(event_id, take_part)` | member | opt out / back in; after the draw: opting out = fresh circle for everyone left, opting back in counts from the next draw |
| | `santa_status(event_id)` | member | drawn yes/no, count in the round, count waiting for the next draw, small-group warning — never pairs |
| Expenses | `add_expense(event_id, amount, description?, contains?, split_among?, exclude?, item_id?)` | member | payer = caller; default split = members who consume it |
| | `update_expense(expense_id, …, item_id?)` / `delete_expense(expense_id)` | payer or host | amount only → same people; labels/lists → re-decided; `[]` clears a list; `item_id=''` unlinks |
| | `list_expenses(event_id)` | member | expenses with their shares, and payments |
| | `settle_up(event_id)` | member | everyone's balance (paid, share, payments, net; removed guests with money included) + the transfers that settle it (one tool: same calculation) |
| | `record_payment(event_id, amount, to_user? \| from_user?)` / `delete_payment(payment_id)` | member / sender, receiver or host | money you sent (to_user) or received (from_user, e.g. cash); works with removed guests still in the books |

**Resources** (Markdown, members only, same checks as tools): `event://{event_id}/summary` (details, guests and what they don't consume, list progress, money and your balance, Santa status), `event://{event_id}/shopping-list` (grouped by who's buying, estimates + paid)
**Prompt:** `plan_event(what?, when?)` — guides the model through creating an event, inviting guests, building the list (with labels), Santa setup and money.

Privacy rule to test hard: no tool, resource or error message may leak another person's Santa pair — including the host's.

Display names (decided 2026-11-29): a user's name is set once, when the user is created (`eventer-mcp user create
--name`, or Project 2's admin endpoint). There is no rename tool in v1 (prevents impersonation); the auto-created local
user is called "Me".

Fair splitting (decided 2026-11-30): consumption labels from a fixed list (`meat`, `fish`, `pork`, `alcohol`,
`dairy`). Items and expenses say what they contain; members say what they don't consume. By default an expense is
split only among members who consume it (wine without non-drinkers, meat without vegetarians). Explicit
`split_among` / `exclude` override. The model translates plain language into labels; the server applies the rule.
Each person records what THEY paid for an item with `add_expense(item_id=…)` (labels from the item); the shopping
list shows "estimated ₪120, paid ₪95".

Expenses (decided 2026-12-01, revised 2026-12-02 after review - like Splitwise): shares are FIXED when an expense is
added, among the current members who qualify, and stored. So someone joining later doesn't share earlier costs (an
edit of the labels / lists can re-decide to include them), and changing what you consume later can't dodge an old
share. Fixing only the amount keeps the same people. Nobody qualifying = refused. The payer or the host can edit or
delete an expense; the sender, the receiver (a payment that never arrived) or the host can delete a payment.
Removing a guest keeps their money in the books: their expenses, shares and payments still count, settle_up shows
them by name, and others can record paying them back or receiving their cash ("Dana paid me", from_user). When an
expense is re-decided (labels / lists edited), removed guests who shared it keep their place - money never moves
silently - but the host can always fix it by hand: split_among names exactly who shares it, exclude drops someone.
Removed guests can only LOSE shares, never gain new ones (they can't see or dispute charges): new expenses accept
current members only; an edit may exclude a removed guest, or keep one who already shares that expense.
A removed guest's balance never gets worse unless the host changes it: their share is capped at what it was
(the rest goes to current members), members can only pay them back what they're still owed (checked under a
lock), and only the host can delete a payment they sent.
Every member sees every expense and payment.
(Superseded 2026-12-01 choices: live shares; removed guest's money deleted - both gave wrong totals, see review.)

Items (decided 2026-11-30, after the M2 review):
- `claim_item(quantity=N)` SETS the caller's total (safe to retry; smaller = reduce; 0 = drop).
- "Done": someone bringing it can mark it done only when fully claimed. The host can close it anyway: unclaimed
  units are dropped ("we needed less"); if nobody claimed it, the host brought it. The host can reopen it
  (`reopen_item`). While done, claims and quantity are frozen; removing a guest keeps their claims on done items.
- Item label "pork" also counts as "meat" (items only: a vegetarian never pays for bacon; someone avoiding only pork
  still pays for beef). `excludes` stays visible to all members.
- Moving the event date later extends still-valid invites to cover the new date (never shortens).

Secret Santa (decided 2026-11-30):
- OPTIONAL per event: there is no Santa until the host sets it up (`santa_setup`). Without it, Santa tools answer
  "Secret Santa isn't set up for this event" and nothing else changes.
- Wishlists are optional for each person: anyone may write one or not. With none, their Santa sees
  "no wishlist — surprise them". (No event-wide on/off switch.)
- The draw is ONE BIG CIRCLE (A→B→C→…→A): no two people simply swap gifts. Exclusions (e.g. couples) are symmetric
  and always respected.
- Everyone in the event takes part unless they opt out (stored: only opt-outs + wishlists, so "taking part" =
  members minus opt-outs - nothing to keep in step). Guests joining before the draw are included automatically.
- After the draw (decided 2026-12-01, replacing "repair the circle"): someone leaving (opt out or removed) → a FRESH
  circle for everyone still taking part; opting out always works. If no circle is possible, the draw is cleared and
  the host fixes exclusions and draws again. Someone joining or opting back in → in from the NEXT draw (a host
  reset + draw, or a fresh circle drawn because someone left); status shows how many are waiting. Why: with small repairs, whoever's target changed could work out another person's pair
  from what they knew before (review of PR m3-santa). Cost: people may need a new gift.
- Small groups (decided 2026-12-01, accepted limit): in small or heavily excluded groups (3 people in any Secret
  Santa; 4 with a couple excluded; 6 where one person may only sit between two others) someone can work out ANOTHER
  person's pair - often who has them - from their own target. The one-circle rule stays; the draw happens,
  `santa_status.easy_to_guess` is true and the host is warned. Checked exactly (every possible circle) for up to 7
  people; bigger groups aren't checked. The warning can hint that exclusions exist - exclusions aren't secret.
- A wishlist is visible only to that person's Santa (with their name). Nobody — not even the host — ever sees another
  person's pair, in any tool, resource or error message.

Currency (decided 2026-12-01): amounts are never converted, so the event currency can change only while the event
has no amounts (budget, item estimates, Santa budget). "Set the currency before adding prices."

Guest data visibility (decided 2026-11-28): **dietary needs are visible to every member** (needed to plan food);
a guest's **notes are visible only to the host and that guest**. Non-members see nothing ("Event not found").

## 10. Algorithms

- **settle_up:** compute net balances; greedy-match largest debtor with largest creditor → at most n−1 transfers.
  (True minimum is NP-hard; document that greedy is the standard practical choice.) Deterministic ordering for tests.
- **santa_draw:** random assignment where nobody gets themselves or an excluded partner (symmetric exclusions).
  Shuffle + backtracking; seedable RNG for tests; clear error if no valid assignment exists
  (e.g. 2 people who exclude each other). Property-test with `hypothesis`: valid permutation, no self, no exclusions.
- **Split remainders:** when amount doesn't divide evenly, distribute leftover agorot deterministically (e.g. by member order).

## 11. Tech stack

- Python 3.12+, `uv` for env/packaging. Dev machine: Windows.
- **Official MCP Python SDK v2** (`mcp>=2.3,<3`, class `MCPServer` from `mcp.server`; `FastMCP` was renamed).
  v1 snippets (`mcp.server.fastmcp`) are outdated. Docs: https://py.sdk.modelcontextprotocol.io/
- SQLModel (SQLAlchemy) + SQLite; Postgres when hosted; Alembic from M6
- pytest, anyio, hypothesis, pytest-cov; ruff (lint+format); pyright (basic)
- GitHub Actions CI (ubuntu + windows); Dockerfile for hosting
- Test with MCP Inspector, then Claude Desktop

## 12. Repo layout

See `PLAN.md` §1.5. Repo/package name: `eventer-mcp` (import name `eventer_mcp`).

## 13. Plan & acceptance criteria

Milestones M0–M7 with step-by-step tasks and done-checks: `PLAN.md` §3.
M0 setup (→Nov 25) · M1 events/identity/invites (→Nov 28) · M2 items (→Dec 1) · M3 Santa (→Dec 4) ·
M4 expenses (→Dec 8) · M5 Claude polish (→Dec 10) · M6 hosting (→Dec 14) · M7 ship (→Dec 24–25, after P2's launch).

If behind schedule, cut in this order: OAuth stretch → resources/prompt polish → Postgres (stay on SQLite on a volume).
Never cut tests for Santa privacy or settle-up.

## 14. Definition of done

- [ ] Published package (`uvx eventer-mcp` works) + MCP registry listing
- [ ] Hosted HTTP endpoint working for multiple users
- [ ] README: pitch, demo GIF, install for Claude Desktop/Code, tool table, architecture diagram, design decisions (identity, money, algorithms)
- [ ] CI green; ≥80% coverage on services + algorithms
- [x] All 6 scenarios verified in Claude Desktop (locally, 2026-12-06; re-run against the hosted URL in 6.4)
- [ ] Project added to LinkedIn Projects + one post

## 15. How Project 2 will use this

Project 2 (`eventer-agent`, a Telegram bot, built Dec 8–20 in parallel, party Dec 31) runs Claude via the API with
this server as its tool layer, calling it over HTTP with each guest's own token (created through the admin endpoint,
6.2). Its plan (`project-2/PLAN.md`, draft) uses its own agent loop + MCP client rather than the Messages API MCP
connector, so it also works against a local server and can filter tools per chat. Keep the tool descriptions
model-friendly and the hints (read-only / destructive) right: Project 2 uses them to decide what needs a confirm
button. Its eval suite will exercise these same tools.

## 16. Open questions

Resolved 2026-11-23: name = `eventer-mcp`; code on George's Windows PC (`D:\projects\eventer-mcp`) + GitHub,
George implements with Claude Code; users via CLI/admin endpoint only; dev OS = Windows.
Resolved 2026-12-06 (task 6.0): hosting = Render free web service + Neon free Postgres; Render Starter ($7/month) only if the
~1 min wake-up after 15 idle minutes is still annoying with a wake-up call from Project 2.

## 17. Working agreements for agents

- Short replies; show progress via the task list.
- Don't publish to PyPI/registry, deploy, or create accounts without George's explicit OK (they use his accounts).
- Never commit secrets/tokens; use `.env` + `.gitignore`.
- Update `PROJECT_MEMORY.md` (progress log + decisions) at the end of each working session.

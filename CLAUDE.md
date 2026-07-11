# Catalyst Desk — Project Context

Bitemporal TMT catalyst research and forecasting system. AI agents watch ~30
tech stocks, make graded probability forecasts on catalysts, and keep
tamper-evident receipts. The moat is the accumulated graded ledger, not the
models. AGENTS.md is the binding constitution — read it first; §1 invariants
are non-negotiable, §12 non-goals are closed-PR offenses.

## North star (set 2026-07, horizon 2027-01)

Beat a Goldman Sachs junior TMT analyst on the information-processing 60% of
their job, at ~1% of the cost, with receipts. Scoreboard and build order:
`docs/roadmap-6-month.md`. Business context, economics, exit thinking:
`docs/economics-and-design-constraints.md`.

## Architecture invariants (violating these kills the product)

- **Bitemporal everywhere**: every fact has `knowledge_time`; agent-facing
  reads filter `knowledge_time <= as_of`. Ledger tables are append-only,
  enforced by DB triggers (`forbid_mutation()` in migration 0001).
- **The DB clock is the single time authority.** Live handlers take `as_of`
  from `SELECT now()`, never the app clock (clock skew made fresh rows
  invisible to their own follow-up jobs — real bug, fixed).
- **Agents are stateless functions**: typed input → one LLM call →
  schema-validated JSON → logged to `agent_calls`. No frameworks, no memory
  objects, no agent-to-agent chat. "Humanity" goes in prompts and inputs,
  never hidden state.
- **Generative proposes, deterministic disposes**: orchestration is the
  Postgres job queue + state machine (`desk/pipeline/`), never an LLM.
  Sizing/risk/scoring are pure code forever.
- **Evidence discipline**: claims must cite a stored `documents` row and the
  quote must literally appear in it (`verify_quote_spans`). Web content is a
  *fetcher* source only — fetched bytes get stored as documents before an
  agent may cite them; search results are never evidence.
- **Replay is the definition of done**: `python -m desk.replay --case X
  --as-of T` must exit 0. Anything that breaks replay is wrong.
- **Human gate**: only a `human:<name>` actor via the authenticated API moves
  IN_REVIEW → ACTIVE/REJECTED.

## Pipeline (all wired and tested end-to-end)

sensors (EDGAR poller, FMP earnings-date change; deterministic) → document
stored+parsed → triage (haiku) → material? → case TRIGGERED→TRIAGED →
research (sonnet, cited claims) → forecast (opus, persists
forecast_contracts + forecasts) → challenge (sonnet, contrary evidence) →
IN_REVIEW → human review → ACTIVE → deadline → RESOLVING→RESOLVED→SCORED
(Brier/log) → CLOSED. Orchestrator: `desk/pipeline/orchestrator.py`.
Handlers are idempotent against at-least-once job delivery (state-checked).

## Key implementation facts

- Model tiers in `config/models.yaml` (haiku/sonnet-5/opus-4-8). No sampling
  params — `temperature` 400s on current Claude models. `batch: true` per
  tier = Message Batches API, 50% cheaper, minutes latency; worker heartbeats
  locks so batch calls survive the 15-min stale-lock reaper.
- Auth: single bearer token (`API_BEARER_TOKEN`), fails closed 503 if unset;
  `/healthz` and static `/dash` exempt.
- Dashboard: `dash/index.html`, single file, canvas pixel office served at
  `/dash`; read-only except review buttons (which use the normal API).
  Art overhauled 2026-07-11 (suited sprite agents, modern office).
  `?demo=1` = client-side canned data, no auth (offline demos);
  `?tab=metrics` deep link. **Iterate art via playwright screenshots of
  the demo mode — never draw blind.**
- `schema_version` column on forecast_contracts/forecasts (currently 'v1');
  migrations forward-only, never edit applied migration files (hash-checked).
- Tests: `uv run pytest` — full suite runs against local Postgres.
  `tests/test_pipeline_flow.py` is the end-to-end reference (stubs
  `call_anthropic` at the exact API seam).
- Dev box: Postgres 16 as Windows service `postgresql-x64-16`
  (superuser postgres/postgres, app user desk/desk, db `desk`), migrations
  applied, universe seeded (30 entities / 150 aliases). If no Postgres:
  `uv run --with pgserver` bootstraps an ephemeral one for tests.
- Always run `uv run ruff check` and `uv run pytest` before committing.

## Prioritized backlog (agreed 2026-07-10, in order)

1. **Prompt overhaul** — superforecaster procedure (outside view/base rates,
   decomposition, premortem, explicit updating) in `desk/agents/prompts/`;
   enable adaptive thinking for forecast/challenge; inject calibration
   self-feedback (system's own Brier by category, queried from ledger) into
   forecast prompts.
2. **Telegram alerts** — case opened / IN_REVIEW / dislocation → push. The
   user's core pain is "I'm human, I miss movements."
3. **Dislocation scanner** — deterministic: >2σ move vs 60-day vol on
   `price_snapshots`, no open case → auto-triage. NOT an LLM.
4. **Macro calendar** — CPI/FOMC/jobs dates as a table; inject into
   `market_context` so contracts don't straddle macro coin-flips.
5. **Transcripts ingestion** (FMP) — earnings calls are the #1 junior-analyst
   workload; prerequisite for earnings-night flow.
6. **Scout agent** (pull side) — per-case web search/fetch; everything it
   reads is stored as a document before citation.
7. **Morning Brief** artifact, **KPI ledger** (point-in-time KPI store),
   earnings-night flow, drafted research notes, expectation-gap screen,
   benchmark report page. See roadmap doc.
8. Dashboard art overhaul (screenshot-driven).

Push = deterministic sensors, never agents. Pull = the scout agent.

## Deferred / non-goals reaffirmed

Trading/PM layer is phase 1.5, gated on ≥1 quarter of resolved contracts
with calibration beating implied moves (it's a query, not a debate).
Universe is a hand-picked watchlist by design — the system finds catalysts
within it, not new stocks. Reddit/Twitter ingestion deferred (ToS/cost/noise).
No k8s, no microservices, no vector DB, no build-step frontend.

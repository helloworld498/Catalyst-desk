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

- Model tiers in `config/models.yaml` (fast=DeepSeek V4 Flash via OpenRouter,
  mid=Grok 4.5 via OpenRouter, research=Sonnet, deep=Opus). No sampling
  params — `temperature` 400s on current Claude models. `batch: true` per
  tier = Message Batches API, 50% cheaper, minutes latency; worker heartbeats
  locks so batch calls survive the 15-min stale-lock reaper.
- **Prompt caching (revisit with volume):** `desk/agents/runner.py` splits
  stable system vs per-call user. Anthropic research/forecast currently omit
  `cache_control` (write premium not worth it at low volume; research system
  can sit under the cache floor). OpenRouter challenge (Grok) uses sticky
  `session_id` + `only: [xai]`; triage uses ordered provider failover (no
  sticky). **Future agents: before flipping Anthropic cache on for forecast
  or research, measure `agent_calls` spacing/volume and run the break-even
  math — including whether raising the stable prompt past the cache floor
  would pay for itself.** Pricing/TTL notes live in `AGENTS.md` §1.9.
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
- **Day-1 market data (Polygon):** `snapshot_eod` targets the **previous
  weekday**, not Eastern “today” — delayed/starter keys 403 same-day grouped
  bars (`Attempted to request today's data`). Cron: `ops/crontab` 21:45 UTC.
  Idempotent on `(entity_id, trading_date)`. Option chains are live snapshots
  (fetched on the daily run / latest backfill day only). Backfill:
  `uv run python -m desk.jobs.snapshot_eod --backfill-days 60`.

## Scoring-loop semantics (added 2026-07-11 after external review)

- `POST /contracts/{id}/resolve` (human actor) resolves/voids; idempotent —
  same outcome returns the existing resolution, conflicting outcome 409s.
  Corrections are void + new contract, never re-resolution.
- Rejecting a case voids its open contracts (attributed to the rejecting
  human). Deadlines passing during IN_REVIEW warn once but stay eligible —
  the sweep only consumes contracts it can actually transition.
- Challenge with verdict != stands and a suggested delta creates an
  append-only forecast **revision** (`revision_of`); scoring picks the
  latest pre-deadline row, so p1 is scored and Brier(p0)-Brier(p1) measures
  challenge value. p0 is never overwritten.
- Contracts must leave >= 24h review time (MIN_REVIEW_WINDOW, enforced at
  the validation seam with retry-with-error).
- Agents may only cite documents from the evidence set supplied to that
  call; case_id echoes are checked; referential checks use the call's
  as_of, not now(). ALL trigger data (incl. FMP earnings-date changes) is
  stored as a document before any agent reads it.
- Evaluation claims follow `docs/evaluation-protocol.md` (pre-registered
  baselines, inclusion rules, ~350-resolution power reality). Raw mean
  Brier is not skill; never claim skill without baseline-relative numbers.

## Prioritized backlog (updated 2026-07-11, in order)

1. **Telegram alerts** — case opened / IN_REVIEW / dislocation → push. The
   user's core pain is "I'm human, I miss movements."
2. **Dislocation scanner** — deterministic: >2σ move vs 60-day vol on
   `price_snapshots`, no open case → auto-triage. NOT an LLM.
3. **Macro calendar** — CPI/FOMC/jobs dates as a table; inject into
   `market_context` so contracts don't straddle macro coin-flips.
4. **Transcripts ingestion** (FMP) — earnings calls are the #1 junior-analyst
   workload; prerequisite for earnings-night flow.
5. **Ops hardening** — worker service definition, DB-aware healthz, queue
   age/dead-job metrics + alerts, backups; deterministic execution keys +
   batch provider-request-id resume before flipping `batch: true`.
6. **Replay → audit-reconstruction upgrade** — store input row hashes +
   code/prompt/config versions per call; verify prompt hashes; event-sourced
   case state (review doc P1).
7. **Scout agent** (pull side) — per-case web search/fetch; everything it
   reads is stored as a document before citation.
8. **Shadow debate experiment** (per evaluation-protocol arms A-D) — needs a
   DeepSeek/OpenAI-compatible provider seam + forecast_initial/revision
   split. Shadow-only until the power target; NOT an architecture rewrite.
9. **Morning Brief**, **KPI ledger**, earnings-night flow, expectation-gap
   screen, benchmark report page. See roadmap doc.
10. Option-chain storage diet (derived fields + compressed raw artifact) and
    a properly interpolated 30-day IV.

Push = deterministic sensors, never agents. Pull = the scout agent.
Prompt overhaul + calibration self-feedback: DONE 2026-07-10.
Scoring loop, revisions, evidence boundaries, implied-move + EDGAR fixes:
DONE 2026-07-11.

## Deferred / non-goals reaffirmed

Trading/PM layer is phase 1.5, gated on ≥1 quarter of resolved contracts
with calibration beating implied moves (it's a query, not a debate).
Universe is a hand-picked watchlist by design — the system finds catalysts
within it, not new stocks. Reddit/Twitter ingestion deferred (ToS/cost/noise).
No k8s, no microservices, no vector DB, no build-step frontend.

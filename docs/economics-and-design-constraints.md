# Catalyst Desk — Launch Economics & Design Constraints

Status: reviewed against the v0 codebase on 2026-07-10. Each claim below is
marked **verified**, **corrected**, or **gap** (assumed by the plan but not
yet in the repo).

---

## 1. Profitability model

### Stage 1 — trading our own book (evaluation instrument, not revenue)

- Book size: $100–300K, event-driven single-name TMT.
- Universe throughput: ~40–60 catalysts/quarter → 15–25 tradeable intents
  after the expectation-gap filter and risk gate → **60–100 trades/year**.
- Per-trade economics: 1–3% expected edge after costs; at 3–5% sizing on a
  $200K book that is $60–300 expected per trade → **$5–25K/year expected**,
  standard deviation larger than the mean.
- Opex (data + inference + infra): $10–20K/year → Stage 1 PnL is
  **~break-even in expectation, negative in many sample paths**.

**Conclusion (unchanged):** the live book exists to produce the attribution
ledger and prove paper-to-live translation. Size it to survive, not to
matter. Sizing up because "it's working" is a kill-criteria failure.

### Stage 2 — where the money is

- 4 clients × $40–60K ACV = **$160–240K ARR**.
- Cost base: data at credible tier ($30–70K), inference ($15–30K/yr across
  tenants), infra ($5–10K), founder salaries as the real burn.
- **Gross margin 70%+** once data licensing amortizes across clients — data
  is fixed per universe, not per client. This is the whole business case.
- **Margin killer: redistribution licensing.** If clients see vendor-derived
  raw numbers, vendors reprice from "internal use" to "redistribution"
  (3–5× the data line). Mitigation is already in the architecture: the API
  and dash expose only our derived values and our own event ledger, never
  raw vendor rows. Keep it that way — it is the gross margin.
- Break-even at two founders on poverty wages: **~3 clients**.

---

## 2. Data spend timeline

### Now (day 1) — corrected numbers

| Item | Plan said | Reality check |
|---|---|---|
| Polygon stocks EOD | in "$100–200/mo" | Starter tier ~$29/mo — fine |
| Polygon **options chain snapshot** | (same bucket) | **CORRECTED:** `desk/ingest/polygon_eod.py` calls `/v3/snapshot/options/{ticker}` for the full chain incl. IV/greeks. That endpoint has historically required the Options **Advanced** tier (~$199/mo alone). Verify against current Polygon plans **before paying** — a trial key or one support email settles it. |
| FMP consensus/transcripts | $30–60/mo | ~$22–69/mo depending on tier — fine |
| EDGAR | free | Verified free. Our poller is rate-limited to 2 req/s (limit is 10) and sends the required contact-email User-Agent. |

- **Realistic day-1 total: ~$230–260/mo (~$2,800–3,100/yr)** if the option
  surface fields ship from day 1 — not the $150/mo / $1,800/yr in the plan.
- **Cheaper alternative:** launch stocks-only (~$60/mo all-in) and leave
  `option_surface_snapshots` empty for the first months. The three derived
  option fields are additive; the ledger design doesn't care when a source
  starts. Decide on price, not architecture.
- **Why "now" is real:** FMP consensus is **not point-in-time**. The system
  manufactures its own point-in-time history by snapshotting daily into the
  bitemporal ledger. Every day the cron isn't running is history that can
  never be bought back.
- **Licensing correction (2026-07-11):** individual/consumer data tiers
  (Massive née Polygon, FMP) are licensed for **personal, non-business use**.
  Fine for Stage 1 (trading our own account); the moment any client or
  design partner sees output derived from the data, commercial/business
  licensing is required — and FMP treats display/redistribution as a
  separate commercial tier. Budget the business tiers into any client-facing
  economics and verify derived-data rights in writing before the first demo.

### Month ~4 — the one real purchase

- Zacks-class point-in-time estimates **backfill**: ~$10–30K, quote-dependent.
- Needed when transmission-layer work and backtests start, not before.
- **Fire the quote request email now** (costs nothing, takes days-to-weeks to
  come back, gates the month-4 decision).
- If cash is tight it can slip: forward-collected data compounds regardless;
  you just can't backtest before your own start date.

### After first client

- Enterprise licenses (IvyDB, premium transcripts, redistribution rights) —
  client-funded, never before.

---

## 3. Inference cost architecture

- Naive design (frontier model reads everything daily, full context):
  **$2–5K/month per universe** and grows with clients.
- Disciplined design: **<$500/month.** Implemented in v0:
  - 3-tier routing in `config/models.yaml`: triage → `claude-haiku-4-5`,
    research/challenge → `claude-sonnet-5`, forecast → `claude-opus-4-8`.
    Triage (90% of volume) runs on the cheapest tier.
  - Content-hash dedup: `documents.content_sha256` is unique — the same
    10-K is never stored or parsed twice.
  - Evidence is truncated and scoped per case, not "entire corpus per call."
- **Additional lever not in the original plan:** all agent calls are EOD and
  non-latency-sensitive → the Anthropic **Message Batches API is a flat 50%
  discount** and fits this workload exactly. Follow-up PR; takes the
  disciplined figure to ~$250/month.

---

## 4. Design constraints — status against the v0 codebase

Ordered by cost-of-being-wrong.

| # | Constraint | Status |
|---|---|---|
| 1 | **Bitemporal everywhere** — event_time + knowledge_time, append-only, every read path filters `knowledge_time <= as_of` | ✅ Implemented and enforced at the DB level (`forbid_mutation()` triggers on every ledger table); covered by `tests/test_bitemporal.py` |
| 2 | **Deterministic core, LLMs at the edges** — no stateful agent frameworks, plain job queue orchestration | ✅ `desk/pipeline/orchestrator.py` + Postgres job queue; agents are stateless typed functions (`desk/agents/runner.py`); replay via `python -m desk.replay` exits 0 in the end-to-end test |
| 3 | **Entity resolution as explicit component** — effective-dated ID mappings | ✅ `entity_aliases` with `valid_from`/`valid_to`/`knowledge_time`. ⚠️ Namespace CHECK stops at `ticker/cik/polygon/fmp/edgar` — **add `zacks` and `option_root` via migration when those integrations land** |
| 4 | **Schema versioning on contract objects** | ⚠️ **GAP.** `cases.policy_version` exists; `forecast_contracts` and `forecasts` carry no `schema_version`. Add a defaulted column + version constant in a small migration **before** the schema churns (~month 3). Cheap now, history-destroying later |
| 5 | **Abstention as first-class outcome** | ✅ `forecasts.abstained` + `abstain_reason`, XOR-enforced in Pydantic **and** Postgres (migration 0002); abstained-only cases still resolve and close |
| 6 | **Inference cost tiers + caching** | ✅ See §3 |
| 7 | **Pessimistic, versioned paper-fill simulator** | ❌ Not built — **intentionally** (AGENTS.md §12 excludes all trading code from v0). Phase 1.5. Carry the requirement forward verbatim: fills at bid/ask ± slippage, signal→fill latency, no fills through gaps, simulator version stamped on every paper record |
| 8 | **Daily human loop ≤45 min, instrumented** | ⚠️ **GAP.** Review API (`POST /cases/{id}/review`) and `/events` exist; `desk/scoring/calibration.py` has reliability bins. Missing: ranked morning queue, calibration-drift flags surfaced anywhere, and review-time logging. The `human_review` case_events carry timestamps, so measurement is derivable — but nothing computes it |
| 9 | **What not to build** | ✅ Enforced: one monolith, one Postgres, one worker type, single-token auth, no vector DB / k8s / streams / microservices |

### Other implemented guarantees worth citing to investors

- Every agent call logged with prompt hash, model id, token counts, cost
  column, and validity — the "3,000 timestamped predictions" claim is
  generated by the schema, not by a marketing export.
- Quote-span verification: any claim whose quoted evidence isn't literally
  present in the cited document is rejected before it enters the ledger.
- Human review is a hard gate: nothing reaches ACTIVE without a
  `human:<name>` actor recorded in the event log.

---

## 5. Near-term action list

1. **Polygon EOD session dating (fixed 2026-07-14)** — delayed plans 403
   same-day `/v2/aggs/grouped/...`. `desk/ingest/polygon_eod.py` now defaults
   to the **previous weekday**; cron still 21:45 UTC. Backfill with
   `--backfill-days 60`. Re-verify `/v3/snapshot/options` is on the paid tier
   (endpoint returned 200 on the current key). Decision point remains
   ~$60/mo stocks-only vs ~$230/mo with options.
2. **FMP + Polygon signups** → fill `.env` → start the crons. The ledger
   clock starts the day the pipeline runs. **Status:** crons are live;
   consensus snapshots writing; prices were empty until the EOD date fix.
3. **Zacks quote request** — fire and forget today; gates month-4.
4. **VPS + Postgres 16** — one box, systemd worker + cron (see
   `ops/crontab`). No container orchestration.
5. **§6.4 news ingest** — first follow-up PR. Schema and orchestrator
   already accept `source_type='news'`; only the fetcher module is missing.
6. **Migration: `schema_version` on contract objects** (gap #4) — do it
   while the tables are empty.
7. **Batch API for agent calls** — 50% inference discount, EOD workload,
   no design change.

---

## 6. Investor framing (unchanged, endorsed)

Lead with **graded, not AI**: the system makes specific, deadline-bound,
checkable predictions; reality grades every one; the timestamped,
tamper-evident grade history is the moat — it cannot be bought or faked,
only earned by running daily, and a later competitor is permanently behind
by exactly their lateness. Year 1: we are the customer (trading covers data
costs; the track record is the product demo). Year 2: ~$50K/yr per fund vs
$200–400K per human analyst covering a third of the names. Data cost is
fixed per universe → every client after the third is mostly margin.
Break-even ≈ 3 clients; 20 clients ≈ $1M ARR at software margins.

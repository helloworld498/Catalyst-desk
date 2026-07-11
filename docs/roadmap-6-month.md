# Six-Month Roadmap: Beat the Goldman Junior

Goal set 2026-07-10, horizon 2027-01. Beat a junior TMT analyst at Goldman
Sachs on the information-processing portion of their job, at ~1% of the
cost, with receipts. The claim itself must be graded — the benchmark report
(month 4–6) computes this scoreboard from the ledger.

## The scoreboard

| Metric | GS junior | Target (Jan 2027) |
|---|---|---|
| Names under continuous coverage | ~10–15 (supporting role) | 30 |
| Filing → structured, cited take | hours to next morning | < 15 minutes |
| Earnings call → summary + surprise vs consensus | same night, serial | same night, all names in parallel |
| Cost per covered name per month | ~$1,500+ (comp ÷ coverage) | < $20 |
| Coverage completeness | human — misses things | 100% of filings, provable from ledger |
| Accuracy | ungraded, forever | graded, Brier-tracked |
| Availability | ~70 h/wk, sick days, boredom | continuous |

The unfair advantage is the last three rows: we don't have to be smarter
than the junior — we are graded while they are not, and we never miss.

## What a junior actually does (the job being benchmarked)

1. Earnings nights: listen to the call, update the model, first-pass take by
   morning (largest workload)
2. Read every filing/8-K on covered names, flag material items to seniors
3. Maintain the numbers: comps tables, KPI tracking, estimate changes
4. Morning prep: overnight news distilled before 7am
5. Draft notes; pull data on request

## Build order

### Month 1 — the sensory floor
- Prompt overhaul: superforecaster procedure (outside view/base rates,
  decomposition, premortem, explicit updating); adaptive thinking on
  forecast/challenge tiers; calibration self-feedback injected into the
  forecast prompt from the ledger's own Brier-by-category
- Telegram alerts (case opened / IN_REVIEW / dislocation)
- Dislocation scanner (deterministic, >2σ vs 60-day vol, auto-triage)
- Macro calendar (CPI/FOMC/jobs dates → market_context)
- Transcripts ingestion via FMP

### Months 2–3 — the junior's deliverables
- **Morning Brief**: 7am artifact — overnight filings triaged and ranked,
  case movements, macro today, pending reviews
- **KPI ledger**: structured point-in-time KPI store per company/quarter
  (segment revenue, margins, guidance figures), extracted from
  filings/transcripts, bitemporal like everything else
- **Earnings-night flow**: transcript drops → same-night case update with
  surprise-vs-consensus math → phone alert. Head-to-head demo: one earnings
  night, our output vs a junior's 2am draft

### Months 4–6 — the judgment layer
- Scout agent (pull-side per-case web research; stores everything it reads
  as documents before citing)
- Drafted research notes per case (evidence-cited)
- Expectation-gap screen (forecast probability vs options-implied move)
- **Benchmark report page**: computes this scoreboard from the ledger

## Honest can't-beats (by January)

Full three-statement Excel models; expert calls / channel checks; anything
relational or client-facing. The defensible claim is the narrower one:
the information-processing ~60% of the job, at ~1% of cost, graded.

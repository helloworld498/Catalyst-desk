# Phase Plan: 24-Hour TMT Market Intelligence to Validated Strategy

Status: draft, 2026-07-26.

## Objective

Build a point-in-time, replayable TMT system that:

1. monitors relevant global, overnight, premarket, regular-session, and
   after-hours information;
2. estimates market regimes and horizon-specific return distributions;
3. generates timestamped long, short, or abstain research intents;
4. evaluates those intents after realistic costs against SPY total return and
   relevant TMT benchmarks; and
5. may graduate to separately governed live execution only after pre-registered
   evidence of risk-adjusted outperformance.

“Successful trades” cannot be guaranteed. The testable target is positive
after-cost excess return with controlled drawdown over sufficiently large,
strictly out-of-sample samples.

## Current position

The repo has a useful audit and research foundation: bitemporal storage,
append-only evidence, 30-name EOD prices and consensus, SEC/FMP ingestion,
options summaries, deterministic dislocation detection, typed LLM research,
forecast contracts, replay, auto-resolution, and scoring.

It does not yet have live or premarket market data, international cross-market
features, a valuation/KPI model, labels for forward returns, a model-training
pipeline, a portfolio, paper fills, transaction-cost modeling, or evidence of
excess return. Relative to the complete objective, it is approximately 15%
complete. Relative to production live-capital readiness, it is below 10%.

## Product boundary

The current `AGENTS.md` makes intraday monitoring, trading code, and RL explicit
v0 non-goals. Phases 2 and later therefore require a reviewed phase-1.5/2
specification. Live broker integration should remain a separate, isolated
system even if it consumes this repo’s signed research intents.

## Non-negotiable evaluation rules

- Primary benchmark: SPY total return, including dividends.
- Secondary benchmarks: QQQ and an appropriate point-in-time TMT/sector basket.
- Report raw return, excess return, volatility, beta, information ratio,
  Sharpe/Sortino, maximum drawdown, turnover, hit rate, profit factor, capacity,
  and tail loss.
- Include spread, slippage, fees, borrow cost, financing, rejected fills,
  latency, halts, and corporate actions.
- Train/validate/test splits are chronological. Final test and shadow-live data
  are never used for feature selection or tuning.
- Universe membership is point-in-time; delisted names remain in history.
- Every feature, label, model, prediction, research intent, and simulated fill
  has event time, knowledge time, version, and source lineage.
- Compare every learned system with simple baselines: SPY, sector-neutral
  momentum, mean reversion, valuation, earnings surprise, and no-trade.
- No promotion on one attractive backtest or a handful of trades.

## Phase 0 — Stabilize the existing desk

Indicative duration: 2–4 weeks.

Deliverables:

- Commit and deploy the dislocation and auto-resolution work.
- Repair dead-job observability and alert on ingestion/agent failure.
- Restore complete daily-session ingestion and add freshness SLOs.
- Automatically resolve all supported numeric contracts.
- Remove post-event forecast leakage with hard event-time cutoffs.
- Version every contract, prompt, policy, and resolver.
- Produce a daily health report covering source freshness, queue depth,
  invalid-call rate, unresolved contracts, and replay checks.

Exit gates:

- 30 consecutive days without an unnoticed missing market session.
- More than 99% deterministic-job success after retries.
- Every eligible auto-resolution reproducible by replay.
- Zero known post-event forecasts admitted to the evaluation set.

## Phase 1 — Complete the TMT research data model

Indicative duration: 4–8 weeks.

Deliverables:

- Point-in-time quarterly KPI ledger by company and segment.
- Split-adjusted shares, market capitalization, enterprise value, trailing and
  forward valuation multiples, growth, margins, cash flow, and estimate
  revisions.
- Full option-chain feature history where licensing permits: IV term structure,
  skew, realized/implied spread, volume/open interest, and provider Greeks.
- Transcripts, press releases, material news, corporate actions, and earnings
  surprise normalization.
- Explicit missingness and stale-data indicators; missing values are never
  silently forward-filled.

Exit gates:

- At least 95% of covered-company quarters have required KPI fields or explicit
  warnings.
- Valuation calculations reconcile against filings on a sampled audit.
- Every derived field is reproducible as of its original knowledge time.

## Phase 2 — 24-hour market sensing

Indicative duration: 6–10 weeks after data licensing.

Deliverables:

- Premarket, regular-session, and after-hours US quotes/trades with session
  labels and exchange timestamps.
- Relevant Asian and European indexes, ADRs, peers, suppliers, customers,
  semiconductor instruments, rates, FX, commodities, volatility indexes, and
  US index futures.
- Session-aware baselines for gaps, returns, volume, spread, volatility,
  correlation breaks, and cross-market transmission.
- Deterministic event engine for overnight gaps, unusual volume, new
  daily/monthly lows, volatility shocks, and peer divergence.
- Tiered alerting: informational, research-required, and immediate.
- Continuous worker coverage with data-gap detection; “24-hour” means monitored
  sources and automated recovery, not pretending every instrument trades 24/7.

Exit gates:

- Measured event-to-ledger p95 latency within the licensed feed’s target.
- More than 99.9% monitor availability during configured sessions.
- No silent gaps; every outage produces an explicit interval in the ledger.
- Replay reproduces every alert from point-in-time inputs.

## Phase 3 — Define signals and labels before modeling

Indicative duration: 4–6 weeks, overlapping Phase 2.

Deliverables:

- Versioned research-intent schema: long/short/abstain, horizon, entry window,
  target, invalidation, confidence, rationale, and capacity constraints.
- Forward-return labels at fixed horizons (for example 30 minutes, close,
  1/5/20/60 sessions), benchmark-relative returns, realized volatility,
  drawdown, and maximum favorable/adverse excursion.
- Regime labels based only on information observable at label time.
- Leakage tests for timestamps, revisions, survivorship, corporate actions,
  earnings publication, and market-session boundaries.
- Frozen simple strategies serving as mandatory baselines.

Exit gates:

- Label audit passes on sampled events.
- Features cannot access evidence learned after prediction time.
- Baselines produce identical results on replay.

## Phase 4 — In-house supervised market-state model

Indicative duration: 8–12 weeks after sufficient intraday history exists.

Start with supervised probabilistic models, not RL. Candidate model families
should include regularized linear models, gradient-boosted trees, and compact
temporal models. The model predicts distributions or probabilities, not a
single magical future price.

Outputs:

- Market regime probabilities: risk-on/off, volatility expansion/contraction,
  liquidity stress, and TMT-relative strength.
- Per-name horizon probabilities: positive excess return, drawdown threshold,
  and target-before-invalidation.
- Calibrated uncertainty and abstention.

Infrastructure:

- Point-in-time feature builder.
- Reproducible training datasets and immutable manifests.
- Model registry with code hash, feature version, training interval,
  hyperparameters, metrics, and artifact hash.
- Walk-forward training and embargoed validation.
- Champion/challenger inference in shadow mode.

Exit gates:

- Out-of-sample improvement over every simple baseline on pre-registered
  probabilistic and return metrics.
- Calibration remains acceptable by horizon and regime.
- Results survive costs, latency, and reasonable parameter perturbations.
- No single name, month, or market regime explains most measured edge.

## Phase 5 — Pessimistic paper execution and portfolio evaluation

Indicative duration: 8–12 weeks.

This requires approval to supersede the v0 trading-code non-goal.

Deliverables:

- Versioned paper-fill simulator using contemporaneous bid/ask, signal-to-fill
  latency, slippage, partial/rejected fills, gaps, halts, and liquidity limits.
- Append-only intents, simulated orders, fills, positions, marks, costs, and
  attribution.
- Deterministic portfolio construction and exposure limits.
- Daily P&L and attribution by signal, model, feature family, horizon, name,
  sector factor, market beta, and regime.
- SPY/QQQ/sector benchmark comparison and bootstrap confidence intervals.

Exit gates:

- Simulator passes adversarial tests and never fills at unavailable prices.
- At least 200–500 independent-enough paper intents across multiple regimes.
- Positive after-cost excess return with acceptable drawdown in untouched
  walk-forward data.
- Performance remains positive under worse-than-assumed costs.

## Phase 6 — Offline RL research

Indicative duration: 12–20 weeks after Phase 5 data is trustworthy.

RL is a portfolio/action-policy experiment, not the primary price-prediction
model. The supervised model estimates state and outcomes; RL may choose among
bounded actions such as abstain, small long, small short, hold, or reduce.

Build order:

1. Contextual bandit for one-step action selection.
2. Offline RL on logged paper-policy data with conservative objectives.
3. Only if justified, a sequential policy for position management.

Controls:

- Reward includes excess return, costs, drawdown, turnover, liquidity, and
  concentration penalties.
- Behavior-policy probabilities are logged for off-policy evaluation.
- Conservative/offline algorithms only; no uncontrolled exploration with
  capital.
- Fixed action bounds and deterministic risk constraints sit outside the model.
- Compare against supervised-score ranking and simple deterministic allocation.
- Stress distribution shift and reject policies that exploit simulator bugs.

Exit gates:

- Multiple off-policy estimators agree within pre-registered tolerances.
- RL improves untouched shadow results over the supervised deterministic policy
  after costs and at equal or lower risk.
- Gains persist in prospective shadow operation; backtest-only gains do not
  qualify.

## Phase 7 — Prospective shadow-live proof

Minimum duration: 3–6 months; longer if event count is low.

Deliverables:

- Predictions, intents, and simulated fills committed before outcomes.
- Weekly locked performance report with no retroactive exclusions.
- Drift monitoring for features, calibration, execution costs, and regimes.
- Kill criteria for loss, drawdown, stale data, model disagreement, and
  unexplained behavior.

Promotion gates:

- Positive after-cost excess return against SPY and relevant TMT benchmarks.
- Positive information ratio with uncertainty reported.
- Drawdown and tail risk within pre-registered limits.
- No unresolved audit, leakage, data-rights, or simulator issue.
- Independent review of code, data lineage, and operational controls.

## Phase 8 — Constrained live pilot

Earliest plausible timing: after Phase 7; never calendar-driven.

Keep brokerage credentials and execution outside the research monolith.
Begin with capital small enough that loss is operationally irrelevant.

Requirements:

- Explicit legal, tax, broker, market-data, and account authorization review.
- Hard deterministic limits on gross/net exposure, name size, order size,
  liquidity, daily loss, drawdown, and stale data.
- Human kill switch and automatic fail-closed behavior.
- Reconciliation against broker records and complete intent-to-fill audit.
- No model can bypass limits or send arbitrary order parameters.

Scale gates:

- Live results reconcile with shadow expectations after real costs.
- No material control incident.
- Scale increases are slow, pre-specified, and reversible.

## Indicative timeline and staffing

With one strong engineer/researcher, the complete path is likely 18–30 months,
mostly because credible prospective evidence cannot be compressed. With a
small team covering data/backend, quant research, market microstructure, and
TMT fundamentals, software phases may compress to roughly 12–18 months, but
the shadow-live evidence gate still takes calendar time.

The critical roles are:

- data/backend and reliability;
- quantitative research and statistics;
- market microstructure/execution;
- TMT fundamental research;
- security/operations before live capital.

## Immediate next 30 days

1. Finish Phase 0 and keep the existing v0 boundary intact.
2. Write and approve the phase-1.5 data/monitoring specification.
3. Select licensed intraday, extended-hours, international, news, fundamentals,
   and point-in-time estimates sources.
4. Define the research-intent and forward-label schemas.
5. Start collecting point-in-time data continuously; lost history cannot be
   recreated cheaply.
6. Establish the locked SPY/QQQ benchmark report before optimizing signals.
7. Do not start RL until the paper environment and logged behavior policy pass
   audit.


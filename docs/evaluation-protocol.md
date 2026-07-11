# Evaluation Protocol (v1 — pre-registered 2026-07-11)

The claim under test: **the desk produces calibrated probability forecasts on
TMT catalysts with measurable skill over strong baselines.** A raw mean Brier
score is NOT evidence of skill — the system writes its own contracts and a
human resolves them, so selection and resolution rules must be fixed in
advance and versioned. This file is that pre-registration. Changes require a
new protocol version; results are always reported against the protocol
version in force when the forecast was made.

## Contract inclusion rules (v1)

A resolved contract enters the evaluation set iff:

1. The forecast (or its challenge revision) was committed before the case
   left IN_REVIEW, and the case reached ACTIVE via a `human:<name>` actor.
2. The contract resolved non-voided, by deadline, from the pre-stated
   resolution_source.
3. The contract deadline was >= 24h after forecast time (enforced in code).
4. The case was opened by the deterministic pipeline (not manually seeded).

Voided contracts and abstentions are reported separately (abstention rate,
void rate) — never silently dropped, never counted as wins.

## The scored forecast

The latest non-abstained forecast row with knowledge_time <= deadline —
i.e., the challenge revision (p1) when one exists, else p0. Both are always
preserved; `Brier(p0) - Brier(p1)` per contract is the measured value of the
challenge stage.

## Baselines (every forecast is compared against all that exist for it)

| Baseline | Source |
|---|---|
| Naive 0.5 | constant |
| Category base rate | realized event rate of prior resolved contracts in category (walk-forward, no lookahead) |
| Universe base rate | same, all categories |
| Options-implied | implied move / surface where the contract maps to one (expectation-gap screen, when built) |
| Consensus-derived | consensus estimates where the contract is an estimate-vs-actual question |
| Fixed general-model | same contract packet, single frontier-model call, frozen prompt version (arm A of the debate ablation, when built) |

## Metrics

Per contract and aggregated: Brier, log loss; aggregated: relative skill vs
each baseline (mean Brier difference with paired CIs), reliability curve
(calibration), resolution/discrimination, abstention rate, void rate,
coverage (contracts per material event), and latency (document knowledge_time
to forecast knowledge_time).

## Statistical power (order-of-magnitude, not gospel)

External estimate: ~350 resolved binaries to detect a 0.02 Brier edge at 80%
power (~4x that for 0.01). At this desk's volume (~20–40 cases/month) a
persuasive verdict takes 9–18 months. Consequences, adopted:

- Month-4 gate = *directional* evidence (calibration curve not embarrassing,
  point estimate above base rate), never a "proven skill" claim.
- No architecture is promoted or demoted on fewer than ~100 resolutions;
  debate/ensemble arms stay in shadow until the pre-registered power target
  (computed from observed event mix and score variance) is met.
- Ledger age and audit integrity are the marketable asset before skill is
  statistically demonstrable; claims are worded accordingly.

## Debate/ensemble ablation (pre-registered, NOT yet deployed)

Arms on matched shadow contracts: A = single frontier forecast p0;
B = p0 + existing challenge revision (current production path);
C = p1 after independent bull/bear audits + one gated rebuttal;
D = fixed equal-weight log-odds pool of neutral estimates.
Promotion criterion: paired Brier/log-loss improvement on identical
contracts at the power target — never prose quality or a handful of wins.

## Resolution discipline

Resolution requires a `human:<name>` actor via the authenticated API, citing
resolution_document_id where the source is a stored document. Conflicting
re-resolution is refused (409); corrections are void + new contract. The
resolution rules for a contract are the ones written in the contract at
forecast time — a contract that cannot be resolved as written is voided,
and the void rate is itself a reported quality metric.

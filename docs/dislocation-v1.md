# EOD Dislocation Signal v1

The v1 sensor identifies unusually large daily moves for every covered entity,
including entities that already have an open case. It is an EOD research
trigger, not an intraday monitor, recommendation, risk gate, or trading system.

## Deterministic triggers

A signal is written when at least one condition is true:

- absolute daily return exceeds 2.0 times the sample standard deviation of the
  preceding 60 daily returns;
- absolute daily return exceeds 8%; or
- absolute daily return exceeds 5% while volume exceeds 2.5 times the mean of
  the preceding 20 sessions.

The signal also records direction, an equal-weight covered-universe benchmark
return, excess return, five-day return, volume ratio, and drawdowns from the
preceding 20- and 60-session closing highs. Optional measurements remain null
when the source history is unavailable.

## Existing cases

The scanner never suppresses a signal merely because a case is open. Once the
signal document is parsed, deterministic orchestration appends a
`dislocation_detected` event to the newest nonterminal case. Cases that have
already passed the initial research stage receive a `dislocation` job. The
job creates another schema-validated research call without rewinding case state
or mutating prior research and forecasts.

The dedicated `dislocation` output classifies the move as `explained`,
`partially_explained`, `unexplained`, or `market_transmission`; records thesis,
fundamental, and consensus impact; and identifies urgency, missing evidence, an
observable invalidation condition, and whether a forecast revision should be
reviewed. It cannot execute or recommend a trade.

## Opportunity packet

`GET /dislocations/{signal_id}?as_of=<timestamp>` returns the point-in-time
signal, associated case, matching dislocation assessment, latest forecast,
consensus and options context, and explicit data warnings. A signal or context
row learned after `as_of` is excluded.

## Historical validation

The read-only harness evaluates the fixed v1 rules against stored point-in-time
price history without writing signals:

```bash
uv run python -m desk.dislocations.validation \
  --from 2026-01-01 --to 2026-07-20 --ticker MU
```

The ticker filter controls reported names only; the equal-weight benchmark
continues to use every covered name visible as of the requested timestamp.

## Timing and replay

The production price job currently uses delayed Polygon EOD data, normally for
the previous weekday. This makes v1 suitable for proving the case-update and
opportunity-packet path, but not for claiming intraday reaction speed. Signal
rows and their source documents are append-only, bitemporal, content-deduped,
and visible to replay only after their recorded `knowledge_time`.

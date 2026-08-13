# Catalyst Desk

Catalyst Desk is a bitemporal TMT catalyst research and forecasting system.

The v0 architecture is binding:

- One Python monolith.
- PostgreSQL ledger storage.
- Stateless LLM agents with schema-validated outputs.
- Deterministic orchestration, scoring, replay, and review flow.

## Local Setup

1. Copy `.env.example` to `.env` and fill in credentials.
2. Start PostgreSQL 16 and set `DATABASE_URL`.
3. Run migrations:

```powershell
uv run python -m desk.db.migrate
```

4. Seed the universe:

```powershell
uv run python -m desk.entities.seed
```

5. Run tests:

```powershell
uv run ruff check
uv run pytest
```

## Running

Everything below needs only `.env` filled in (API keys + `API_BEARER_TOKEN`).

```powershell
# job worker (drives parse -> triage -> research -> forecast -> challenge)
uv run python -m desk.jobs.run_worker

# API (bearer token required on every route except /livez and /healthz)
uv run python -m desk.api.serve

# ingestion (normally cron, see ops/crontab)
uv run python -m desk.jobs.poll_edgar
uv run python -m desk.jobs.snapshot_eod
# delayed Polygon plans: defaults to previous weekday; one-shot history:
# uv run python -m desk.jobs.snapshot_eod --backfill-days 60
uv run python -m desk.jobs.snapshot_consensus
uv run python -m desk.jobs.scan_dislocations
uv run python -m desk.jobs.resolve_contracts
uv run python -m desk.jobs.check_health
```

Operational thresholds, readiness semantics, and replay receipts are documented
in [`docs/operations.md`](docs/operations.md).

The resolution job deterministically auto-resolves new contracts that contain
an `auto_resolution` specification and have matching point-in-time Polygon EOD
or FMP earnings evidence. Free-text, unsupported, or missing evidence remains
unresolved rather than being guessed.

Human review moves a case out of `IN_REVIEW`:

```powershell
curl -X POST http://localhost:8000/cases/<case_id>/review `
  -H "Authorization: Bearer $env:API_BEARER_TOKEN" `
  -H "Content-Type: application/json" `
  -d '{"approved": true, "actor": "human:you"}'
```

The API binds to `127.0.0.1:8000` by default so it is private to your machine.
Override with `API_HOST` or `API_PORT` in `.env` if needed.

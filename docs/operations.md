# Operations

The operational checks are intentionally conservative. Process readiness is
separate from feed health: `/healthz` returns `503` only when PostgreSQL is
unreachable or migrations are missing or mismatched. A stale vendor feed
appears in the latest operational report and alerts without causing a restart
loop.

## Deploy

Apply migrations before restarting the API or worker:

```powershell
uv run python -m desk.db.migrate
```

Then verify both endpoints:

```powershell
curl http://127.0.0.1:8000/livez
curl http://127.0.0.1:8000/healthz
```

`/livez` proves the process can answer. `/healthz` verifies the database and
the exact SHA-256 of every migration, and includes the latest operational
health report when one exists.

## Health Policy

`python -m desk.jobs.check_health` appends a `health_reports` fact. The cron
entry runs it every five minutes. An alert opens only after two consecutive
degraded reports have the same fingerprint, and a recovery is appended once
the system is healthy again.

- Deployment warmup: 24 hours before a never-seen source can alert.
- Runnable queue warning: older than 30 minutes.
- Running-job critical alert: older than 20 minutes.
- Dead job: critical.
- Daily sources: stale after 48 weekday hours or 96 weekend hours.
- EDGAR: checked only Monday-Friday, 10:30-22:59 UTC; stale after 45 minutes.
- Agent validity: warns above 25% invalid calls only after at least five calls
  in 24 hours.
- Overdue open contracts: warning.

Health alerts use the existing Telegram sender and append delivery receipts to
`operational_alert_deliveries`. Errors persisted by source runs are truncated
and common API-key/token query forms are redacted.

## Audit Ledgers

`source_runs` records immutable start and terminal facts for each sensor run.
`job_events` records every queue transition. Agent calls store the input hash,
source-row hashes, evidence document hashes and times, prompt/schema/policy
versions, and the model configuration hash.

Replay verifies the stored prompt and input hashes and document visibility:

```powershell
uv run python -m desk.replay --case <case_id> --as-of <timestamp-with-timezone>
```

Legacy rows are retained. Migration `0011_temporal_contract.sql` assigns their
best deterministic event time and marks reconstructed values with
`event_time_inferred = true`.

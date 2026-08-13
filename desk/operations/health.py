from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg import Connection

from desk.db.json import jsonb
from desk.db.pool import connection
from desk.ids import new_id

HEALTH_POLICY_VERSION = "health-v1-conservative"
ALERT_AFTER_CONSECUTIVE_REPORTS = 2
DEPLOYMENT_WARMUP = timedelta(hours=24)
QUEUE_WARNING_AGE = timedelta(minutes=30)
RUNNING_CRITICAL_AGE = timedelta(minutes=20)

# Wide windows intentionally avoid noise from holidays and delayed vendor
# availability. The daily-session completeness check catches missing bars
# separately once enough run history exists.
DAILY_SOURCE_MAX_AGE = timedelta(hours=48)
WEEKEND_SOURCE_MAX_AGE = timedelta(hours=96)
EDGAR_ACTIVE_MAX_AGE = timedelta(minutes=45)
DAILY_SOURCES = (
    "polygon_eod",
    "fmp_consensus",
    "dislocation_scanner",
    "resolution",
)


@dataclass(frozen=True)
class HealthReport:
    id: str
    status: str
    fingerprint: str
    checks: dict[str, Any]
    event_time: datetime


def evaluate_health(*, as_of: datetime | None = None) -> HealthReport:
    with connection() as conn, conn.transaction():
        as_of = (
            as_of or conn.execute("SELECT now() AS now").fetchone()["now"]
        ).astimezone(UTC)
        checks, source_row_ids = _checks(conn, as_of)
        failures = sorted(
            check_id
            for check_id, check in checks.items()
            if check["status"] == "degraded"
        )
        status = "degraded" if failures else "healthy"
        fingerprint = _fingerprint(failures)
        report_id = new_id()
        conn.execute(
            """
            INSERT INTO health_reports (
              id, event_time, status, policy_version, fingerprint, checks,
              source_row_ids
            ) VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                report_id,
                as_of,
                status,
                HEALTH_POLICY_VERSION,
                fingerprint,
                jsonb(checks),
                source_row_ids,
            ),
        )
        _append_alert_transitions(
            conn,
            report_id=report_id,
            status=status,
            fingerprint=fingerprint,
            checks=checks,
            event_time=as_of,
        )
    return HealthReport(report_id, status, fingerprint, checks, as_of)


def _checks(conn: Connection, as_of: datetime) -> tuple[dict[str, Any], list[str]]:
    checks: dict[str, Any] = {}
    source_row_ids: list[str] = []

    jobs = conn.execute(
        """
        SELECT
          count(*) FILTER (WHERE state = 'dead') AS dead_count,
          min(run_after) FILTER (WHERE state = 'queued' AND run_after <= %s)
            AS oldest_queued,
          min(locked_at) FILTER (WHERE state = 'running') AS oldest_running
        FROM jobs
        """,
        (as_of,),
    ).fetchone()
    dead_count = int(jobs["dead_count"] or 0)
    checks["dead_jobs"] = _check(
        dead_count == 0,
        value=dead_count,
        severity="critical",
        message="dead jobs require intervention" if dead_count else "no dead jobs",
    )

    oldest_queued = jobs["oldest_queued"]
    queued_age = as_of - oldest_queued if oldest_queued is not None else timedelta(0)
    checks["queue_age"] = _check(
        queued_age <= QUEUE_WARNING_AGE,
        value=int(queued_age.total_seconds()),
        severity="warning",
        message="oldest runnable job age in seconds",
    )

    oldest_running = jobs["oldest_running"]
    running_age = as_of - oldest_running if oldest_running is not None else timedelta(0)
    checks["running_age"] = _check(
        running_age <= RUNNING_CRITICAL_AGE,
        value=int(running_age.total_seconds()),
        severity="critical",
        message="oldest running job age in seconds",
    )

    migration = conn.execute(
        """
        SELECT applied_at FROM schema_migrations
        WHERE filename = '0012_operational_ledgers.sql'
        """
    ).fetchone()
    warmup_until = (
        migration["applied_at"] + DEPLOYMENT_WARMUP
        if migration is not None
        else as_of
    )

    latest_runs = conn.execute(
        """
        SELECT DISTINCT ON (source)
          id, source, event_time, status, run_id
        FROM source_runs
        WHERE status IN ('succeeded', 'failed')
          AND knowledge_time <= %s
        ORDER BY source, event_time DESC, knowledge_time DESC, id DESC
        """,
        (as_of,),
    ).fetchall()
    by_source = {row["source"]: row for row in latest_runs}
    source_row_ids.extend(row["id"] for row in latest_runs)
    max_daily_age = (
        WEEKEND_SOURCE_MAX_AGE if as_of.weekday() >= 5 else DAILY_SOURCE_MAX_AGE
    )
    for source in DAILY_SOURCES:
        row = by_source.get(source)
        healthy, value, message = _source_freshness(
            row,
            as_of=as_of,
            max_age=max_daily_age,
            warmup_until=warmup_until,
        )
        checks[f"source:{source}"] = _check(
            healthy,
            value=value,
            severity="warning",
            message=message,
        )

    if _edgar_expected(as_of):
        row = by_source.get("edgar")
        healthy, value, message = _source_freshness(
            row,
            as_of=as_of,
            max_age=EDGAR_ACTIVE_MAX_AGE,
            warmup_until=warmup_until,
        )
        checks["source:edgar"] = _check(
            healthy,
            value=value,
            severity="warning",
            message=message,
        )
    else:
        checks["source:edgar"] = _check(
            True,
            value="outside_schedule",
            severity="warning",
            message="EDGAR polling is outside its configured UTC window",
        )

    calls = conn.execute(
        """
        SELECT count(*) AS total,
               count(*) FILTER (WHERE NOT valid) AS invalid
        FROM agent_calls
        WHERE knowledge_time <= %s
          AND knowledge_time > %s - interval '24 hours'
        """,
        (as_of, as_of),
    ).fetchone()
    total_calls = int(calls["total"] or 0)
    invalid_calls = int(calls["invalid"] or 0)
    invalid_rate = invalid_calls / total_calls if total_calls else 0.0
    checks["agent_validity"] = _check(
        total_calls < 5 or invalid_rate <= 0.25,
        value={"total": total_calls, "invalid": invalid_calls, "rate": invalid_rate},
        severity="warning",
        message="24-hour invalid-call rate",
    )

    overdue = conn.execute(
        """
        SELECT count(*) AS n
        FROM forecast_contracts
        WHERE status = 'open' AND deadline < %s AND knowledge_time <= %s
        """,
        (as_of, as_of),
    ).fetchone()
    overdue_count = int(overdue["n"] or 0)
    checks["overdue_contracts"] = _check(
        overdue_count == 0,
        value=overdue_count,
        severity="warning",
        message="open contracts past deadline",
    )
    return checks, source_row_ids


def _source_freshness(
    row: dict[str, Any] | None,
    *,
    as_of: datetime,
    max_age: timedelta,
    warmup_until: datetime,
) -> tuple[bool, Any, str]:
    if row is None:
        if as_of < warmup_until:
            return True, "warming_up", "no terminal run recorded during deployment warmup"
        return False, None, "no terminal source run recorded"
    age = as_of - row["event_time"]
    healthy = row["status"] == "succeeded" and age <= max_age
    return (
        healthy,
        {
            "run_id": row["run_id"],
            "status": row["status"],
            "age_seconds": int(age.total_seconds()),
        },
        "latest terminal source run",
    )


def _edgar_expected(as_of: datetime) -> bool:
    # Cron polls 10:00-22:59 UTC Monday-Friday. Delay evaluation until 10:30
    # so deployment and the first poll have room to settle.
    utc = as_of.astimezone(UTC)
    after_first_poll = utc.hour > 10 or (utc.hour == 10 and utc.minute >= 30)
    return utc.weekday() < 5 and after_first_poll and utc.hour <= 22


def _check(
    healthy: bool,
    *,
    value: Any,
    severity: str,
    message: str,
) -> dict[str, Any]:
    return {
        "status": "healthy" if healthy else "degraded",
        "severity": severity,
        "value": value,
        "message": message,
    }


def _fingerprint(failures: list[str]) -> str:
    canonical = json.dumps(failures, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _append_alert_transitions(
    conn: Connection,
    *,
    report_id: str,
    status: str,
    fingerprint: str,
    checks: dict[str, Any],
    event_time: datetime,
) -> None:
    open_alerts = conn.execute(
        """
        SELECT alert.*
        FROM operational_alerts alert
        WHERE alert.status = 'open'
          AND NOT EXISTS (
            SELECT 1 FROM operational_alerts recovery
            WHERE recovery.supersedes_id = alert.id
          )
        ORDER BY alert.knowledge_time
        """
    ).fetchall()
    if status == "healthy":
        for alert in open_alerts:
            conn.execute(
                """
                INSERT INTO operational_alerts (
                  id, event_time, alert_type, status, severity, fingerprint,
                  message, payload, policy_version, supersedes_id
                ) VALUES (%s, %s, 'health', 'recovered', %s, %s, %s, %s, %s, %s)
                """,
                (
                    new_id(),
                    event_time,
                    alert["severity"],
                    alert["fingerprint"],
                    "Catalyst Desk operational health recovered",
                    jsonb({"health_report_id": report_id}),
                    HEALTH_POLICY_VERSION,
                    alert["id"],
                ),
            )
        return

    if any(alert["fingerprint"] == fingerprint for alert in open_alerts):
        return
    prior = conn.execute(
        """
        SELECT fingerprint, status
        FROM health_reports
        WHERE id <> %s
        ORDER BY knowledge_time DESC, id DESC
        LIMIT %s
        """,
        (report_id, ALERT_AFTER_CONSECUTIVE_REPORTS - 1),
    ).fetchall()
    if len(prior) < ALERT_AFTER_CONSECUTIVE_REPORTS - 1 or any(
        row["status"] != "degraded" or row["fingerprint"] != fingerprint
        for row in prior
    ):
        return
    failing = {
        check_id: check
        for check_id, check in checks.items()
        if check["status"] == "degraded"
    }
    severity = (
        "critical"
        if any(check["severity"] == "critical" for check in failing.values())
        else "warning"
    )
    conn.execute(
        """
        INSERT INTO operational_alerts (
          id, event_time, alert_type, status, severity, fingerprint,
          message, payload, policy_version
        ) VALUES (%s, %s, 'health', 'open', %s, %s, %s, %s, %s)
        """,
        (
            new_id(),
            event_time,
            severity,
            fingerprint,
            "Catalyst Desk operational health degraded: " + ", ".join(failing),
            jsonb({"health_report_id": report_id, "checks": failing}),
            HEALTH_POLICY_VERSION,
        ),
    )

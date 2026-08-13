from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from desk.api.app import app
from desk.operations.health import evaluate_health


def _seed_successful_runs(conn, as_of: datetime) -> None:
    for index, source in enumerate(
        ("polygon_eod", "fmp_consensus", "dislocation_scanner", "resolution", "edgar")
    ):
        conn.execute(
            """
            INSERT INTO source_runs (
              id, run_id, source, status, event_time, started_at, finished_at,
              policy_version
            ) VALUES (%s, %s, %s, 'succeeded', %s, %s, %s, 'test')
            """,
            (
                f"source_run_{index}",
                f"run_{index}",
                source,
                as_of - timedelta(minutes=5),
                as_of - timedelta(minutes=6),
                as_of - timedelta(minutes=5),
            ),
        )
    conn.commit()


def test_health_alert_requires_two_matching_degraded_reports(conn):
    as_of = datetime(2026, 8, 13, 15, 0, tzinfo=UTC)
    _seed_successful_runs(conn, as_of)
    conn.execute(
        """
        INSERT INTO jobs (id, job_type, payload, state, run_after)
        VALUES ('dead_job', 'poll_edgar', '{}'::jsonb, 'dead', %s)
        """,
        (as_of - timedelta(hours=1),),
    )
    conn.commit()

    first = evaluate_health(as_of=as_of)
    assert first.status == "degraded"
    assert conn.execute("SELECT count(*) AS n FROM operational_alerts").fetchone()["n"] == 0

    second = evaluate_health(as_of=as_of + timedelta(minutes=5))
    assert second.fingerprint == first.fingerprint
    alert = conn.execute("SELECT * FROM operational_alerts").fetchone()
    assert alert["status"] == "open"
    assert alert["severity"] == "critical"


def test_health_recovery_is_append_only(conn):
    as_of = datetime(2026, 8, 13, 15, 0, tzinfo=UTC)
    _seed_successful_runs(conn, as_of)
    conn.execute(
        """
        INSERT INTO jobs (id, job_type, payload, state, run_after)
        VALUES ('old_job', 'poll_edgar', '{}'::jsonb, 'queued', %s)
        """,
        (as_of - timedelta(hours=1),),
    )
    conn.commit()
    evaluate_health(as_of=as_of)
    evaluate_health(as_of=as_of + timedelta(minutes=5))
    open_alert = conn.execute(
        "SELECT id FROM operational_alerts WHERE status = 'open'"
    ).fetchone()

    conn.execute("UPDATE jobs SET state = 'done' WHERE id = 'old_job'")
    conn.commit()
    report = evaluate_health(as_of=as_of + timedelta(minutes=10))

    assert report.status == "healthy"
    recovery = conn.execute(
        "SELECT * FROM operational_alerts WHERE status = 'recovered'"
    ).fetchone()
    assert recovery["supersedes_id"] == open_alert["id"]


def test_healthz_checks_database_and_migrations(conn):
    response = TestClient(app).get("/healthz")

    assert response.status_code == 200
    assert response.json()["status"] == "ready"
    assert response.json()["migration"]["expected_latest"] == "0012_operational_ledgers.sql"
    assert TestClient(app).get("/livez").status_code == 200

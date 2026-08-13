from datetime import UTC
from typing import Any

import psycopg
from fastapi import APIRouter
from fastapi.responses import JSONResponse

from desk.db.migrate import migration_files, sha256_hex
from desk.db.pool import connection

router = APIRouter()


@router.get("/livez")
def livez() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/healthz")
def healthz() -> JSONResponse:
    expected = migration_files()
    expected_latest = expected[-1].name if expected else None
    try:
        with connection() as conn:
            conn.execute("SELECT 1").fetchone()
            applied = conn.execute(
                "SELECT filename, sha256 FROM schema_migrations ORDER BY filename"
            ).fetchall()
            latest_report = conn.execute(
                """
                SELECT id, status, policy_version, event_time
                FROM health_reports
                ORDER BY knowledge_time DESC, id DESC
                LIMIT 1
                """
            ).fetchone()
    except (psycopg.Error, OSError) as exc:
        return JSONResponse(
            status_code=503,
            content={"status": "unavailable", "database": type(exc).__name__},
        )

    recorded = {row["filename"]: row["sha256"] for row in applied}
    mismatched = [
        path.name
        for path in expected
        if recorded.get(path.name) != sha256_hex(path.read_bytes())
    ]
    missing = [path.name for path in expected if path.name not in recorded]
    ready = not missing and not mismatched
    operational_health = None
    if latest_report is not None:
        operational_health = dict(latest_report)
        operational_health["event_time"] = latest_report["event_time"].astimezone(
            UTC
        ).isoformat()
    body: dict[str, Any] = {
        "status": "ready" if ready else "unavailable",
        "database": "ok",
        "migration": {
            "expected_latest": expected_latest,
            "applied_latest": applied[-1]["filename"] if applied else None,
            "missing": missing,
            "mismatched": mismatched,
        },
        "operational_health": operational_health,
    }
    return JSONResponse(status_code=200 if ready else 503, content=body)

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from desk.db.json import jsonb
from desk.db.pool import connection
from desk.ids import new_id

SOURCE_RUN_POLICY_VERSION = "source-runs-v1"


def utcnow() -> datetime:
    return datetime.now(UTC)


def run_source[T](source: str, operation: Callable[[], T]) -> T:
    """Execute one source job and append start plus terminal run facts."""
    run_id = new_id()
    started_at = utcnow()
    started_id = _append_run(
        run_id=run_id,
        source=source,
        status="started",
        event_time=started_at,
        started_at=started_at,
    )
    try:
        result = operation()
    except Exception as exc:
        finished_at = utcnow()
        _append_run(
            run_id=run_id,
            source=source,
            status="failed",
            event_time=finished_at,
            started_at=started_at,
            finished_at=finished_at,
            error=sanitize_error(exc),
            supersedes_id=started_id,
        )
        raise

    finished_at = utcnow()
    _append_run(
        run_id=run_id,
        source=source,
        status="succeeded",
        event_time=finished_at,
        started_at=started_at,
        finished_at=finished_at,
        metrics=result_metrics(result),
        supersedes_id=started_id,
    )
    return result


def _append_run(
    *,
    run_id: str,
    source: str,
    status: str,
    event_time: datetime,
    started_at: datetime,
    finished_at: datetime | None = None,
    metrics: dict[str, Any] | None = None,
    error: str | None = None,
    supersedes_id: str | None = None,
) -> str:
    row_id = new_id()
    with connection() as conn, conn.transaction():
        conn.execute(
            """
            INSERT INTO source_runs (
              id, run_id, source, status, event_time, started_at, finished_at,
              metrics, error, policy_version, supersedes_id
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                row_id,
                run_id,
                source,
                status,
                event_time,
                started_at,
                finished_at,
                jsonb(metrics or {}),
                error,
                SOURCE_RUN_POLICY_VERSION,
                supersedes_id,
            ),
        )
    return row_id


def sanitize_error(exc: Exception) -> str:
    value = f"{type(exc).__name__}: {exc}"
    value = re.sub(r"(?i)(apiKey|apikey|token)=([^&\s]+)", r"\1=[REDACTED]", value)
    value = re.sub(r"/bot[^/\s]+/", "/bot[REDACTED]/", value)
    return value[:2000]


def result_metrics(result: Any) -> dict[str, Any]:
    if result is None:
        return {}
    if hasattr(result, "__dataclass_fields__"):
        return {
            key: _json_value(getattr(result, key))
            for key in result.__dataclass_fields__
        }
    if isinstance(result, list):
        return {"result_count": len(result)}
    if isinstance(result, (str, int, float, bool)):
        return {"result": result}
    if hasattr(result, "isoformat"):
        return {"result": result.isoformat()}
    return {"result_type": type(result).__name__}


def _json_value(value: Any) -> Any:
    return value.isoformat() if hasattr(value, "isoformat") else value

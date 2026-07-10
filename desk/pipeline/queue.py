from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg import Connection

from desk.db.json import jsonb
from desk.db.pool import connection
from desk.ids import new_id


@dataclass(frozen=True)
class Job:
    id: str
    job_type: str
    payload: dict[str, Any]
    state: str
    attempts: int
    max_attempts: int
    run_after: datetime
    locked_by: str | None
    locked_at: datetime | None
    last_error: str | None
    created_at: datetime
    finished_at: datetime | None


def utcnow() -> datetime:
    return datetime.now(UTC)


def _job_from_row(row: dict[str, Any]) -> Job:
    return Job(**row)


def enqueue(
    job_type: str,
    payload: dict[str, Any],
    run_after: datetime | None = None,
    *,
    conn: Connection | None = None,
) -> str:
    job_id = new_id()
    run_after = run_after or utcnow()
    params = (job_id, job_type, jsonb(payload), run_after)
    sql = "INSERT INTO jobs (id, job_type, payload, run_after) VALUES (%s, %s, %s, %s)"

    if conn is not None:
        conn.execute(sql, params)
        return job_id

    with connection() as own_conn, own_conn.transaction():
        own_conn.execute(sql, params)
    return job_id


def claim(worker_id: str) -> Job | None:
    with connection() as conn, conn.transaction():
        row = conn.execute(
            """
                WITH next_job AS (
                  SELECT id
                  FROM jobs
                  WHERE state = 'queued'
                    AND run_after <= now()
                  ORDER BY run_after ASC, created_at ASC
                  FOR UPDATE SKIP LOCKED
                  LIMIT 1
                )
                UPDATE jobs
                SET state = 'running', locked_by = %s, locked_at = now()
                WHERE id IN (SELECT id FROM next_job)
                RETURNING id, job_type, payload, state, attempts, max_attempts,
                          run_after, locked_by, locked_at, last_error,
                          created_at, finished_at
                """,
            (worker_id,),
        ).fetchone()
        return None if row is None else _job_from_row(row)


def heartbeat(job_id: str) -> None:
    """Refresh a running job's lock so long handlers (e.g. batch-mode LLM
    calls) are not reaped as stale."""
    with connection() as conn, conn.transaction():
        conn.execute(
            "UPDATE jobs SET locked_at = now() WHERE id = %s AND state = 'running'",
            (job_id,),
        )


def complete(job_id: str) -> None:
    with connection() as conn, conn.transaction():
        conn.execute(
            """
                UPDATE jobs
                SET state = 'done', finished_at = now(), locked_by = NULL, locked_at = NULL
                WHERE id = %s
                """,
            (job_id,),
        )


def fail(job_id: str, error: str) -> None:
    with connection() as conn, conn.transaction():
        _fail_locked(conn, job_id, error)


def _fail_locked(conn: Connection, job_id: str, error: str) -> None:
    row = conn.execute(
        "SELECT attempts, max_attempts FROM jobs WHERE id = %s FOR UPDATE",
        (job_id,),
    ).fetchone()
    if row is None:
        raise ValueError(f"job not found: {job_id}")
    attempts = int(row["attempts"]) + 1
    max_attempts = int(row["max_attempts"])
    if attempts >= max_attempts:
        conn.execute(
            """
            UPDATE jobs
            SET attempts = %s, state = 'dead', last_error = %s,
                locked_by = NULL, locked_at = NULL, finished_at = now()
            WHERE id = %s
            """,
            (attempts, error, job_id),
        )
        return

    backoff = timedelta(seconds=60 * (2 ** (attempts - 1)))
    conn.execute(
        """
        UPDATE jobs
        SET attempts = %s, state = 'queued', run_after = %s, last_error = %s,
            locked_by = NULL, locked_at = NULL
        WHERE id = %s
        """,
        (attempts, utcnow() + backoff, error, job_id),
    )


def reap_stale_locks() -> int:
    with connection() as conn, conn.transaction():
        rows = conn.execute(
            """
                SELECT id
                FROM jobs
                WHERE state = 'running'
                  AND locked_at < now() - interval '15 minutes'
                FOR UPDATE SKIP LOCKED
                """
        ).fetchall()
        for row in rows:
            _fail_locked(conn, row["id"], "stale_lock")
        return len(rows)

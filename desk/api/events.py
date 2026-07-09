from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Query

from desk.db.pool import connection

router = APIRouter()


def parse_as_of(value: str | None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("as_of must include timezone")
    return parsed.astimezone(UTC)


@router.get("/events")
def events(
    as_of: str | None = None,
    limit: int = Query(default=200, ge=1, le=1000),
) -> list[dict]:
    timestamp = parse_as_of(as_of)
    with connection() as conn:
        rows = conn.execute(
            """
            SELECT *
            FROM case_events
            WHERE knowledge_time <= %s
            ORDER BY knowledge_time DESC, seq DESC
            LIMIT %s
            """,
            (timestamp, limit),
        ).fetchall()
    return [dict(row) for row in rows]

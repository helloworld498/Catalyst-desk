from __future__ import annotations

from datetime import datetime

from desk.db.pool import connection


def resolve(namespace: str, value: str, as_of: datetime) -> str | None:
    with connection() as conn:
        row = conn.execute(
            """
            SELECT entity_id
            FROM entity_aliases
            WHERE namespace = %s
              AND value = %s
              AND valid_from <= %s
              AND (valid_to IS NULL OR valid_to > %s)
              AND knowledge_time <= %s
            ORDER BY knowledge_time DESC, valid_from DESC
            LIMIT 1
            """,
            (namespace, value, as_of, as_of, as_of),
        ).fetchone()
    return None if row is None else row["entity_id"]


def aliases(entity_id: str, as_of: datetime) -> dict[str, str]:
    with connection() as conn:
        rows = conn.execute(
            """
            SELECT DISTINCT ON (namespace) namespace, value
            FROM entity_aliases
            WHERE entity_id = %s
              AND valid_from <= %s
              AND (valid_to IS NULL OR valid_to > %s)
              AND knowledge_time <= %s
            ORDER BY namespace, knowledge_time DESC, valid_from DESC
            """,
            (entity_id, as_of, as_of, as_of),
        ).fetchall()
    return {row["namespace"]: row["value"] for row in rows}

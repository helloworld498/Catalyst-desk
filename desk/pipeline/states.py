from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum

from psycopg import Connection

from desk.db.json import jsonb
from desk.db.pool import connection
from desk.ids import new_id


class State(StrEnum):
    TRIGGERED = "TRIGGERED"
    TRIAGED = "TRIAGED"
    RESEARCHING = "RESEARCHING"
    FORECASTED = "FORECASTED"
    CHALLENGED = "CHALLENGED"
    IN_REVIEW = "IN_REVIEW"
    ACTIVE = "ACTIVE"
    RESOLVING = "RESOLVING"
    RESOLVED = "RESOLVED"
    SCORED = "SCORED"
    CLOSED = "CLOSED"
    REJECTED = "REJECTED"


ALLOWED: dict[State, set[State]] = {
    State.TRIGGERED: {State.TRIAGED, State.REJECTED},
    State.TRIAGED: {State.RESEARCHING, State.REJECTED},
    State.RESEARCHING: {State.FORECASTED, State.REJECTED},
    State.FORECASTED: {State.CHALLENGED, State.IN_REVIEW, State.REJECTED},
    State.CHALLENGED: {State.IN_REVIEW, State.REJECTED},
    State.IN_REVIEW: {State.ACTIVE, State.REJECTED},
    State.ACTIVE: {State.RESOLVING},
    State.RESOLVING: {State.RESOLVED},
    # RESOLVED -> CLOSED covers voided contracts and abstained-only cases,
    # which never produce a score.
    State.RESOLVED: {State.SCORED, State.CLOSED},
    State.SCORED: {State.CLOSED},
    State.CLOSED: set(),
    State.REJECTED: set(),
}

CATEGORY_IDS = {
    "earnings": "EARNINGS",
    "guidance": "GUIDANCE",
    "regulatory": "REGULATORY",
    "product": "PRODUCT",
    "supply_chain": "SUPPLY_CHAIN",
    "dislocation": "DISLOCATION",
}


def utcnow() -> datetime:
    return datetime.now(UTC)


def transition(
    case_id: str,
    to_state: State | str,
    actor: str,
    *,
    conn: Connection | None = None,
) -> None:
    to_state = State(to_state)
    if conn is not None:
        _transition_locked(conn, case_id, to_state, actor)
        return

    with connection() as own_conn, own_conn.transaction():
        _transition_locked(own_conn, case_id, to_state, actor)


def _transition_locked(conn: Connection, case_id: str, to_state: State, actor: str) -> None:
    row = conn.execute("SELECT state FROM cases WHERE id = %s FOR UPDATE", (case_id,)).fetchone()
    if row is None:
        raise ValueError(f"case not found: {case_id}")
    from_state = State(row["state"])
    if to_state not in ALLOWED[from_state]:
        raise ValueError(f"invalid case transition: {from_state} -> {to_state}")

    event_time = conn.execute("SELECT now() AS now").fetchone()["now"]
    conn.execute(
        "UPDATE cases SET state = %s, knowledge_time = %s WHERE id = %s",
        (to_state.value, event_time, case_id),
    )
    conn.execute(
        """
        INSERT INTO case_events (id, case_id, event_type, actor, payload, event_time)
        VALUES (%s, %s, 'state_change', %s, %s, %s)
        """,
        (
            new_id(),
            case_id,
            actor,
            jsonb({"from": from_state.value, "to": to_state.value}),
            event_time,
        ),
    )


def create_case(
    *,
    entity_id: str | None,
    category: str,
    trigger_document_id: str | None,
    conn: Connection | None = None,
) -> str:
    if conn is not None:
        return _create_case_locked(conn, entity_id, category, trigger_document_id)
    with connection() as own_conn, own_conn.transaction():
        return _create_case_locked(own_conn, entity_id, category, trigger_document_id)


def _create_case_locked(
    conn: Connection,
    entity_id: str | None,
    category: str,
    trigger_document_id: str | None,
) -> str:
    category_key = CATEGORY_IDS[category]
    today = utcnow().strftime("%Y%m%d")
    prefix = f"TMT-{today}-{category_key}-"
    # Serialize concurrent creates for the same day/category so the
    # count-based sequence number cannot collide (lock releases at commit).
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (prefix,))
    row = conn.execute(
        "SELECT count(*) AS n FROM cases WHERE id LIKE %s",
        (prefix + "%",),
    ).fetchone()
    nn = int(row["n"]) + 1
    case_id = f"{prefix}{nn:02d}"
    event_time = conn.execute("SELECT now() AS now").fetchone()["now"]
    conn.execute(
        """
        INSERT INTO cases (
          id, entity_id, category, state, trigger_document_id,
          event_time, knowledge_time
        ) VALUES (%s, %s, %s, %s, %s, %s, %s)
        """,
        (
            case_id,
            entity_id,
            category,
            State.TRIGGERED.value,
            trigger_document_id,
            event_time,
            event_time,
        ),
    )
    conn.execute(
        """
        INSERT INTO case_events (id, case_id, event_type, actor, payload, event_time)
        VALUES (%s, %s, 'state_change', 'system', %s, %s)
        """,
        (
            new_id(),
            case_id,
            jsonb({"from": None, "to": State.TRIGGERED.value}),
            event_time,
        ),
    )
    return case_id

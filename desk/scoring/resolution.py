from __future__ import annotations

from datetime import UTC, datetime

from desk.db.json import jsonb
from desk.db.pool import connection
from desk.ids import new_id
from desk.pipeline.states import State, transition
from desk.scoring.calibration import brier, log_score


def utcnow() -> datetime:
    return datetime.now(UTC)


def mark_resolution_due() -> int:
    count = 0
    with connection() as conn, conn.transaction():
        rows = conn.execute(
            """
                SELECT fc.id AS contract_id, fc.case_id, c.state
                FROM forecast_contracts fc
                JOIN cases c ON c.id = fc.case_id
                WHERE fc.status = 'open'
                  AND fc.deadline < now()
                  AND NOT EXISTS (
                    SELECT 1
                    FROM case_events ce
                    WHERE ce.case_id = fc.case_id
                      AND ce.event_type = 'resolution_due'
                      AND ce.payload->>'contract_id' = fc.id
                  )
                FOR UPDATE OF fc, c SKIP LOCKED
                """
        ).fetchall()
        for row in rows:
            conn.execute(
                """
                    INSERT INTO case_events (id, case_id, event_type, actor, payload)
                    VALUES (%s, %s, 'resolution_due', 'system', %s)
                    """,
                (new_id(), row["case_id"], jsonb({"contract_id": row["contract_id"]})),
            )
            if row["state"] == State.ACTIVE.value:
                transition(row["case_id"], State.RESOLVING, "system", conn=conn)
            count += 1
    return count


def record_resolution(
    contract_id: str,
    *,
    outcome: bool | None = None,
    voided: bool = False,
    void_reason: str | None = None,
    resolution_document_id: str | None,
    resolved_by: str,
) -> str:
    if not resolved_by.startswith("human:"):
        raise ValueError("resolved_by must be human:<name> in v0")
    if voided and outcome is not None:
        raise ValueError("voided resolutions must not have an outcome")
    if not voided and outcome is None:
        raise ValueError("non-voided resolutions require an outcome")

    with connection() as conn, conn.transaction():
        contract = conn.execute(
            """
                SELECT fc.*, c.state
                FROM forecast_contracts fc
                JOIN cases c ON c.id = fc.case_id
                WHERE fc.id = %s
                FOR UPDATE OF fc, c
                """,
            (contract_id,),
        ).fetchone()
        if contract is None:
            raise ValueError(f"contract not found: {contract_id}")

        resolution_id = new_id()
        conn.execute(
            """
                INSERT INTO resolutions (
                  id, contract_id, outcome, voided, void_reason,
                  resolution_document_id, resolved_by
                ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
            (
                resolution_id,
                contract_id,
                outcome,
                voided,
                void_reason,
                resolution_document_id,
                resolved_by,
            ),
        )
        conn.execute(
            "UPDATE forecast_contracts SET status = %s WHERE id = %s",
            ("voided" if voided else "resolved", contract_id),
        )
        conn.execute(
            """
                INSERT INTO case_events (id, case_id, event_type, actor, payload)
                VALUES (%s, %s, 'resolution', %s, %s)
                """,
            (
                new_id(),
                contract["case_id"],
                resolved_by,
                jsonb(
                    {
                        "contract_id": contract_id,
                        "resolution_id": resolution_id,
                        "outcome": outcome,
                        "voided": voided,
                    }
                ),
            ),
        )

        state = State(contract["state"])
        if state == State.ACTIVE:
            transition(contract["case_id"], State.RESOLVING, "system", conn=conn)
            state = State.RESOLVING
        if state == State.RESOLVING:
            transition(contract["case_id"], State.RESOLVED, resolved_by, conn=conn)
            state = State.RESOLVED

        scored = False
        if not voided:
            forecast = conn.execute(
                """
                    SELECT id, probability
                    FROM forecasts
                    WHERE contract_id = %s
                      AND abstained = false
                      AND probability IS NOT NULL
                      AND knowledge_time <= %s
                    ORDER BY knowledge_time DESC
                    LIMIT 1
                    """,
                (contract_id, contract["deadline"]),
            ).fetchone()
            if forecast is not None:
                score_id = new_id()
                p = float(forecast["probability"])
                conn.execute(
                    """
                        INSERT INTO scores (id, contract_id, forecast_id, brier, log_score)
                        VALUES (%s, %s, %s, %s, %s)
                        """,
                    (
                        score_id,
                        contract_id,
                        forecast["id"],
                        brier(p, bool(outcome)),
                        log_score(p, bool(outcome)),
                    ),
                )
                conn.execute(
                    """
                        INSERT INTO case_events (id, case_id, event_type, actor, payload)
                        VALUES (%s, %s, 'score', 'system', %s)
                        """,
                    (
                        new_id(),
                        contract["case_id"],
                        jsonb(
                            {
                                "contract_id": contract_id,
                                "forecast_id": forecast["id"],
                                "score_id": score_id,
                            }
                        ),
                    ),
                )
                if state == State.RESOLVED:
                    transition(contract["case_id"], State.SCORED, "system", conn=conn)
                    state = State.SCORED
                    scored = True

        # Close the case: SCORED -> CLOSED after scoring, RESOLVED -> CLOSED
        # for voided contracts or abstained-only cases (nothing to score).
        if (scored and state == State.SCORED) or (not scored and state == State.RESOLVED):
            transition(contract["case_id"], State.CLOSED, "system", conn=conn)
        return resolution_id


def main() -> None:
    print(mark_resolution_due())


if __name__ == "__main__":
    main()

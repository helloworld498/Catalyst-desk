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
    """Sweep open contracts whose deadline has passed.

    ACTIVE cases transition to RESOLVING (with a resolution_due marker,
    emitted once). Cases still awaiting review get a one-time warning
    marker but are NOT consumed — the next sweep after human approval
    still picks them up. Fixes the stranding bug where a deadline passing
    during IN_REVIEW permanently suppressed resolution.
    """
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
                    SELECT 1 FROM resolutions r WHERE r.contract_id = fc.id
                  )
                FOR UPDATE OF fc, c SKIP LOCKED
                """
        ).fetchall()
        for row in rows:
            state = State(row["state"])
            if state == State.ACTIVE:
                if _marker_absent(conn, row["case_id"], "resolution_due", row["contract_id"]):
                    conn.execute(
                        """
                        INSERT INTO case_events (id, case_id, event_type, actor, payload)
                        VALUES (%s, %s, 'resolution_due', 'system', %s)
                        """,
                        (new_id(), row["case_id"], jsonb({"contract_id": row["contract_id"]})),
                    )
                transition(row["case_id"], State.RESOLVING, "system", conn=conn)
                count += 1
            elif state in {State.RESOLVING, State.RESOLVED, State.SCORED, State.CLOSED}:
                continue  # already in the resolution path
            else:
                # Deadline passed before approval — warn once, leave the
                # contract eligible for future sweeps.
                if _marker_absent(
                    conn, row["case_id"], "deadline_passed_pre_approval", row["contract_id"]
                ):
                    conn.execute(
                        """
                        INSERT INTO case_events (id, case_id, event_type, actor, payload)
                        VALUES (%s, %s, 'deadline_passed_pre_approval', 'system', %s)
                        """,
                        (new_id(), row["case_id"], jsonb({"contract_id": row["contract_id"]})),
                    )
    return count


def _marker_absent(conn, case_id: str, event_type: str, contract_id: str) -> bool:
    row = conn.execute(
        """
        SELECT 1 FROM case_events
        WHERE case_id = %s AND event_type = %s AND payload->>'contract_id' = %s
        LIMIT 1
        """,
        (case_id, event_type, contract_id),
    ).fetchone()
    return row is None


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

        # Idempotent: a contract resolves exactly once. Re-recording the
        # same outcome returns the existing resolution; a conflicting
        # outcome is an error (corrections are voids + new contracts).
        existing = conn.execute(
            "SELECT id, outcome, voided FROM resolutions WHERE contract_id = %s",
            (contract_id,),
        ).fetchone()
        if existing is not None:
            if bool(existing["voided"]) == voided and existing["outcome"] == outcome:
                return existing["id"]
            raise ValueError(
                f"contract already resolved differently: {contract_id} "
                f"(existing outcome={existing['outcome']} voided={existing['voided']})"
            )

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

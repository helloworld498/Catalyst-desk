from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from desk.db.json import jsonb
from desk.db.pool import connection
from desk.ids import new_id
from desk.pipeline.states import State, transition

router = APIRouter()


class ReviewRequest(BaseModel):
    approved: bool
    actor: str = Field(pattern=r"^human:.+")
    note: str | None = None


@router.get("/cases/{case_id}")
def get_case(case_id: str) -> dict:
    with connection() as conn:
        case = conn.execute("SELECT * FROM cases WHERE id = %s", (case_id,)).fetchone()
        if case is None:
            raise HTTPException(status_code=404, detail="case not found")
        events = conn.execute(
            "SELECT * FROM case_events WHERE case_id = %s ORDER BY seq",
            (case_id,),
        ).fetchall()
        contracts = conn.execute(
            "SELECT * FROM forecast_contracts WHERE case_id = %s ORDER BY knowledge_time",
            (case_id,),
        ).fetchall()
        forecasts = conn.execute(
            """
            SELECT f.*
            FROM forecasts f
            JOIN forecast_contracts fc ON fc.id = f.contract_id
            WHERE fc.case_id = %s
            ORDER BY f.knowledge_time
            """,
            (case_id,),
        ).fetchall()
    return {
        "case": dict(case),
        "events": [dict(row) for row in events],
        "contracts": [dict(row) for row in contracts],
        "forecasts": [dict(row) for row in forecasts],
    }


@router.post("/cases/{case_id}/review")
def review_case(case_id: str, request: ReviewRequest) -> dict[str, str]:
    with connection() as conn, conn.transaction():
        case = conn.execute(
            "SELECT state FROM cases WHERE id = %s FOR UPDATE",
            (case_id,),
        ).fetchone()
        if case is None:
            raise HTTPException(status_code=404, detail="case not found")
        if State(case["state"]) != State.IN_REVIEW:
            raise HTTPException(status_code=409, detail="case is not IN_REVIEW")
        conn.execute(
            """
            INSERT INTO case_events (id, case_id, event_type, actor, payload)
            VALUES (%s, %s, 'human_review', %s, %s)
            """,
            (
                new_id(),
                case_id,
                request.actor,
                jsonb({"approved": request.approved, "note": request.note}),
            ),
        )
        transition(
            case_id,
            State.ACTIVE if request.approved else State.REJECTED,
            request.actor,
            conn=conn,
        )
    return {"case_id": case_id, "state": "ACTIVE" if request.approved else "REJECTED"}

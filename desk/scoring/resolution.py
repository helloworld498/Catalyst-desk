from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from desk.db.json import jsonb
from desk.db.pool import connection
from desk.ids import new_id
from desk.operations.runs import run_source
from desk.pipeline.states import State, transition
from desk.scoring.calibration import brier, log_score

AUTO_RESOLVER_VERSION = "auto-resolution-v1"
SCORING_VERSION = "binary-scoring-v1"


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
    evidence_json: dict[str, Any] | None = None,
    event_time: datetime | None = None,
    resolver_version: str | None = None,
) -> str:
    if not (
        resolved_by.startswith("human:")
        or resolved_by == "system:auto-resolution-v1"
    ):
        raise ValueError("resolved_by must be human:<name> or system:auto-resolution-v1")
    if voided and outcome is not None:
        raise ValueError("voided resolutions must not have an outcome")
    if not voided and outcome is None:
        raise ValueError("non-voided resolutions require an outcome")

    with connection() as conn, conn.transaction():
        event_time = event_time or conn.execute("SELECT now() AS now").fetchone()["now"]
        resolver_version = resolver_version or (
            AUTO_RESOLVER_VERSION
            if resolved_by == "system:auto-resolution-v1"
            else "human-resolution-v1"
        )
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
                  resolution_document_id, resolved_by, evidence_json,
                  event_time, resolver_version
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
            (
                resolution_id,
                contract_id,
                outcome,
                voided,
                void_reason,
                resolution_document_id,
                resolved_by,
                jsonb(evidence_json) if evidence_json is not None else None,
                event_time,
                resolver_version,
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
                        INSERT INTO scores (
                          id, contract_id, forecast_id, brier, log_score,
                          event_time, scoring_version
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                        """,
                    (
                        score_id,
                        contract_id,
                        forecast["id"],
                        brier(p, bool(outcome)),
                        log_score(p, bool(outcome)),
                        event_time,
                        SCORING_VERSION,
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


@dataclass(frozen=True)
class AutoResolutionResult:
    checked: int
    resolved: int
    unresolved: int


def auto_resolve_contracts(*, as_of: datetime | None = None) -> AutoResolutionResult:
    """Resolve only contracts backed by an exact structured observation.

    The forecast agent may propose the specification, but this function
    validates its shape, retrieves point-in-time evidence, compares numbers,
    and scores the forecast without an LLM.
    """
    with connection() as conn:
        as_of = as_of or conn.execute("SELECT now() AS now").fetchone()["now"]
        rows = conn.execute(
            """
            SELECT fc.id, fc.auto_resolution_spec, c.entity_id, e.primary_ticker
            FROM forecast_contracts fc
            JOIN cases c ON c.id = fc.case_id
            JOIN entities e ON e.id = c.entity_id
            WHERE fc.status = 'open'
              AND fc.auto_resolution_spec IS NOT NULL
              AND fc.knowledge_time <= %s
              AND c.opened_at <= %s
              AND e.knowledge_time <= %s
            ORDER BY fc.knowledge_time, fc.id
            """,
            (as_of, as_of, as_of),
        ).fetchall()

    resolved = 0
    for row in rows:
        spec = _validate_auto_spec(row["auto_resolution_spec"])
        if spec is None or spec["observation_date"] > as_of.date():
            continue
        evidence = _find_auto_evidence(
            entity_id=row["entity_id"],
            ticker=row["primary_ticker"],
            spec=spec,
            as_of=as_of,
        )
        if evidence is None:
            continue
        outcome = _compare(
            Decimal(str(evidence["observed_value"])),
            Decimal(str(spec["threshold"])),
            spec["operator"],
        )
        record_resolution(
            row["id"],
            outcome=outcome,
            resolution_document_id=evidence.get("document_id"),
            resolved_by="system:auto-resolution-v1",
            evidence_json={
                **evidence,
                "event_time": evidence["event_time"].isoformat(),
                "source": spec["source"],
                "metric": spec["metric"],
                "operator": spec["operator"],
                "threshold": spec["threshold"],
                "observation_date": spec["observation_date"].isoformat(),
                "as_of": as_of.isoformat(),
            },
            event_time=evidence["event_time"],
            resolver_version=AUTO_RESOLVER_VERSION,
        )
        resolved += 1
    return AutoResolutionResult(
        checked=len(rows), resolved=resolved, unresolved=len(rows) - resolved
    )


def _validate_auto_spec(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    required = {"source", "metric", "operator", "threshold", "observation_date"}
    if set(value) != required:
        return None
    source = value.get("source")
    metric = value.get("metric")
    if source == "polygon_eod" and metric != "close":
        return None
    if source == "fmp_earnings" and metric not in {"eps_actual", "revenue_actual"}:
        return None
    if source not in {"polygon_eod", "fmp_earnings"}:
        return None
    if value.get("operator") not in {"gt", "gte", "lt", "lte"}:
        return None
    try:
        threshold = Decimal(str(value["threshold"]))
        observation_date = date.fromisoformat(str(value["observation_date"]))
    except (ValueError, TypeError):
        return None
    if not threshold.is_finite():
        return None
    return {
        **value,
        "threshold": str(threshold),
        "observation_date": observation_date,
    }


def _find_auto_evidence(
    *, entity_id: str, ticker: str, spec: dict[str, Any], as_of: datetime
) -> dict[str, Any] | None:
    if spec["source"] == "polygon_eod":
        with connection() as conn:
            row = conn.execute(
                """
                SELECT id, close, event_time, knowledge_time
                FROM price_snapshots
                WHERE entity_id = %s
                  AND trading_date = %s
                  AND knowledge_time <= %s
                  AND close IS NOT NULL
                ORDER BY knowledge_time DESC
                LIMIT 1
                """,
                (entity_id, spec["observation_date"], as_of),
            ).fetchone()
        if row is None:
            return None
        return {
            "snapshot_id": row["id"],
            "document_id": None,
            "observed_value": str(row["close"]),
            "evidence_knowledge_time": row["knowledge_time"].isoformat(),
            "event_time": row["event_time"],
        }

    source_key = {
        "eps_actual": "epsActual",
        "revenue_actual": "revenueActual",
    }[spec["metric"]]
    with connection() as conn:
        documents = conn.execute(
            """
            SELECT id, parsed_text, event_time, knowledge_time
            FROM documents
            WHERE entity_id = %s
              AND source_type = 'vendor_note'
              AND source_url = %s
              AND knowledge_time <= %s
              AND parsed_text IS NOT NULL
            ORDER BY knowledge_time DESC
            """,
            (entity_id, f"fmp://earning_calendar/{ticker}", as_of),
        ).fetchall()
    for document in documents:
        try:
            payload = json.loads(document["parsed_text"])
        except (TypeError, json.JSONDecodeError):
            continue
        for item in payload.get("calendar", []):
            if (
                str(item.get("date")) == spec["observation_date"].isoformat()
                and item.get(source_key) is not None
            ):
                return {
                    "document_id": document["id"],
                    "observed_value": str(item[source_key]),
                    "evidence_knowledge_time": document["knowledge_time"].isoformat(),
                    "event_time": document["event_time"],
                }
    return None


def _compare(observed: Decimal, threshold: Decimal, operator: str) -> bool:
    return {
        "gt": observed > threshold,
        "gte": observed >= threshold,
        "lt": observed < threshold,
        "lte": observed <= threshold,
    }[operator]


def main() -> None:
    def resolve() -> dict[str, int]:
        due = mark_resolution_due()
        auto = auto_resolve_contracts()
        return {
            "marked_due": due,
            "auto_checked": auto.checked,
            "auto_resolved": auto.resolved,
            "auto_unresolved": auto.unresolved,
        }

    result = run_source("resolution", resolve)
    print(
        result
    )


if __name__ == "__main__":
    main()

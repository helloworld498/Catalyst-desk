from __future__ import annotations

from datetime import UTC
from typing import Any

from fastapi import APIRouter, HTTPException

from desk.api.events import parse_as_of
from desk.db.pool import connection

router = APIRouter()


@router.get("/dislocations/{signal_id}")
def opportunity_packet(signal_id: str, as_of: str | None = None) -> dict[str, Any]:
    try:
        timestamp = parse_as_of(as_of)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    with connection() as conn:
        if timestamp is None:
            timestamp = conn.execute("SELECT now() AS now").fetchone()["now"]
        signal = conn.execute(
            """
            SELECT s.*, e.name AS entity_name, e.primary_ticker
            FROM dislocation_signals s
            JOIN LATERAL (
              SELECT name, primary_ticker
              FROM entities
              WHERE id = s.entity_id
                AND knowledge_time <= %s
                AND valid_from <= s.event_time
                AND (valid_to IS NULL OR valid_to > s.event_time)
              ORDER BY knowledge_time DESC, id DESC
              LIMIT 1
            ) e ON true
            WHERE s.id = %s AND s.knowledge_time <= %s
              AND NOT EXISTS (
                SELECT 1 FROM dislocation_signals correction
                WHERE correction.supersedes_id = s.id
                  AND correction.knowledge_time <= %s
              )
            """,
            (timestamp, signal_id, timestamp, timestamp),
        ).fetchone()
        if signal is None:
            raise HTTPException(status_code=404, detail="dislocation signal not found")

        case_id = signal["case_id"]
        if case_id is None:
            linked = conn.execute(
                """
                SELECT c.id
                FROM cases c
                LEFT JOIN case_events ce
                  ON ce.case_id = c.id
                 AND ce.event_type = 'dislocation_detected'
                 AND ce.payload->>'document_id' = %s
                 AND ce.knowledge_time <= %s
                WHERE (c.trigger_document_id = %s OR ce.id IS NOT NULL)
                  AND c.opened_at <= %s
                ORDER BY c.opened_at DESC, c.id DESC
                LIMIT 1
                """,
                (signal["document_id"], timestamp, signal["document_id"], timestamp),
            ).fetchone()
            case_id = linked["id"] if linked is not None else None

        case = None
        assessment = None
        forecast = None
        if case_id is not None:
            case = conn.execute(
                "SELECT * FROM cases WHERE id = %s AND opened_at <= %s",
                (case_id, timestamp),
            ).fetchone()
            assessment = conn.execute(
                """
                SELECT id, model_id, output_json, knowledge_time
                FROM agent_calls
                WHERE case_id = %s AND agent = 'dislocation' AND valid
                  AND input_json->>'new_document_id' = %s
                  AND knowledge_time <= %s
                ORDER BY knowledge_time DESC, id DESC
                LIMIT 1
                """,
                (case_id, signal["document_id"], timestamp),
            ).fetchone()
            forecast = conn.execute(
                """
                SELECT fc.id AS contract_id, fc.question, fc.deadline,
                       f.id AS forecast_id, f.probability, f.abstained,
                       f.knowledge_time
                FROM forecast_contracts fc
                JOIN LATERAL (
                  SELECT id, probability, abstained, knowledge_time
                  FROM forecasts
                  WHERE contract_id = fc.id AND knowledge_time <= %s
                  ORDER BY knowledge_time DESC, id DESC
                  LIMIT 1
                ) f ON true
                WHERE fc.case_id = %s AND fc.knowledge_time <= %s
                ORDER BY fc.knowledge_time DESC, fc.id DESC
                LIMIT 1
                """,
                (timestamp, case_id, timestamp),
            ).fetchone()

        consensus = conn.execute(
            """
            SELECT DISTINCT ON (metric, fiscal_period)
              metric, fiscal_period, mean, median, high, low, n_analysts,
              as_of_date, knowledge_time
            FROM consensus_snapshots
            WHERE entity_id = %s AND knowledge_time <= %s
            ORDER BY metric, fiscal_period, knowledge_time DESC, id DESC
            """,
            (signal["entity_id"], timestamp),
        ).fetchall()
        options = conn.execute(
            """
            SELECT trading_date, atm_iv_30d, implied_move_next_earnings,
                   put_call_oi_ratio, knowledge_time
            FROM option_surface_snapshots
            WHERE entity_id = %s AND knowledge_time <= %s
            ORDER BY trading_date DESC, knowledge_time DESC, id DESC
            LIMIT 1
            """,
            (signal["entity_id"], timestamp),
        ).fetchone()

    warnings: list[str] = []
    if signal["benchmark_return"] is None:
        warnings.append("benchmark_return_unavailable")
    if signal["volume_ratio_20d"] is None:
        warnings.append("volume_history_unavailable")
    if not consensus:
        warnings.append("consensus_unavailable")
    if options is None:
        warnings.append("options_unavailable")
    if assessment is None:
        warnings.append("assessment_pending")

    return {
        "as_of": timestamp.astimezone(UTC),
        "signal": dict(signal),
        "case": dict(case) if case is not None else None,
        "assessment": dict(assessment) if assessment is not None else None,
        "latest_forecast": dict(forecast) if forecast is not None else None,
        "market_context": {
            "consensus": [dict(row) for row in consensus],
            "options": dict(options) if options is not None else None,
        },
        "data_warnings": warnings,
    }

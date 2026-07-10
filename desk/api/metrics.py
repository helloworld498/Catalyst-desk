"""Measurement rollups for the dashboard: calibration, scores, costs, ledger age.

Read-only aggregates over the ledger — the "diligence view".
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from desk.db.pool import connection
from desk.scoring.calibration import reliability_bins

router = APIRouter()


@router.get("/metrics")
def metrics() -> dict[str, Any]:
    with connection() as conn:
        pairs = conn.execute(
            """
            SELECT f.probability::float AS p, r.outcome AS y
            FROM scores s
            JOIN forecasts f ON f.id = s.forecast_id
            JOIN resolutions r ON r.contract_id = s.contract_id
            WHERE r.outcome IS NOT NULL
            """
        ).fetchall()
        score_agg = conn.execute(
            """
            SELECT count(*) AS graded,
                   avg(brier)::float AS mean_brier,
                   avg(log_score)::float AS mean_log_score
            FROM scores
            """
        ).fetchone()
        forecast_agg = conn.execute(
            """
            SELECT count(*) AS total,
                   count(*) FILTER (WHERE abstained) AS abstained
            FROM forecasts
            """
        ).fetchone()
        by_category = conn.execute(
            """
            SELECT c.category, count(*) AS contracts,
                   count(s.id) AS graded,
                   avg(s.brier)::float AS mean_brier
            FROM forecast_contracts fc
            JOIN cases c ON c.id = fc.case_id
            LEFT JOIN scores s ON s.contract_id = fc.id
            GROUP BY c.category
            ORDER BY contracts DESC
            """
        ).fetchall()
        agent_rows = conn.execute(
            """
            SELECT agent, model_id,
                   count(*) AS calls,
                   count(*) FILTER (WHERE valid) AS valid_calls,
                   avg(latency_ms)::float AS avg_latency_ms,
                   coalesce(sum(input_tokens), 0) AS input_tokens,
                   coalesce(sum(output_tokens), 0) AS output_tokens
            FROM agent_calls
            GROUP BY agent, model_id
            ORDER BY agent
            """
        ).fetchall()
        ledger = conn.execute(
            """
            SELECT
              (SELECT count(*) FROM documents) AS documents,
              (SELECT min(retrieved_time) FROM documents) AS first_document,
              (SELECT count(*) FROM cases) AS cases,
              (SELECT count(*) FROM forecast_contracts) AS contracts,
              (SELECT count(*) FROM forecast_contracts WHERE status = 'open')
                AS open_contracts,
              (SELECT count(*) FROM resolutions) AS resolutions,
              (SELECT count(*) FROM agent_calls) AS agent_calls,
              (SELECT extract(epoch FROM now() - min(retrieved_time)) / 86400.0
                 FROM documents)::float AS ledger_days
            """
        ).fetchone()

    total_forecasts = int(forecast_agg["total"]) if forecast_agg else 0
    abstained = int(forecast_agg["abstained"]) if forecast_agg else 0

    return {
        "calibration": {
            "bins": reliability_bins([(row["p"], row["y"]) for row in pairs]),
            "pairs": len(pairs),
        },
        "scores": dict(score_agg) if score_agg else {},
        "forecasts": {
            "total": total_forecasts,
            "abstained": abstained,
            "abstention_rate": (abstained / total_forecasts) if total_forecasts else None,
        },
        "by_category": [dict(row) for row in by_category],
        "agents": [dict(row) for row in agent_rows],
        "ledger": dict(ledger) if ledger else {},
    }

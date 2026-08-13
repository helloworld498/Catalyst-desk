"""Operational status for the dashboard: what every desk is doing right now.

Read-only. The dash renders this; it never mutates pipeline state.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from desk.db.pool import connection

router = APIRouter()

AGENTS = ("triage", "research", "forecast", "challenge", "dislocation")


@router.get("/status")
def status() -> dict[str, Any]:
    with connection() as conn:
        job_rows = conn.execute(
            """
            SELECT job_type, state,
                   count(*) AS n,
                   count(*) FILTER (WHERE attempts > 0) AS retrying
            FROM jobs
            WHERE state IN ('queued', 'running', 'dead')
            GROUP BY job_type, state
            """
        ).fetchall()
        running_rows = conn.execute(
            """
            SELECT job_type, payload, locked_at
            FROM jobs
            WHERE state = 'running'
            """
        ).fetchall()
        last_calls = conn.execute(
            """
            SELECT DISTINCT ON (agent)
              agent, case_id, model_id, valid, error, latency_ms,
              input_tokens, output_tokens, knowledge_time
            FROM agent_calls
            ORDER BY agent, knowledge_time DESC
            """
        ).fetchall()
        open_cases = conn.execute(
            """
            SELECT c.id, c.entity_id, e.primary_ticker, c.category, c.state,
                   c.opened_at, c.trigger_document_id
            FROM cases c
            LEFT JOIN entities e ON e.id = c.entity_id
            WHERE c.state NOT IN ('CLOSED', 'REJECTED')
            ORDER BY c.opened_at DESC
            LIMIT 100
            """
        ).fetchall()
        closed_cases = conn.execute(
            """
            SELECT DISTINCT ON (c.id)
              c.id, c.state, e.primary_ticker, c.category, c.opened_at,
              s.brier::float AS brier,
              f.probability::float AS probability,
              r.outcome
            FROM cases c
            LEFT JOIN entities e ON e.id = c.entity_id
            LEFT JOIN forecast_contracts fc ON fc.case_id = c.id
            LEFT JOIN scores s ON s.contract_id = fc.id
            LEFT JOIN forecasts f ON f.id = s.forecast_id
            LEFT JOIN resolutions r ON r.contract_id = fc.id
            WHERE c.state IN ('CLOSED', 'REJECTED')
            ORDER BY c.id, s.knowledge_time DESC NULLS LAST
            """
        ).fetchall()
        doc_row = conn.execute(
            """
            SELECT count(*) AS total,
                   count(*) FILTER (WHERE retrieved_time > now() - interval '24 hours')
                     AS last_24h
            FROM documents
            """
        ).fetchone()

    jobs: dict[str, dict[str, int]] = {}
    for row in job_rows:
        entry = jobs.setdefault(
            row["job_type"], {"queued": 0, "running": 0, "dead": 0, "retrying": 0}
        )
        entry[row["state"]] = int(row["n"])
        if row["state"] == "queued":
            entry["retrying"] = int(row["retrying"])

    running_by_type: dict[str, dict[str, Any]] = {}
    for row in running_rows:
        running_by_type[row["job_type"]] = {
            "payload": row["payload"],
            "locked_at": row["locked_at"],
        }

    calls_by_agent = {row["agent"]: dict(row) for row in last_calls}

    stages = {}
    for agent in AGENTS:
        job_type = f"run_agent:{agent}"
        counts = jobs.get(job_type, {"queued": 0, "running": 0, "dead": 0, "retrying": 0})
        stages[agent] = {
            "queued": counts["queued"],
            "running": counts["running"],
            "dead": counts["dead"],
            "retrying": counts["retrying"],
            "current": running_by_type.get(job_type),
            "last_call": calls_by_agent.get(agent),
        }

    parse_counts = jobs.get(
        "parse_document", {"queued": 0, "running": 0, "dead": 0, "retrying": 0}
    )
    closed_sorted = sorted(closed_cases, key=lambda row: row["opened_at"], reverse=True)

    return {
        "stages": stages,
        "parse_queue": parse_counts,
        "open_cases": [dict(row) for row in open_cases],
        "closed_cases": [dict(row) for row in closed_sorted[:40]],
        "documents": dict(doc_row) if doc_row else {"total": 0, "last_24h": 0},
    }

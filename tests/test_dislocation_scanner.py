from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

import pytest

from desk.agents.schemas import CaseTrigger
from desk.ingest.dislocation_scanner import (
    LOOKBACK_RETURNS,
    calculate_signal,
    scan_dislocations,
)
from desk.ledger.documents import parse_document
from desk.pipeline.orchestrator import handle_research_update, handle_triage


def _history(*, final_return: float) -> list[dict]:
    closes = [100.0]
    for index in range(LOOKBACK_RETURNS):
        daily_return = 0.01 if index % 2 == 0 else -0.01
        closes.append(closes[-1] * (1.0 + daily_return))
    closes.append(closes[-1] * (1.0 + final_return))
    start = date(2026, 1, 1)
    return [
        {
            "id": f"price_{index}",
            "trading_date": start + timedelta(days=index),
            "close": close,
            "volume": 3_000_000 if index == len(closes) - 1 else 1_000_000,
        }
        for index, close in enumerate(closes)
    ]


def _seed_entity_and_prices(conn, entity_id: str, final_return: float) -> date:
    conn.execute(
        """
        INSERT INTO entities (id, name, primary_ticker, valid_from, knowledge_time)
        VALUES (%s, 'Scanner Co', 'SCAN', %s, %s)
        """,
        (entity_id, datetime(2025, 1, 1, tzinfo=UTC), datetime(2025, 1, 1, tzinfo=UTC)),
    )
    rows = _history(final_return=final_return)
    for row in rows:
        conn.execute(
            """
            INSERT INTO price_snapshots (
              id, entity_id, trading_date, close, volume, raw
            ) VALUES (%s, %s, %s, %s, %s, '{}'::jsonb)
            """,
            (
                row["id"], entity_id, row["trading_date"], row["close"],
                row["volume"],
            ),
        )
    conn.commit()
    return rows[-1]["trading_date"]


def test_calculate_signal_uses_prior_60_returns_only():
    signal = calculate_signal(
        entity_id="entity_scan",
        ticker="SCAN",
        rows=_history(final_return=0.03),
    )

    assert signal is not None
    assert signal.lookback_returns == 60
    assert signal.daily_return == pytest.approx(0.03)
    assert signal.sigma_move > 2.0
    assert signal.direction == "up"
    assert signal.trigger_reasons == ["sigma_move"]
    assert signal.volume_ratio_20d == pytest.approx(3.0)
    assert signal.five_day_return is not None
    assert signal.drawdown_20d is not None
    assert signal.drawdown_60d is not None
    assert len(signal.source_snapshot_ids) == 62


def test_scan_persists_replayable_triage_document_once(conn):
    trading_date = _seed_entity_and_prices(conn, "entity_scan", final_return=0.03)

    first = scan_dislocations(trading_date)
    second = scan_dislocations(trading_date)

    assert first == second
    assert len(first) == 1
    document = conn.execute(
        "SELECT * FROM documents WHERE id = %s", (first[0],)
    ).fetchone()
    assert document["source_type"] == "market_dislocation"
    assert document["entity_id"] == "entity_scan"
    assert document["publisher_time"].tzinfo is not None
    payload = json.loads(bytes(document["raw_bytes"]))
    assert payload["lookback_returns"] == 60
    assert payload["sigma_move"] > 2.0
    assert len(payload["source_snapshot_ids"]) == 62
    stored = conn.execute(
        "SELECT * FROM dislocation_signals WHERE document_id = %s",
        (first[0],),
    ).fetchone()
    assert stored["direction"] == "up"
    assert stored["trigger_reasons"] == ["sigma_move"]
    assert float(stored["volume_ratio_20d"]) == pytest.approx(3.0)
    assert stored["event_time"].tzinfo is not None
    assert stored["knowledge_time"] >= stored["event_time"]

    counts = conn.execute(
        """
        SELECT
          (SELECT count(*) FROM documents) AS documents,
          (SELECT count(*) FROM jobs WHERE job_type = 'parse_document') AS parse_jobs
        """
    ).fetchone()
    assert counts == {"documents": 1, "parse_jobs": 1}


def test_scan_persists_name_with_open_case(conn):
    trading_date = _seed_entity_and_prices(conn, "entity_open", final_return=0.03)
    conn.execute(
        """
        INSERT INTO cases (id, entity_id, category, state)
        VALUES ('case_open', 'entity_open', 'earnings', 'IN_REVIEW')
        """
    )
    conn.commit()

    document_ids = scan_dislocations(trading_date)
    assert len(document_ids) == 1
    signal = conn.execute(
        "SELECT case_id FROM dislocation_signals WHERE document_id = %s",
        (document_ids[0],),
    ).fetchone()
    assert signal["case_id"] == "case_open"


def test_new_dislocation_case_enqueues_typed_assessment(conn, monkeypatch):
    trading_date = _seed_entity_and_prices(conn, "entity_new", final_return=-0.09)
    document_id = scan_dislocations(trading_date)[0]
    parse_document(document_id)

    def fake_run_agent(*args, **kwargs):
        return (
            CaseTrigger(
                material=True,
                entity_ids=["entity_new"],
                category="dislocation",
                attribution="unknown",
                summary="Large downside move.",
                materiality_rationale="The move exceeded the fixed threshold.",
                suggested_questions=["Will the decline reverse within five sessions?"],
            ),
            "call_triage",
        )

    monkeypatch.setattr("desk.pipeline.orchestrator.run_agent", fake_run_agent)
    handle_triage(
        {"agent": "triage", "case_id": None, "input": {"document_id": document_id}}
    )

    case = conn.execute(
        "SELECT id FROM cases WHERE trigger_document_id = %s", (document_id,)
    ).fetchone()
    job_types = {
        row["job_type"]
        for row in conn.execute(
            "SELECT job_type FROM jobs WHERE payload->>'case_id' = %s", (case["id"],)
        ).fetchall()
    }
    assert {"run_agent:research", "run_agent:dislocation"} <= job_types


def test_scan_ignores_move_at_or_below_threshold(conn):
    trading_date = _seed_entity_and_prices(conn, "entity_quiet", final_return=0.01)

    assert scan_dislocations(trading_date) == []


def test_dislocation_triage_attaches_to_open_case_without_llm(conn, monkeypatch):
    trading_date = _seed_entity_and_prices(conn, "entity_race", final_return=0.03)
    document_id = scan_dislocations(trading_date)[0]
    parse_document(document_id)
    conn.execute(
        """
        INSERT INTO cases (id, entity_id, category, state)
        VALUES ('case_race', 'entity_race', 'earnings', 'IN_REVIEW')
        """
    )
    conn.commit()

    def unexpected_agent_call(*args, **kwargs):
        raise AssertionError("triage LLM should not run while an open case exists")

    monkeypatch.setattr("desk.pipeline.orchestrator.run_agent", unexpected_agent_call)
    handle_triage(
        {"agent": "triage", "case_id": None, "input": {"document_id": document_id}}
    )

    assert conn.execute("SELECT count(*) AS n FROM agent_calls").fetchone()["n"] == 0
    event = conn.execute(
        """
        SELECT payload FROM case_events
        WHERE case_id = 'case_race' AND event_type = 'dislocation_detected'
        """
    ).fetchone()
    assert event["payload"]["document_id"] == document_id
    assert event["payload"]["sigma_move"] > 2.0
    jobs = conn.execute(
        """
        SELECT payload FROM jobs
        WHERE job_type = 'run_agent:dislocation'
        """
    ).fetchall()
    assert len(jobs) == 1
    assert jobs[0]["payload"]["case_id"] == "case_race"

    # Redelivery does not append another event or enqueue another update.
    handle_triage(
        {"agent": "triage", "case_id": None, "input": {"document_id": document_id}}
    )
    counts = conn.execute(
        """
        SELECT
          (SELECT count(*) FROM case_events
             WHERE event_type = 'dislocation_detected') AS events,
          (SELECT count(*) FROM jobs
             WHERE job_type = 'run_agent:dislocation') AS jobs
        """
    ).fetchone()
    assert counts == {"events": 1, "jobs": 1}


def test_dislocation_signal_is_append_only(conn):
    trading_date = _seed_entity_and_prices(conn, "entity_ledger", final_return=-0.04)
    document_id = scan_dislocations(trading_date)[0]
    signal = conn.execute(
        "SELECT id, direction FROM dislocation_signals WHERE document_id = %s",
        (document_id,),
    ).fetchone()
    assert signal["direction"] == "down"
    with pytest.raises(Exception, match="append-only"):
        conn.execute(
            "UPDATE dislocation_signals SET direction = 'up' WHERE id = %s",
            (signal["id"],),
        )


def test_research_update_uses_new_evidence_without_rewinding_state(conn, monkeypatch):
    trading_date = _seed_entity_and_prices(conn, "entity_update", final_return=-0.09)
    document_id = scan_dislocations(trading_date)[0]
    parse_document(document_id)
    conn.execute(
        """
        INSERT INTO cases (id, entity_id, category, state)
        VALUES ('case_update', 'entity_update', 'earnings', 'ACTIVE')
        """
    )
    conn.commit()
    seen = {}

    def fake_run_agent(agent, case_id, input_obj, **kwargs):
        seen.update(
            agent=agent,
            case_id=case_id,
            input=input_obj.model_dump(),
            allowed_document_ids=kwargs["allowed_document_ids"],
        )
        return object(), "call_update"

    monkeypatch.setattr("desk.pipeline.orchestrator.run_agent", fake_run_agent)
    handle_research_update(
        {"case_id": "case_update", "document_id": document_id}
    )

    assert seen["agent"] == "dislocation"
    assert seen["case_id"] == "case_update"
    assert seen["input"]["research_update_reason"] == "new_market_dislocation"
    assert document_id in seen["allowed_document_ids"]
    state = conn.execute("SELECT state FROM cases WHERE id = 'case_update'").fetchone()
    assert state["state"] == "ACTIVE"

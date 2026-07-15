from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

import pytest

from desk.ingest.dislocation_scanner import (
    LOOKBACK_RETURNS,
    calculate_signal,
    scan_dislocations,
)
from desk.ledger.documents import parse_document
from desk.pipeline.orchestrator import handle_triage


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
            INSERT INTO price_snapshots (id, entity_id, trading_date, close, raw)
            VALUES (%s, %s, %s, %s, '{}'::jsonb)
            """,
            (row["id"], entity_id, row["trading_date"], row["close"]),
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

    counts = conn.execute(
        """
        SELECT
          (SELECT count(*) FROM documents) AS documents,
          (SELECT count(*) FROM jobs WHERE job_type = 'parse_document') AS parse_jobs
        """
    ).fetchone()
    assert counts == {"documents": 1, "parse_jobs": 1}


def test_scan_skips_name_with_open_case(conn):
    trading_date = _seed_entity_and_prices(conn, "entity_open", final_return=0.03)
    conn.execute(
        """
        INSERT INTO cases (id, entity_id, category, state)
        VALUES ('case_open', 'entity_open', 'earnings', 'IN_REVIEW')
        """
    )
    conn.commit()

    assert scan_dislocations(trading_date) == []
    assert conn.execute("SELECT count(*) AS n FROM documents").fetchone()["n"] == 0


def test_scan_ignores_move_at_or_below_threshold(conn):
    trading_date = _seed_entity_and_prices(conn, "entity_quiet", final_return=0.01)

    assert scan_dislocations(trading_date) == []


def test_dislocation_triage_rechecks_open_case_before_llm(conn, monkeypatch):
    trading_date = _seed_entity_and_prices(conn, "entity_race", final_return=0.03)
    document_id = scan_dislocations(trading_date)[0]
    parse_document(document_id)
    conn.execute(
        """
        INSERT INTO cases (id, entity_id, category, state)
        VALUES ('case_race', 'entity_race', 'earnings', 'TRIGGERED')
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

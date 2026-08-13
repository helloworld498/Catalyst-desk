from __future__ import annotations

import json
from datetime import UTC, datetime

from desk.db.json import jsonb
from desk.scoring.resolution import auto_resolve_contracts

AS_OF = datetime(2026, 7, 25, 18, 0, tzinfo=UTC)


def seed_contract(conn, *, contract_id: str, case_id: str, spec: dict) -> None:
    conn.execute(
        """
        INSERT INTO forecast_contracts (
          id, case_id, question, resolution_criteria, resolution_source,
          deadline, auto_resolution_spec, knowledge_time
        ) VALUES (%s, %s, 'Q?', 'structured criterion', 'structured source',
                  '2026-07-30T00:00:00Z', %s, '2026-07-20T00:00:00Z')
        """,
        (contract_id, case_id, jsonb(spec)),
    )
    conn.execute(
        """
        INSERT INTO forecasts (
          id, contract_id, probability, abstained, knowledge_time
        ) VALUES (%s, %s, 0.7, false, '2026-07-20T00:00:00Z')
        """,
        (f"forecast_{contract_id}", contract_id),
    )


def seed_entity_case(conn, *, entity_id: str, ticker: str, case_id: str) -> None:
    conn.execute(
        """
        INSERT INTO entities (id, name, primary_ticker, valid_from, knowledge_time)
        VALUES (%s, %s, %s, '2020-01-01T00:00:00Z', '2020-01-01T00:00:00Z')
        """,
        (entity_id, ticker, ticker),
    )
    conn.execute(
        """
        INSERT INTO cases (id, entity_id, category, state, opened_at)
        VALUES (%s, %s, 'earnings', 'ACTIVE', '2026-07-20T00:00:00Z')
        """,
        (case_id, entity_id),
    )


def test_auto_resolves_polygon_close_point_in_time(conn):
    seed_entity_case(conn, entity_id="entity_price", ticker="PRICE", case_id="case_price")
    seed_contract(
        conn,
        contract_id="contract_price",
        case_id="case_price",
        spec={
            "source": "polygon_eod",
            "metric": "close",
            "operator": "gt",
            "threshold": 100,
            "observation_date": "2026-07-23",
        },
    )
    conn.execute(
        """
        INSERT INTO price_snapshots (
          id, entity_id, trading_date, close, knowledge_time, raw
        ) VALUES
          ('price_visible', 'entity_price', '2026-07-23', 101,
           '2026-07-24T00:00:00Z', '{}'),
          ('price_future', 'entity_price', '2026-07-23', 99,
           '2026-07-26T00:00:00Z', '{}')
        """
    )
    conn.commit()

    result = auto_resolve_contracts(as_of=AS_OF)

    assert result.checked == result.resolved == 1
    resolution = conn.execute(
        "SELECT * FROM resolutions WHERE contract_id = 'contract_price'"
    ).fetchone()
    assert resolution["outcome"] is True
    assert resolution["resolved_by"] == "system:auto-resolution-v1"
    assert resolution["evidence_json"]["snapshot_id"] == "price_visible"
    assert conn.execute(
        "SELECT count(*) n FROM scores WHERE contract_id = 'contract_price'"
    ).fetchone()["n"] == 1


def test_auto_resolves_fmp_actual_and_leaves_missing_evidence(conn):
    seed_entity_case(conn, entity_id="entity_fmp", ticker="FMP", case_id="case_fmp")
    seed_contract(
        conn,
        contract_id="contract_fmp",
        case_id="case_fmp",
        spec={
            "source": "fmp_earnings",
            "metric": "revenue_actual",
            "operator": "gte",
            "threshold": 500,
            "observation_date": "2026-07-23",
        },
    )
    payload = {
        "calendar": [
            {"date": "2026-07-23", "revenueActual": 499, "epsActual": 1.2}
        ]
    }
    conn.execute(
        """
        INSERT INTO documents (
          id, entity_id, source_type, source_url, retrieved_time, knowledge_time,
          content_sha256, raw_bytes, parser_version, parsed_text
        ) VALUES (
          'doc_fmp', 'entity_fmp', 'vendor_note', 'fmp://earning_calendar/FMP',
          '2026-07-24T00:00:00Z', '2026-07-24T00:00:00Z',
          'hash_fmp', %s, 'json-v1', %s
        )
        """,
        (json.dumps(payload).encode(), json.dumps(payload)),
    )
    conn.commit()

    result = auto_resolve_contracts(as_of=AS_OF)

    assert result.checked == result.resolved == 1
    resolution = conn.execute(
        "SELECT * FROM resolutions WHERE contract_id = 'contract_fmp'"
    ).fetchone()
    assert resolution["outcome"] is False
    assert resolution["resolution_document_id"] == "doc_fmp"
    assert resolution["evidence_json"]["observed_value"] == "499"


def test_auto_resolution_refuses_invalid_or_future_specs(conn):
    seed_entity_case(conn, entity_id="entity_skip", ticker="SKIP", case_id="case_skip")
    seed_contract(
        conn,
        contract_id="contract_skip",
        case_id="case_skip",
        spec={
            "source": "polygon_eod",
            "metric": "close",
            "operator": "gt",
            "threshold": 100,
            "observation_date": "2026-07-27",
        },
    )
    conn.commit()

    result = auto_resolve_contracts(as_of=AS_OF)

    assert result.checked == 1
    assert result.resolved == 0
    assert result.unresolved == 1
    assert conn.execute("SELECT count(*) n FROM resolutions").fetchone()["n"] == 0

from __future__ import annotations

from datetime import UTC, datetime

import psycopg
import pytest

from desk.ids import new_id

LEDGER_TABLES = [
    "entities",
    "entity_aliases",
    "documents",
    "price_snapshots",
    "option_surface_snapshots",
    "consensus_snapshots",
    "dislocation_signals",
    "macro_events",
    "case_events",
    "agent_calls",
    "forecast_contracts",
    "forecasts",
    "resolutions",
    "scores",
    "alerts_sent",
    "source_runs",
    "job_events",
    "health_reports",
    "operational_alerts",
    "operational_alert_deliveries",
]


def test_every_fact_ledger_has_temporal_and_correction_columns(conn):
    rows = conn.execute(
        """
        SELECT table_name,
               bool_or(column_name = 'event_time') AS has_event_time,
               bool_or(column_name = 'knowledge_time') AS has_knowledge_time,
               bool_or(column_name = 'supersedes_id') AS has_supersedes_id
        FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND table_name = ANY(%s)
        GROUP BY table_name
        """,
        (LEDGER_TABLES,),
    ).fetchall()
    by_table = {row["table_name"]: row for row in rows}
    assert set(by_table) == set(LEDGER_TABLES)
    for table in LEDGER_TABLES:
        assert by_table[table]["has_event_time"], table
        assert by_table[table]["has_knowledge_time"], table
        assert by_table[table]["has_supersedes_id"], table


def test_bitemporal_consensus_read_filters_knowledge_time(conn):
    entity_id = "entity_bt"
    conn.execute(
        """
        INSERT INTO entities (id, name, primary_ticker, valid_from, knowledge_time)
        VALUES (%s, 'Micron', 'MU', %s, %s)
        """,
        (entity_id, "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
    )
    conn.execute(
        """
        INSERT INTO consensus_snapshots (
          id, entity_id, as_of_date, metric, mean, knowledge_time, raw
        ) VALUES (%s, %s, %s, 'eps_next_q', 1.23, %s, '{}'::jsonb)
        """,
        (new_id(), entity_id, "2026-07-01", "2026-07-09T15:00:00Z"),
    )
    conn.commit()

    t1 = datetime(2026, 7, 9, 14, 0, tzinfo=UTC)
    t3 = datetime(2026, 7, 9, 16, 0, tzinfo=UTC)
    early = conn.execute(
        "SELECT * FROM consensus_snapshots WHERE as_of_date = %s AND knowledge_time <= %s",
        ("2026-07-01", t1),
    ).fetchall()
    late = conn.execute(
        "SELECT * FROM consensus_snapshots WHERE as_of_date = %s AND knowledge_time <= %s",
        ("2026-07-01", t3),
    ).fetchall()
    assert early == []
    assert len(late) == 1


def test_ledger_immutability(conn):
    insert_minimal_ledger_rows(conn)
    for table in LEDGER_TABLES:
        column = "question" if table == "forecast_contracts" else "id"
        # The UPDATE must actually change the value: forbid_mutation()
        # legitimately allows byte-identical no-op updates on
        # forecast_contracts (the status-only carve-out).
        with pytest.raises(psycopg.Error):
            conn.execute(f"UPDATE {table} SET {column} = {column} || '_mut'")
            conn.commit()
        conn.rollback()
        with pytest.raises(psycopg.Error):
            conn.execute(f"DELETE FROM {table}")
            conn.commit()
        conn.rollback()


def insert_minimal_ledger_rows(conn):
    conn.execute(
        """
        INSERT INTO entities (id, name, primary_ticker, valid_from)
        VALUES ('entity_ledger', 'Ledger Co', 'LEDG', '2026-01-01T00:00:00Z')
        """
    )
    conn.execute(
        """
        INSERT INTO entity_aliases (id, entity_id, namespace, value, valid_from)
        VALUES ('alias_ledger', 'entity_ledger', 'ticker', 'LEDG', '2026-01-01T00:00:00Z')
        """
    )
    conn.execute(
        """
        INSERT INTO documents (
          id, entity_id, source_type, source_url, retrieved_time, content_sha256, raw_bytes, meta
        ) VALUES (
          'doc_ledger', 'entity_ledger', 'manual', 'fixture://ledger', now(), 'hash_ledger',
          decode('00', 'hex'), '{}'::jsonb
        )
        """
    )
    conn.execute(
        """
        INSERT INTO price_snapshots (id, entity_id, trading_date, raw)
        VALUES ('price_ledger', 'entity_ledger', '2026-07-09', '{}'::jsonb)
        """
    )
    conn.execute(
        """
        INSERT INTO option_surface_snapshots (id, entity_id, trading_date, raw)
        VALUES ('option_ledger', 'entity_ledger', '2026-07-09', '{}'::jsonb)
        """
    )
    conn.execute(
        """
        INSERT INTO consensus_snapshots (id, entity_id, as_of_date, metric, raw)
        VALUES ('consensus_ledger', 'entity_ledger', '2026-07-09', 'eps_next_q', '{}'::jsonb)
        """
    )
    conn.execute(
        """
        INSERT INTO macro_events (
          id, event_type, event_name, event_time, source_url
        ) VALUES (
          'macro_ledger', 'cpi', 'CPI', '2026-08-12T12:30:00Z', 'fixture://macro'
        )
        """
    )
    conn.execute(
        """
        INSERT INTO cases (id, entity_id, category, state, trigger_document_id)
        VALUES ('case_ledger', 'entity_ledger', 'earnings', 'RESOLVING', 'doc_ledger')
        """
    )
    conn.execute(
        """
        INSERT INTO dislocation_signals (
          id, entity_id, case_id, document_id, trading_date, event_time,
          signal_version, trigger_reasons, direction, close, prior_close,
          daily_return, trailing_volatility, sigma_move, lookback_returns,
          source_snapshot_ids
        ) VALUES (
          'signal_ledger', 'entity_ledger', 'case_ledger', 'doc_ledger',
          '2026-07-09', '2026-07-09T20:00:00Z', 'v1', ARRAY['sigma_move'],
          'down', 90, 100, -0.1, 0.02, 5, 60, ARRAY['price_ledger']
        )
        """
    )
    conn.execute(
        """
        INSERT INTO case_events (id, case_id, event_type, actor, payload)
        VALUES ('event_ledger', 'case_ledger', 'state_change', 'system', '{}'::jsonb)
        """
    )
    conn.execute(
        """
        INSERT INTO alerts_sent (case_event_id, channel)
        VALUES ('event_ledger', 'fixture')
        """
    )
    conn.execute(
        """
        INSERT INTO agent_calls (
          id, case_id, agent, model_id, prompt_sha256, prompt_text, input_json, valid
        ) VALUES (
          'call_ledger', 'case_ledger', 'forecast', 'model', 'hash', 'prompt', '{}'::jsonb, true
        )
        """
    )
    conn.execute(
        """
        INSERT INTO forecast_contracts (
          id, case_id, question, resolution_criteria, resolution_source, deadline,
          created_from_agent_call
        ) VALUES (
          'contract_ledger', 'case_ledger', 'Question?', 'Criteria', 'Source',
          '2026-07-10T00:00:00Z', 'call_ledger'
        )
        """
    )
    conn.execute(
        """
        INSERT INTO forecasts (id, contract_id, probability, abstained, agent_call_id)
        VALUES ('forecast_ledger', 'contract_ledger', 0.5, false, 'call_ledger')
        """
    )
    conn.execute(
        """
        INSERT INTO resolutions (id, contract_id, outcome, resolved_by)
        VALUES ('resolution_ledger', 'contract_ledger', true, 'human:test')
        """
    )
    conn.execute(
        """
        INSERT INTO scores (id, contract_id, forecast_id, brier, log_score)
        VALUES ('score_ledger', 'contract_ledger', 'forecast_ledger', 0.25, -0.69)
        """
    )
    conn.execute(
        """
        INSERT INTO jobs (id, job_type, payload)
        VALUES ('job_ledger', 'fixture', '{}'::jsonb)
        """
    )
    conn.execute(
        """
        INSERT INTO job_events (
          id, job_id, job_type, event_type, event_time, payload
        ) VALUES (
          'job_event_ledger', 'job_ledger', 'fixture', 'queued', now(), '{}'::jsonb
        )
        """
    )
    conn.execute(
        """
        INSERT INTO source_runs (
          id, run_id, source, status, event_time, started_at, policy_version
        ) VALUES (
          'source_run_ledger', 'run_ledger', 'fixture', 'started', now(), now(), 'v1'
        )
        """
    )
    conn.execute(
        """
        INSERT INTO health_reports (
          id, event_time, status, policy_version, fingerprint, checks
        ) VALUES (
          'health_ledger', now(), 'healthy', 'v1', 'healthy', '{}'::jsonb
        )
        """
    )
    conn.execute(
        """
        INSERT INTO operational_alerts (
          id, event_time, alert_type, status, severity, fingerprint,
          message, policy_version
        ) VALUES (
          'operational_alert_ledger', now(), 'fixture', 'open', 'warning',
          'fixture', 'Fixture alert', 'v1'
        )
        """
    )
    conn.execute(
        """
        INSERT INTO operational_alert_deliveries (
          id, alert_id, channel, event_time
        ) VALUES (
          'operational_delivery_ledger', 'operational_alert_ledger', 'fixture', now()
        )
        """
    )
    conn.commit()

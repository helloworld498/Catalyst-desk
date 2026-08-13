
from fastapi.testclient import TestClient

from config.settings import get_settings
from desk.api.app import create_app


def test_opportunity_packet_is_bitemporal(conn, monkeypatch):
    monkeypatch.setenv("API_BEARER_TOKEN", "test-token")
    get_settings.cache_clear()
    conn.execute(
        """
        INSERT INTO entities (
          id, name, primary_ticker, valid_from, knowledge_time
        ) VALUES (
          'entity_mu', 'Micron Technology', 'MU',
          '2020-01-01T00:00:00Z', '2020-01-01T00:00:00Z'
        )
        """
    )
    conn.execute(
        """
        INSERT INTO documents (
          id, entity_id, source_type, source_url, publisher_time,
          retrieved_time, knowledge_time, content_sha256, raw_bytes,
          parser_version, parsed_text, meta
        ) VALUES (
          'doc_mu_drop', 'entity_mu', 'market_dislocation', 'sensor://mu',
          '2026-07-09T20:00:00Z', '2026-07-10T00:00:00Z',
          '2026-07-10T00:00:00Z', 'hash_mu_drop', decode('00', 'hex'),
          'v1', 'MU declined nine percent.', '{}'::jsonb
        )
        """
    )
    conn.execute(
        """
        INSERT INTO cases (
          id, entity_id, category, state, trigger_document_id, opened_at
        ) VALUES (
          'case_mu', 'entity_mu', 'dislocation', 'IN_REVIEW',
          'doc_mu_drop', '2026-07-10T00:01:00Z'
        )
        """
    )
    conn.execute(
        """
        INSERT INTO dislocation_signals (
          id, entity_id, case_id, document_id, trading_date, event_time,
          knowledge_time, signal_version, trigger_reasons, direction, close,
          prior_close, daily_return, trailing_volatility, sigma_move,
          benchmark_return, excess_return, volume_ratio_20d, five_day_return,
          drawdown_20d, drawdown_60d, lookback_returns, source_snapshot_ids
        ) VALUES (
          'signal_mu', 'entity_mu', 'case_mu', 'doc_mu_drop', '2026-07-09',
          '2026-07-09T20:00:00Z', '2026-07-10T00:02:00Z', 'v1',
          ARRAY['sigma_move','raw_return'], 'down', 88.4, 97.1, -0.0896,
          0.025, 3.584, -0.02, -0.0696, 2.8, -0.12, -0.15, -0.18, 60,
          ARRAY[]::text[]
        )
        """
    )
    conn.execute(
        """
        INSERT INTO agent_calls (
          id, case_id, agent, model_id, prompt_sha256, prompt_text,
          input_json, output_json, valid, knowledge_time
        ) VALUES (
          'call_mu_dislocation', 'case_mu', 'dislocation', 'model', 'hash',
          'prompt', '{"new_document_id":"doc_mu_drop"}'::jsonb,
          '{"classification":"unexplained"}'::jsonb, true,
          '2026-07-10T00:05:00Z'
        )
        """
    )
    conn.execute(
        """
        INSERT INTO consensus_snapshots (
          id, entity_id, as_of_date, metric, mean, knowledge_time, raw
        ) VALUES (
          'consensus_mu_late', 'entity_mu', '2026-07-10', 'eps_next_q', 2.5,
          '2026-07-11T00:00:00Z', '{}'::jsonb
        )
        """
    )
    conn.commit()

    client = TestClient(create_app())
    headers = {"Authorization": "Bearer test-token"}
    early = client.get(
        "/dislocations/signal_mu?as_of=2026-07-10T12:00:00Z", headers=headers
    )
    assert early.status_code == 200
    packet = early.json()
    assert packet["signal"]["primary_ticker"] == "MU"
    assert packet["assessment"]["output_json"]["classification"] == "unexplained"
    assert packet["market_context"]["consensus"] == []
    assert "consensus_unavailable" in packet["data_warnings"]

    late = client.get(
        "/dislocations/signal_mu?as_of=2026-07-12T00:00:00Z", headers=headers
    )
    assert late.status_code == 200
    assert len(late.json()["market_context"]["consensus"]) == 1

    hidden = client.get(
        "/dislocations/signal_mu?as_of=2026-07-09T21:00:00Z", headers=headers
    )
    assert hidden.status_code == 404
    get_settings.cache_clear()

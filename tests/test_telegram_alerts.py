from __future__ import annotations

import pytest

from config.settings import get_settings
from desk.alerts.telegram import run_once
from desk.db.json import jsonb
from desk.ids import new_id
from desk.pipeline.states import State, create_case, transition


@pytest.fixture
def telegram_env(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-bot-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "12345")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def seed_entity(conn, entity_id: str = "ent_nvda", ticker: str = "NVDA") -> str:
    conn.execute(
        """
        INSERT INTO entities (id, name, primary_ticker, valid_from)
        VALUES (%s, 'NVIDIA Corp', %s, now() - interval '1 year')
        """,
        (entity_id, ticker),
    )
    conn.commit()
    return entity_id


def seed_triggered_case(conn, entity_id: str) -> str:
    case_id = create_case(
        entity_id=entity_id, category="earnings", trigger_document_id=None, conn=conn
    )
    conn.commit()
    return case_id


def add_contract_with_forecast(conn, case_id: str, probability: float = 0.72) -> None:
    contract_id = f"contract_{case_id}"
    conn.execute(
        """
        INSERT INTO forecast_contracts (
          id, case_id, question, resolution_criteria, resolution_source, deadline
        ) VALUES (%s, %s, 'Will FY guidance be raised?', 'C', 'S',
                  now() + interval '7 days')
        """,
        (contract_id, case_id),
    )
    conn.execute(
        """
        INSERT INTO forecasts (id, contract_id, probability, abstained)
        VALUES (%s, %s, %s, false)
        """,
        (f"forecast_{case_id}", contract_id, probability),
    )
    conn.commit()


def walk_to_in_review(conn, case_id: str) -> None:
    for state in (State.TRIAGED, State.RESEARCHING, State.FORECASTED, State.IN_REVIEW):
        transition(case_id, state, "system", conn=conn)
    conn.commit()


def test_disabled_without_config(conn, monkeypatch):
    # Env vars beat the .env file in pydantic-settings, so empty strings
    # force the unconfigured state even on a box with a real .env.
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "")
    get_settings.cache_clear()
    seed_triggered_case(conn, seed_entity(conn))
    sent = run_once(send=lambda text: pytest.fail("must not send when unconfigured"))
    assert sent == 0


def test_case_opened_alert_sends_once(conn, telegram_env):
    seed_triggered_case(conn, seed_entity(conn))
    messages: list[str] = []

    assert run_once(send=messages.append) == 1
    assert len(messages) == 1
    assert "Case opened" in messages[0]
    assert "NVDA" in messages[0]
    assert "earnings" in messages[0]

    # Rerun: dedupe table makes it a no-op.
    assert run_once(send=messages.append) == 0
    assert len(messages) == 1


def test_in_review_alert_includes_forecast(conn, telegram_env):
    case_id = seed_triggered_case(conn, seed_entity(conn))
    run_once(send=lambda text: None)  # consume the TRIGGERED alert

    add_contract_with_forecast(conn, case_id, probability=0.72)
    walk_to_in_review(conn, case_id)

    messages: list[str] = []
    # Intermediate states (TRIAGED, RESEARCHING, FORECASTED) must not alert.
    assert run_once(send=messages.append) == 1
    assert "Review needed" in messages[0]
    assert "Will FY guidance be raised?" in messages[0]
    assert "p=0.72" in messages[0]
    assert case_id in messages[0]


def test_failed_send_does_not_lose_or_duplicate(conn, telegram_env):
    entity_id = seed_entity(conn)
    seed_triggered_case(conn, entity_id)
    seed_triggered_case(conn, entity_id)

    calls: list[str] = []

    def flaky(text: str) -> None:
        calls.append(text)
        if len(calls) == 2:
            raise RuntimeError("network down")

    with pytest.raises(RuntimeError):
        run_once(send=flaky)

    # First alert was delivered and recorded; the failed one is retried alone.
    messages: list[str] = []
    assert run_once(send=messages.append) == 1
    assert len(messages) == 1


def test_dislocation_alert_includes_move_details(conn, telegram_env):
    case_id = seed_triggered_case(conn, seed_entity(conn, ticker="MU"))
    run_once(send=lambda text: None)  # consume case-open alert
    conn.execute(
        """
        INSERT INTO case_events (id, case_id, event_type, actor, payload)
        VALUES (%s, %s, 'dislocation_detected', 'system:dislocation_scanner', %s)
        """,
        (
            new_id(),
            case_id,
            jsonb(
                {
                    "document_id": "doc_mu_drop",
                    "daily_return": -0.092,
                    "sigma_move": 3.1,
                    "volume_ratio_20d": 2.8,
                }
            ),
        ),
    )
    conn.commit()

    messages: list[str] = []
    assert run_once(send=messages.append) == 1
    assert "Price dislocation: MU" in messages[0]
    assert "move -9.2%" in messages[0]
    assert "3.1 sigma" in messages[0]
    assert "volume 2.8x" in messages[0]


def test_operational_alert_sends_once(conn, telegram_env):
    conn.execute(
        """
        INSERT INTO operational_alerts (
          id, event_time, alert_type, status, severity, fingerprint,
          message, payload, policy_version
        ) VALUES (
          'ops_alert', now(), 'health', 'open', 'warning', 'fingerprint',
          'Catalyst Desk operational health degraded: source:edgar',
          '{"checks":{"source:edgar":{"message":"latest source run is stale"}}}'::jsonb,
          'test'
        )
        """
    )
    conn.commit()

    messages: list[str] = []
    assert run_once(send=messages.append) == 1
    assert "Operational health WARNING" in messages[0]
    assert "source:edgar" in messages[0]
    assert run_once(send=messages.append) == 0

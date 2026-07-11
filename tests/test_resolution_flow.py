from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from config.settings import get_settings
from desk.api.app import app
from desk.pipeline.states import State, transition
from desk.scoring.resolution import mark_resolution_due, record_resolution

HEADERS = {"Authorization": "Bearer test-token"}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("API_BEARER_TOKEN", "test-token")
    get_settings.cache_clear()
    yield TestClient(app)
    get_settings.cache_clear()


def seed_case_with_contract(conn, case_id: str, state: str, deadline_sql: str,
                            probability: float = 0.7) -> str:
    contract_id = f"contract_{case_id}"
    conn.execute(
        "INSERT INTO cases (id, category, state) VALUES (%s, 'earnings', %s)",
        (case_id, state),
    )
    conn.execute(
        f"""
        INSERT INTO forecast_contracts (
          id, case_id, question, resolution_criteria, resolution_source, deadline
        ) VALUES (%s, %s, 'Q?', 'C', 'S', {deadline_sql})
        """,
        (contract_id, case_id),
    )
    conn.execute(
        f"""
        INSERT INTO forecasts (id, contract_id, probability, abstained, knowledge_time)
        VALUES (%s, %s, %s, false, {deadline_sql} - interval '1 hour')
        """,
        (f"forecast_{case_id}", contract_id, probability),
    )
    conn.commit()
    return contract_id


def events_of(conn, case_id: str, event_type: str) -> list:
    return conn.execute(
        "SELECT * FROM case_events WHERE case_id = %s AND event_type = %s",
        (case_id, event_type),
    ).fetchall()


def test_deadline_during_review_does_not_strand(conn):
    contract_id = seed_case_with_contract(
        conn, "case_strand", "IN_REVIEW", "now() - interval '2 hours'"
    )

    # Sweep while still under review: warn once, do NOT consume eligibility.
    assert mark_resolution_due() == 0
    assert conn.execute(
        "SELECT state FROM cases WHERE id = 'case_strand'"
    ).fetchone()["state"] == "IN_REVIEW"
    assert len(events_of(conn, "case_strand", "deadline_passed_pre_approval")) == 1

    # Second sweep: still pending, no duplicate warning.
    assert mark_resolution_due() == 0
    assert len(events_of(conn, "case_strand", "deadline_passed_pre_approval")) == 1

    # Human approves late; the NEXT sweep must still pick the contract up.
    transition("case_strand", State.ACTIVE, "human:test")
    assert mark_resolution_due() == 1
    assert conn.execute(
        "SELECT state FROM cases WHERE id = 'case_strand'"
    ).fetchone()["state"] == "RESOLVING"
    assert len(events_of(conn, "case_strand", "resolution_due")) == 1

    # And the sweep after that is a no-op, not a re-fire.
    assert mark_resolution_due() == 0

    resolution_id = record_resolution(
        contract_id, outcome=True, resolution_document_id=None, resolved_by="human:test"
    )
    assert resolution_id
    assert conn.execute(
        "SELECT state FROM cases WHERE id = 'case_strand'"
    ).fetchone()["state"] == "CLOSED"


def test_reject_voids_open_contracts(conn, client):
    contract_id = seed_case_with_contract(
        conn, "case_reject", "IN_REVIEW", "now() + interval '5 days'"
    )
    response = client.post(
        "/cases/case_reject/review",
        json={"approved": False, "actor": "human:reviewer"},
        headers=HEADERS,
    )
    assert response.status_code == 200

    contract = conn.execute(
        "SELECT status FROM forecast_contracts WHERE id = %s", (contract_id,)
    ).fetchone()
    assert contract["status"] == "voided"
    resolution = conn.execute(
        "SELECT * FROM resolutions WHERE contract_id = %s", (contract_id,)
    ).fetchone()
    assert resolution["voided"] is True
    assert resolution["void_reason"] == "case_rejected"
    assert resolution["resolved_by"] == "human:reviewer"
    assert conn.execute(
        "SELECT count(*) AS n FROM scores WHERE contract_id = %s", (contract_id,)
    ).fetchone()["n"] == 0


def test_resolve_endpoint_idempotent_and_conflicting(conn, client):
    contract_id = seed_case_with_contract(
        conn, "case_resolve", "ACTIVE", "now() - interval '1 hour'", probability=0.8
    )
    body = {"actor": "human:resolver", "outcome": True}
    first = client.post(f"/contracts/{contract_id}/resolve", json=body, headers=HEADERS)
    assert first.status_code == 200
    resolution_id = first.json()["resolution_id"]

    assert conn.execute(
        "SELECT state FROM cases WHERE id = 'case_resolve'"
    ).fetchone()["state"] == "CLOSED"
    score = conn.execute(
        "SELECT brier FROM scores WHERE contract_id = %s", (contract_id,)
    ).fetchone()
    assert abs(float(score["brier"]) - (0.8 - 1.0) ** 2) < 1e-9

    # Same outcome again: idempotent, same resolution id.
    second = client.post(f"/contracts/{contract_id}/resolve", json=body, headers=HEADERS)
    assert second.status_code == 200
    assert second.json()["resolution_id"] == resolution_id
    assert conn.execute(
        "SELECT count(*) AS n FROM scores WHERE contract_id = %s", (contract_id,)
    ).fetchone()["n"] == 1

    # Conflicting outcome: refused, ledger unchanged.
    conflict = client.post(
        f"/contracts/{contract_id}/resolve",
        json={"actor": "human:resolver", "outcome": False},
        headers=HEADERS,
    )
    assert conflict.status_code == 409


def test_resolve_endpoint_validation(conn, client):
    assert client.post(
        "/contracts/nope/resolve",
        json={"actor": "human:x", "outcome": True},
        headers=HEADERS,
    ).status_code == 404

    contract_id = seed_case_with_contract(
        conn, "case_valid", "ACTIVE", "now() - interval '1 hour'"
    )
    # Voided with an outcome is contradictory.
    assert client.post(
        f"/contracts/{contract_id}/resolve",
        json={"actor": "human:x", "outcome": True, "voided": True},
        headers=HEADERS,
    ).status_code == 422
    # Non-human actor is rejected by schema validation.
    assert client.post(
        f"/contracts/{contract_id}/resolve",
        json={"actor": "agent:forecast", "outcome": True},
        headers=HEADERS,
    ).status_code == 422

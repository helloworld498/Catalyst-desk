from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from config.settings import get_settings
from desk.api.app import app
from desk.ledger.documents import store_document
from desk.pipeline.queue import claim, complete
from desk.pipeline.worker import dispatch
from desk.replay import replay
from desk.scoring.resolution import record_resolution

DOC_QUOTE = "Revenue rose 20 percent year over year"
CONTRARY_QUOTE = "Management flagged softening enterprise demand"
DOC_TEXT = f"Q2 results are out. {DOC_QUOTE}. However, {CONTRARY_QUOTE}."


def make_fake_call_anthropic(entity_id: str):
    """Deterministic stand-in for the Anthropic API, keyed off the prompt."""

    def _case_id(prompt_text: str) -> str:
        match = re.search(r'"case_id": "([^"]+)"', prompt_text)
        assert match is not None, "case_id missing from prompt input_json"
        return match.group(1)

    def fake(
        system: str,
        user: str,
        model_id: str,
        max_tokens: int,
        thinking: bool = False,
        *,
        cache_key: str | None = None,
        openrouter_provider: dict | None = None,
    ):
        del cache_key, openrouter_provider
        prompt_text = f"{system}\n\n{user}"
        doc_ids = re.findall(r"\[document_id=([^\]]+)\]", prompt_text)
        doc_id = doc_ids[0] if doc_ids else None
        if "triage analyst" in prompt_text:
            out = {
                "material": True,
                "entity_ids": [entity_id],
                "category": "earnings",
                "attribution": "named",
                "summary": "Strong quarter with revenue beat.",
                "materiality_rationale": "Revenue grew 20% vs consensus expectations.",
                "suggested_questions": ["Will FY guidance be raised?"],
            }
        elif "research analyst" in prompt_text:
            out = {
                "case_id": _case_id(prompt_text),
                "claims": [
                    {
                        "text": "Revenue grew 20% year over year.",
                        "document_id": doc_id,
                        "quote_span": DOC_QUOTE,
                    }
                ],
                "kpi_table": {"revenue_growth_yoy": "20%"},
                "consensus_context": "Street expected low-teens growth.",
                "unresolved_questions": [],
            }
        elif "senior forecaster" in prompt_text:
            # The superforecaster prompt must receive the ledger's own
            # calibration record and the procedure steps.
            assert '"calibration_feedback"' in prompt_text
            assert "OUTSIDE VIEW" in prompt_text
            out = {
                "contract": {
                    "question": "Will FY revenue guidance be raised at the next earnings release?",
                    "resolution_criteria": "Company raises FY revenue guidance next quarter.",
                    "resolution_source": "Next earnings press release",
                    "deadline": "2027-01-01T00:00:00+00:00",
                },
                "probability": 0.65,
                "abstained": False,
                "scenarios": {"raise": 0.65, "hold": 0.30, "cut": 0.05},
                "evidence_document_ids": [doc_id],
            }
        elif "challenge analyst" in prompt_text:
            out = {
                "case_id": _case_id(prompt_text),
                "strongest_contrary_evidence": [
                    {
                        "text": "Enterprise demand may be softening.",
                        "document_id": doc_id,
                        "quote_span": CONTRARY_QUOTE,
                    }
                ],
                "flip_condition": "Guidance is cut at the next earnings release.",
                "probability_adjustment_suggested": -0.05,
                "verdict": "weakened",
            }
        else:
            raise AssertionError(f"unrecognized agent prompt: {prompt_text[:100]}")
        return json.dumps(out), 100, 50

    return fake


def drain_queue(max_jobs: int = 25) -> None:
    for _ in range(max_jobs):
        job = claim("test-worker")
        if job is None:
            return
        dispatch(job)
        complete(job.id)
    raise AssertionError("queue did not drain")


def seed_entity(conn, entity_id: str) -> None:
    conn.execute(
        """
        INSERT INTO entities (id, name, primary_ticker, valid_from, knowledge_time)
        VALUES (%s, 'Pipeline Co', 'PIPE', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')
        """,
        (entity_id,),
    )
    conn.commit()


def test_full_pipeline_document_to_closed_case(conn, monkeypatch):
    entity_id = "entity_pipeline"
    seed_entity(conn, entity_id)
    fake = make_fake_call_anthropic(entity_id)
    monkeypatch.setattr("desk.agents.runner.call_anthropic", fake)
    monkeypatch.setattr("desk.agents.runner.call_openrouter", fake)

    document_id = store_document(
        source_type="press_release",
        source_url="fixture://press-release",
        raw=DOC_TEXT.encode("utf-8"),
        publisher_time=None,
        entity_id=entity_id,
        meta={"content_type": "text/plain"},
    )
    drain_queue()

    # Pipeline ran end to end: parse -> triage -> case -> research ->
    # forecast -> challenge -> IN_REVIEW.
    case = conn.execute(
        "SELECT * FROM cases WHERE trigger_document_id = %s", (document_id,)
    ).fetchone()
    assert case is not None
    assert case["state"] == "IN_REVIEW"
    assert case["entity_id"] == entity_id

    calls = conn.execute(
        "SELECT agent, valid FROM agent_calls ORDER BY knowledge_time"
    ).fetchall()
    assert [row["agent"] for row in calls] == ["triage", "research", "forecast", "challenge"]
    assert all(row["valid"] for row in calls)

    contract = conn.execute(
        "SELECT * FROM forecast_contracts WHERE case_id = %s", (case["id"],)
    ).fetchone()
    assert contract is not None
    assert contract["status"] == "open"
    assert contract["created_from_agent_call"] is not None
    assert contract["schema_version"] == "v1"

    forecast_rows = conn.execute(
        "SELECT * FROM forecasts WHERE contract_id = %s ORDER BY knowledge_time",
        (contract["id"],),
    ).fetchall()
    # p0 preserved + challenge-applied revision (0.65 - 0.05), append-only.
    assert len(forecast_rows) == 2
    original, revision = forecast_rows
    assert float(original["probability"]) == 0.65
    assert original["revision_of"] is None
    assert original["evidence_document_ids"] == [document_id]
    assert original["schema_version"] == "v1"
    assert float(revision["probability"]) == 0.60
    assert revision["revision_of"] == original["id"]

    # Replayability is the definition of done (AGENTS.md 1.7). The +1 minute
    # covers app-clock vs DB-clock skew on rows just stamped by now().
    assert replay(case["id"], datetime.now(UTC) + timedelta(minutes=1)) == 0

    # Human review via the API (bearer auth enforced).
    monkeypatch.setenv("API_BEARER_TOKEN", "test-token")
    get_settings.cache_clear()
    try:
        client = TestClient(app)
        denied = client.post(
            f"/cases/{case['id']}/review",
            json={"approved": True, "actor": "human:reviewer"},
        )
        assert denied.status_code == 401

        headers = {"Authorization": "Bearer test-token"}
        approved = client.post(
            f"/cases/{case['id']}/review",
            json={"approved": True, "actor": "human:reviewer"},
            headers=headers,
        )
        assert approved.status_code == 200
        assert approved.json()["state"] == "ACTIVE"

        events = client.get("/events", headers=headers)
        assert events.status_code == 200
        assert any(row["event_type"] == "human_review" for row in events.json())

        # Dashboard endpoints.
        assert client.get("/dash").status_code == 200  # static shell, no auth
        st = client.get("/status", headers=headers)
        assert st.status_code == 200
        body = st.json()
        assert set(body["stages"]) == {
            "triage",
            "research",
            "forecast",
            "challenge",
            "dislocation",
        }
        assert body["stages"]["forecast"]["last_call"]["valid"] is True
        assert any(c["id"] == case["id"] for c in body["open_cases"])

        mx = client.get("/metrics", headers=headers)
        assert mx.status_code == 200
        mbody = mx.json()
        assert mbody["forecasts"]["total"] == 2  # p0 + challenge revision
        assert mbody["ledger"]["contracts"] == 1
        assert len(mbody["agents"]) == 4
    finally:
        get_settings.cache_clear()

    # Resolution -> score -> CLOSED.
    record_resolution(
        contract["id"],
        outcome=True,
        resolution_document_id=document_id,
        resolved_by="human:resolver",
    )
    case_after = conn.execute(
        "SELECT state FROM cases WHERE id = %s", (case["id"],)
    ).fetchone()
    assert case_after["state"] == "CLOSED"

    score = conn.execute(
        "SELECT * FROM scores WHERE contract_id = %s", (contract["id"],)
    ).fetchone()
    assert score is not None
    # The revision (p1 = 0.60) is the scored forecast, not p0.
    assert score["forecast_id"] == revision["id"]
    assert abs(float(score["brier"]) - (0.60 - 1.0) ** 2) < 1e-9

    contract_after = conn.execute(
        "SELECT status FROM forecast_contracts WHERE id = %s", (contract["id"],)
    ).fetchone()
    assert contract_after["status"] == "resolved"

    # Metrics reflect the graded outcome (calibration has one resolved pair).
    monkeypatch.setenv("API_BEARER_TOKEN", "test-token")
    get_settings.cache_clear()
    try:
        client = TestClient(app)
        mbody = client.get(
            "/metrics", headers={"Authorization": "Bearer test-token"}
        ).json()
        assert mbody["scores"]["graded"] == 1
        assert mbody["calibration"]["pairs"] == 1
        graded_bins = [b for b in mbody["calibration"]["bins"] if b["count"]]
        assert len(graded_bins) == 1
        assert graded_bins[0]["event_rate"] == 1.0
    finally:
        get_settings.cache_clear()


def test_non_material_triage_opens_no_case(conn, monkeypatch):
    entity_id = "entity_quiet"
    seed_entity(conn, entity_id)

    def fake(
        system: str,
        user: str,
        model_id: str,
        max_tokens: int,
        thinking: bool = False,
        *,
        cache_key: str | None = None,
        openrouter_provider: dict | None = None,
    ):
        del system, user, model_id, max_tokens, thinking, cache_key, openrouter_provider
        out = {
            "material": False,
            "entity_ids": [],
            "category": "earnings",
            "attribution": "unknown",
            "summary": "Routine administrative filing.",
            "materiality_rationale": "No new financial information.",
            "suggested_questions": [],
        }
        return json.dumps(out), 50, 25, 0.0001

    monkeypatch.setattr("desk.agents.runner.call_anthropic", fake)
    monkeypatch.setattr("desk.agents.runner.call_openrouter", fake)

    store_document(
        source_type="press_release",
        source_url="fixture://routine",
        raw=b"Routine administrative update with no material content.",
        publisher_time=None,
        entity_id=entity_id,
        meta={"content_type": "text/plain"},
    )
    drain_queue()

    cases = conn.execute("SELECT id FROM cases").fetchall()
    assert cases == []
    calls = conn.execute(
        "SELECT agent, valid, input_tokens, output_tokens, cost_usd FROM agent_calls"
    ).fetchall()
    assert len(calls) == 1
    assert calls[0]["agent"] == "triage"
    assert calls[0]["valid"] is True
    assert calls[0]["input_tokens"] == 50
    assert calls[0]["output_tokens"] == 25
    assert float(calls[0]["cost_usd"]) == 0.0001


def test_triage_forces_document_entity_id_over_ticker_or_cik(conn, monkeypatch):
    """DeepSeek often returns NFLX/CIK; dispose with documents.entity_id."""
    entity_id = "entity_netflix"
    seed_entity(conn, entity_id)
    seen: dict[str, str] = {}

    def fake(
        system: str,
        user: str,
        model_id: str,
        max_tokens: int,
        thinking: bool = False,
        *,
        cache_key: str | None = None,
        openrouter_provider: dict | None = None,
    ):
        del system, model_id, max_tokens, thinking, cache_key, openrouter_provider
        seen["user"] = user
        out = {
            "material": True,
            "entity_ids": ["NFLX", "0001065280"],
            "category": "earnings",
            "attribution": "named",
            "summary": "Netflix reported quarterly results.",
            "materiality_rationale": "Earnings 8-K with new results.",
            "suggested_questions": ["Will Netflix beat consensus next quarter?"],
        }
        return json.dumps(out), 50, 25, 0.0001

    monkeypatch.setattr("desk.agents.runner.call_anthropic", fake)
    monkeypatch.setattr("desk.agents.runner.call_openrouter", fake)

    document_id = store_document(
        source_type="edgar_filing",
        source_url="fixture://nflx-8k",
        raw=b"NETFLIX INC Form 8-K. Revenue rose 20 percent year over year.",
        publisher_time=None,
        entity_id=entity_id,
        meta={"content_type": "text/plain", "form_type": "8-K"},
    )
    # Only drain parse + triage; don't need the full research chain.
    for _ in range(5):
        job = claim("test-worker")
        if job is None:
            break
        if job.job_type.startswith("run_agent:") and job.job_type != "run_agent:triage":
            # Leave downstream agents queued; triage is what we care about.
            complete(job.id)
            continue
        dispatch(job)
        complete(job.id)

    case = conn.execute(
        "SELECT entity_id, state FROM cases WHERE trigger_document_id = %s",
        (document_id,),
    ).fetchone()
    assert case is not None
    assert case["entity_id"] == entity_id
    assert '"allowed_entity_ids": ["entity_netflix"]' in seen["user"]
    assert '"entity_id": "entity_netflix"' in seen["user"]
    call = conn.execute(
        "SELECT valid, output_json FROM agent_calls WHERE agent = 'triage'"
    ).fetchone()
    assert call["valid"] is True
    assert call["output_json"]["entity_ids"] == [entity_id]


def test_api_fails_closed_without_token(monkeypatch):
    monkeypatch.setenv("API_BEARER_TOKEN", "")
    get_settings.cache_clear()
    try:
        client = TestClient(app)
        assert client.get("/healthz").status_code == 200
        assert client.get("/events").status_code == 503
    finally:
        get_settings.cache_clear()

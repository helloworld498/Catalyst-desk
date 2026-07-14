from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from desk.agents.runner import AgentValidationError, run_agent
from desk.agents.schemas import AgentInput


def research_payload(case_id: str, document_id: str) -> str:
    return json.dumps(
        {
            "case_id": case_id,
            "claims": [
                {"text": "A claim.", "document_id": document_id, "quote_span": "quote"}
            ],
            "kpi_table": {},
            "consensus_context": "ctx",
            "unresolved_questions": [],
        }
    )


def _fake_llm(payload: str):
    def fake(
        system,
        user,
        model_id,
        max_tokens,
        thinking=False,
        *,
        cache_key=None,
        openrouter_provider=None,
    ):
        del system, user, model_id, max_tokens, thinking, cache_key, openrouter_provider
        return payload, 10, 10

    return fake


def test_markdown_fenced_json_is_tolerated(conn, monkeypatch):
    """Live models wrap JSON in ```json fences despite instructions —
    the first real Haiku calls all failed on this before the stripper."""
    fenced = (
        "```json\n"
        + json.dumps(
            {
                "material": False,
                "entity_ids": [],
                "category": "earnings",
                "attribution": "unknown",
                "summary": "Routine.",
                "materiality_rationale": "Nothing new.",
                "suggested_questions": [],
            }
        )
        + "\n```"
    )

    monkeypatch.setattr("desk.agents.runner.call_openrouter", _fake_llm(fenced))
    output, call_id = run_agent("triage", None, AgentInput(EVIDENCE=""))
    assert output.material is False
    assert call_id
    call = conn.execute(
        "SELECT model_id, prompt_text FROM agent_calls WHERE id = %s", (call_id,)
    ).fetchone()
    assert call["model_id"] == "deepseek/deepseek-v4-flash"
    assert call["prompt_text"].endswith("Return JSON only.")


def test_citation_outside_evidence_set_rejected(conn, monkeypatch):
    monkeypatch.setattr(
        "desk.agents.runner.call_anthropic",
        _fake_llm(research_payload("case_x", "doc_outside")),
    )
    with pytest.raises(AgentValidationError) as err:
        run_agent(
            "research", None, AgentInput(EVIDENCE=""),
            allowed_document_ids={"doc_inside"},
        )
    assert "not in the evidence supplied" in str(err.value)

    # Both attempts were logged as invalid guardrail rejections.
    calls = conn.execute(
        "SELECT valid, error FROM agent_calls WHERE agent = 'research'"
    ).fetchall()
    assert len(calls) == 2
    assert all(not row["valid"] for row in calls)


def test_case_id_echo_mismatch_rejected(conn, monkeypatch):
    conn.execute(
        "INSERT INTO cases (id, category, state) VALUES ('case_echo', 'earnings', 'RESEARCHING')"
    )
    conn.commit()

    monkeypatch.setattr(
        "desk.agents.runner.call_anthropic",
        _fake_llm(research_payload("case_WRONG", "doc_e")),
    )
    with pytest.raises(AgentValidationError) as err:
        run_agent(
            "research", "case_echo", AgentInput(EVIDENCE=""),
            allowed_document_ids={"doc_e"},
        )
    assert "case_id mismatch" in str(err.value)


def test_too_soon_deadline_rejected(conn, monkeypatch):
    soon = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    payload = json.dumps(
        {
            "contract": {
                "question": "Q?",
                "resolution_criteria": "C",
                "resolution_source": "S",
                "deadline": soon,
            },
            "probability": 0.6,
            "abstained": False,
            "scenarios": {},
            "evidence_document_ids": [],
        }
    )
    monkeypatch.setattr("desk.agents.runner.call_anthropic", _fake_llm(payload))
    with pytest.raises(AgentValidationError) as err:
        run_agent(
            "forecast", None, AgentInput(EVIDENCE=""),
            min_deadline=datetime.now(UTC) + timedelta(hours=24),
        )
    assert "insufficient review time" in str(err.value)

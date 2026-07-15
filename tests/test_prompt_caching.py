"""Prompt caching boundary: stable system vs per-call user payload."""

from __future__ import annotations

from types import SimpleNamespace

from desk.agents import runner
from desk.agents.runner import _request_params, call_openrouter, render_prompt
from desk.agents.schemas import AgentInput, CaseTrigger, CounterThesis, ForecastOutput


def test_render_prompt_splits_stable_system_from_variable_user():
    evidence = "[document_id=doc1]\nRevenue rose 20 percent."
    rendered = render_prompt(
        "triage",
        AgentInput(EVIDENCE=evidence, category="earnings"),
        CaseTrigger,
    )
    assert "triage analyst" in rendered.system
    assert '"material"' in rendered.system or "material" in rendered.system
    assert "Schema:" in rendered.system
    assert evidence not in rendered.system
    assert "Input:" in rendered.user
    assert evidence in rendered.user
    assert "EVIDENCE:" in rendered.user
    # Provider call sites append a trailing "Return JSON only." to the user
    # message; that suffix is not part of the rendered prompt parts.
    assert not rendered.user.endswith("Return JSON only.")


def test_render_prompt_keeps_case_fields_out_of_system():
    rendered = render_prompt(
        "forecast",
        AgentInput(
            case_id="case_1",
            EVIDENCE="secret evidence body",
            calibration_feedback={"n": 3},
        ),
        ForecastOutput,
    )
    assert "OUTSIDE VIEW" in rendered.system
    assert "secret evidence body" not in rendered.system
    assert "case_1" not in rendered.system
    assert "calibration_feedback" in rendered.user
    assert "secret evidence body" in rendered.user


def test_anthropic_request_avoids_low_hit_cache_write_premium():
    params = _request_params(
        system="STABLE ROLE AND SCHEMA",
        user="Input:\n{}\n\nEVIDENCE:\nunique filing text",
        model_id="claude-sonnet-5",
        max_tokens=8192,
        thinking=True,
    )
    assert "cache_control" not in params
    assert params["system"] == "STABLE ROLE AND SCHEMA"
    user_content = params["messages"][0]["content"]
    assert "unique filing text" in user_content
    assert "cache_control" not in params["messages"][0]
    assert params["thinking"] == {"type": "adaptive"}


def test_challenge_system_is_stable_across_different_evidence():
    a = render_prompt("challenge", AgentInput(EVIDENCE="doc A"), CounterThesis)
    b = render_prompt("challenge", AgentInput(EVIDENCE="doc B"), CounterThesis)
    assert a.system == b.system
    assert a.user != b.user


def test_openrouter_tiers_pin_cache_capable_providers():
    from desk.agents.runner import load_agent_tier

    tier = load_agent_tier("triage")
    assert tier["model"] == "deepseek/deepseek-v4-flash"
    assert tier["openrouter_provider"] == {
        "order": ["baidu", "gmicloud", "fireworks", "deepseek"],
        "allow_fallbacks": False,
    }
    assert load_agent_tier("challenge")["openrouter_provider"] == {
        "only": ["xai"],
        "allow_fallbacks": False,
    }


def test_openrouter_uses_documented_sticky_cache_routing(monkeypatch):
    captured = {}

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "choices": [{"message": {"content": '{"material": false}'}}],
                "usage": {
                    "prompt_tokens": 12,
                    "completion_tokens": 4,
                    "cost": 0.00042,
                },
            }

    def fake_post(url, *, headers, json, timeout):
        captured.update(url=url, headers=headers, body=json, timeout=timeout)
        return Response()

    monkeypatch.setattr(
        runner, "get_settings", lambda: SimpleNamespace(openrouter_key="test-key")
    )
    monkeypatch.setattr(runner.httpx, "post", fake_post)

    # Challenge-style: only + session_id keeps xAI sticky cache affinity.
    text, input_tokens, output_tokens, cost_usd = call_openrouter(
        "stable system",
        "variable evidence",
        "x-ai/grok-4.5",
        8192,
        cache_key="desk-challenge-model-hash",
        openrouter_provider={"only": ["xai"], "allow_fallbacks": False},
    )

    assert text == '{"material": false}'
    assert (input_tokens, output_tokens) == (12, 4)
    assert cost_usd == 0.00042
    assert captured["body"]["session_id"] == "desk-challenge-model-hash"
    assert "prompt_cache_key" not in captured["body"]
    assert captured["body"]["provider"]["only"] == ["xai"]
    assert captured["body"]["response_format"] == {"type": "json_object"}
    assert "x-session-id" not in captured["headers"]
    assert "x-grok-conv-id" not in captured["headers"]

    # Triage-style: explicit order disables sticky session_id (failover wins).
    captured.clear()
    call_openrouter(
        "stable system",
        "variable evidence",
        "deepseek/deepseek-v4-flash",
        2048,
        cache_key="desk-triage-model-hash",
        openrouter_provider={
            "order": ["baidu", "gmicloud", "fireworks", "deepseek"],
            "allow_fallbacks": False,
        },
    )
    assert "session_id" not in captured["body"]
    assert captured["body"]["provider"]["order"] == [
        "baidu",
        "gmicloud",
        "fireworks",
        "deepseek",
    ]

from __future__ import annotations

import contextlib
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import anthropic
import yaml
from pydantic import BaseModel, ValidationError

from config.settings import get_settings
from desk.agents.schemas import (
    AgentInput,
    CaseTrigger,
    CounterThesis,
    EvidencePack,
    ForecastOutput,
    document_ids_in_model,
    verify_quote_spans,
)
from desk.db.json import jsonb
from desk.db.pool import connection
from desk.ids import new_id
from desk.ledger.hashing import sha256_hex

ROOT = Path(__file__).resolve().parents[2]
PROMPT_DIR = ROOT / "desk" / "agents" / "prompts"
MODELS_PATH = ROOT / "config" / "models.yaml"

OUTPUT_MODELS: dict[str, type[BaseModel]] = {
    "triage": CaseTrigger,
    "research": EvidencePack,
    "forecast": ForecastOutput,
    "challenge": CounterThesis,
}


class AgentValidationError(ValueError):
    pass


def run_agent(
    agent: str,
    case_id: str | None,
    input_obj: BaseModel,
    *,
    as_of: datetime | None = None,
    allowed_document_ids: set[str] | None = None,
    min_deadline: datetime | None = None,
) -> tuple[BaseModel, str]:
    if agent not in OUTPUT_MODELS:
        raise ValueError(f"unknown agent: {agent}")
    output_model = OUTPUT_MODELS[agent]
    tier = load_agent_tier(agent)
    prompt = render_prompt(agent, input_obj, output_model)
    retry_error: str | None = None

    for _attempt in range(2):
        attempt_prompt = prompt
        if retry_error is not None:
            attempt_prompt = prompt + "\n\nValidation errors from prior attempt:\n" + retry_error
        output, error, call_id = _invoke_validate_log(
            agent=agent,
            case_id=case_id,
            input_obj=input_obj,
            output_model=output_model,
            prompt_text=attempt_prompt,
            model_id=tier["model"],
            max_tokens=int(tier["max_tokens"]),
            use_batch=bool(tier.get("batch", False)),
            thinking=bool(tier.get("thinking", False)),
            as_of=as_of,
            allowed_document_ids=allowed_document_ids,
            min_deadline=min_deadline,
        )
        if output is not None:
            if case_id is not None:
                with connection() as conn, conn.transaction():
                    conn.execute(
                        """
                            INSERT INTO case_events (id, case_id, event_type, actor, payload)
                            VALUES (%s, %s, 'agent_output', %s, %s)
                            """,
                        (new_id(), case_id, agent, jsonb(output.model_dump(mode="json"))),
                    )
            return output, call_id
        retry_error = error

    raise AgentValidationError(retry_error or "agent validation failed")


def run_agent_from_payload(payload: dict[str, Any]) -> tuple[BaseModel, str]:
    agent = payload["agent"]
    case_id = payload.get("case_id")
    input_obj = AgentInput.model_validate(payload.get("input", {}))
    return run_agent(agent, case_id, input_obj)


def load_agent_tier(agent: str) -> dict[str, Any]:
    config = yaml.safe_load(MODELS_PATH.read_text(encoding="utf-8"))
    tier_name = config["agent_tiers"][agent]
    return dict(config["tiers"][tier_name])


def render_prompt(agent: str, input_obj: BaseModel, output_model: type[BaseModel]) -> str:
    template = (PROMPT_DIR / f"{agent}.md").read_text(encoding="utf-8")
    input_json = input_obj.model_dump(mode="json")
    format_vars = dict(input_json)
    format_vars["input_json"] = json.dumps(input_json, sort_keys=True)
    format_vars["EVIDENCE"] = input_json.get("EVIDENCE", "")
    format_vars["schema"] = json.dumps(output_model.model_json_schema(), sort_keys=True)
    return template.format(**format_vars)


def _invoke_validate_log(
    *,
    agent: str,
    case_id: str | None,
    input_obj: BaseModel,
    output_model: type[BaseModel],
    prompt_text: str,
    model_id: str,
    max_tokens: int,
    use_batch: bool = False,
    thinking: bool = False,
    as_of: datetime | None = None,
    allowed_document_ids: set[str] | None = None,
    min_deadline: datetime | None = None,
) -> tuple[BaseModel | None, str | None, str]:
    started = time.monotonic()
    text: str | None = None
    output_json: dict[str, Any] | None = None
    error: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None

    try:
        call = call_anthropic_batch if use_batch else call_anthropic
        text, input_tokens, output_tokens = call(
            prompt_text, model_id, max_tokens, thinking=thinking
        )
        output = output_model.model_validate_json(strip_code_fences(text))
        referential_checks(
            output,
            as_of=as_of,
            allowed_document_ids=allowed_document_ids,
            expected_case_id=case_id,
        )
        if (
            min_deadline is not None
            and isinstance(output, ForecastOutput)
            and not output.abstained
            and output.contract.deadline < min_deadline
        ):
            raise ValueError(
                f"contract deadline {output.contract.deadline.isoformat()} leaves "
                f"insufficient review time; must be at or after {min_deadline.isoformat()}"
            )
        output_json = output.model_dump(mode="json")
        valid = True
    except (ValidationError, ValueError, json.JSONDecodeError, anthropic.APIError) as exc:
        output = None
        valid = False
        error = str(exc)
        if text is not None:
            try:
                output_json = json.loads(text)
            except json.JSONDecodeError:
                output_json = None

    latency_ms = int((time.monotonic() - started) * 1000)
    call_id = new_id()
    with connection() as conn, conn.transaction():
        conn.execute(
            """
                INSERT INTO agent_calls (
                  id, case_id, agent, model_id, prompt_sha256, prompt_text,
                  input_json, output_json, valid, error, input_tokens,
                  output_tokens, latency_ms
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
            (
                call_id,
                case_id,
                agent,
                model_id,
                sha256_hex(prompt_text.encode("utf-8")),
                prompt_text,
                jsonb(input_obj.model_dump(mode="json")),
                jsonb(output_json) if output_json is not None else None,
                valid,
                error,
                input_tokens,
                output_tokens,
                latency_ms,
            ),
        )
    return output, error, call_id


def _request_params(
    prompt_text: str,
    model_id: str,
    max_tokens: int,
    thinking: bool,
) -> dict[str, Any]:
    # No sampling params: temperature/top_p/top_k are rejected (400) on
    # current Claude models (Opus 4.8 / Sonnet 5 / Haiku 4.5 family).
    # thinking uses the adaptive form; the old budget_tokens form also 400s.
    # Opus models run without thinking unless it is set explicitly.
    params: dict[str, Any] = {
        "model": model_id,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": prompt_text + "\n\nReturn JSON only."}],
    }
    if thinking:
        params["thinking"] = {"type": "adaptive"}
    return params


def strip_code_fences(text: str) -> str:
    """Models often wrap JSON in markdown fences despite instructions;
    tolerate ```json ... ``` (and bare ```) before schema validation."""
    stripped = text.strip()
    if stripped.startswith("```"):
        first_newline = stripped.find("\n")
        if first_newline != -1:
            stripped = stripped[first_newline + 1 :]
        stripped = stripped.rstrip()
        if stripped.endswith("```"):
            stripped = stripped[:-3]
    return stripped.strip()


def _extract_text(message: Any) -> tuple[str, int | None, int | None]:
    text_parts = [
        block.text for block in message.content if getattr(block, "type", None) == "text"
    ]
    usage = getattr(message, "usage", None)
    return (
        "".join(text_parts).strip(),
        getattr(usage, "input_tokens", None),
        getattr(usage, "output_tokens", None),
    )


def call_anthropic(
    prompt_text: str,
    model_id: str,
    max_tokens: int,
    thinking: bool = False,
) -> tuple[str, int | None, int | None]:
    settings = get_settings()
    client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
    response = client.messages.create(
        **_request_params(prompt_text, model_id, max_tokens, thinking)
    )
    return _extract_text(response)


BATCH_POLL_INTERVAL_S = 15
BATCH_TIMEOUT_S = 3600


def call_anthropic_batch(
    prompt_text: str,
    model_id: str,
    max_tokens: int,
    thinking: bool = False,
) -> tuple[str, int | None, int | None]:
    """Same call via the Message Batches API: 50% cheaper, minutes of latency.

    All agent work here is EOD and non-interactive, so trading latency for
    a flat 50% token discount is free money. Enable per tier with
    `batch: true` in config/models.yaml.
    """
    settings = get_settings()
    client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
    batch = client.messages.batches.create(
        requests=[
            {
                "custom_id": "call",
                "params": _request_params(prompt_text, model_id, max_tokens, thinking),
            }
        ]
    )
    deadline = time.monotonic() + BATCH_TIMEOUT_S
    while True:
        batch = client.messages.batches.retrieve(batch.id)
        if batch.processing_status == "ended":
            break
        if time.monotonic() > deadline:
            with contextlib.suppress(anthropic.APIError):
                client.messages.batches.cancel(batch.id)
            raise TimeoutError(f"batch did not complete in {BATCH_TIMEOUT_S}s: {batch.id}")
        time.sleep(BATCH_POLL_INTERVAL_S)

    for result in client.messages.batches.results(batch.id):
        if result.result.type != "succeeded":
            raise RuntimeError(f"batch request {result.result.type}: {batch.id}")
        return _extract_text(result.result.message)
    raise RuntimeError(f"batch returned no results: {batch.id}")


def referential_checks(
    output: BaseModel,
    *,
    as_of: datetime | None = None,
    allowed_document_ids: set[str] | None = None,
    expected_case_id: str | None = None,
) -> None:
    doc_ids = document_ids_in_model(output)

    # Cited documents must come from the evidence set this agent was given,
    # not merely exist somewhere in the ledger.
    if allowed_document_ids is not None:
        outside = doc_ids - set(allowed_document_ids)
        if outside:
            raise ValueError(
                "cited document_ids are not in the evidence supplied to this call: "
                + ", ".join(sorted(outside))
            )

    # The model must not relabel which case it is working (echo check).
    echoed = getattr(output, "case_id", None)
    if expected_case_id is not None and echoed is not None and echoed != expected_case_id:
        raise ValueError(f"case_id mismatch: expected {expected_case_id}, got {echoed}")

    documents: dict[str, str] = {}
    with connection() as conn:
        if as_of is None:
            as_of = conn.execute("SELECT now() AS now").fetchone()["now"]
        for document_id in doc_ids:
            row = conn.execute(
                "SELECT parsed_text FROM documents WHERE id = %s AND knowledge_time <= %s",
                (document_id, as_of),
            ).fetchone()
            if row is None:
                raise ValueError(f"document_id does not exist as of {as_of}: {document_id}")
            documents[document_id] = row["parsed_text"] or ""

        if isinstance(output, CaseTrigger):
            for entity_id in output.entity_ids:
                row = conn.execute(
                    "SELECT id FROM entities WHERE id = %s AND knowledge_time <= %s",
                    (entity_id, as_of),
                ).fetchone()
                if row is None:
                    raise ValueError(f"entity_id does not exist: {entity_id}")

    verify_quote_spans(output, documents)

from __future__ import annotations

import contextlib
import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anthropic
import httpx
import yaml
from pydantic import BaseModel, ValidationError

from config.settings import get_settings
from desk.agents.schemas import (
    AgentInput,
    CaseTrigger,
    CounterThesis,
    DislocationAssessment,
    EvidencePack,
    ForecastOutput,
    document_ids_in_model,
    verify_quote_spans,
)
from desk.db.json import jsonb
from desk.db.pool import connection
from desk.ids import new_id
from desk.ledger.documents import document_text_for_agents
from desk.ledger.hashing import sha256_hex

ROOT = Path(__file__).resolve().parents[2]
PROMPT_DIR = ROOT / "desk" / "agents" / "prompts"
MODELS_PATH = ROOT / "config" / "models.yaml"
WIRE_JSON_SUFFIX = "\n\nReturn JSON only."
AGENT_POLICY_VERSION = "agent-runtime-v1"

# Marker that separates the stable task prompt (role/rules/schema) from the
# per-call payload (input_json + EVIDENCE). Must appear verbatim in every
# prompt markdown file under desk/agents/prompts/.
_VARIABLE_MARKER = "Input:\n{input_json}"

OUTPUT_MODELS: dict[str, type[BaseModel]] = {
    "triage": CaseTrigger,
    "research": EvidencePack,
    "forecast": ForecastOutput,
    "challenge": CounterThesis,
    "dislocation": DislocationAssessment,
}

LLMResult = (
    tuple[str, int | None, int | None]
    | tuple[str, int | None, int | None, float | None]
)


class AgentValidationError(ValueError):
    pass


@dataclass(frozen=True)
class RenderedPrompt:
    """Stable system prefix (cacheable) + variable user suffix (never cached)."""

    system: str
    user: str

    def combined(self) -> str:
        return f"{self.system}\n\n{self.user}"


def run_agent(
    agent: str,
    case_id: str | None,
    input_obj: BaseModel,
    *,
    as_of: datetime | None = None,
    allowed_document_ids: set[str] | None = None,
    min_deadline: datetime | None = None,
    force_entity_ids: list[str] | None = None,
) -> tuple[BaseModel, str]:
    if agent not in OUTPUT_MODELS:
        raise ValueError(f"unknown agent: {agent}")
    output_model = OUTPUT_MODELS[agent]
    tier = load_agent_tier(agent)
    prompt = render_prompt(agent, input_obj, output_model)
    retry_error: str | None = None

    for _attempt in range(2):
        # Retries append only to the user message so the cached system prefix
        # stays byte-identical across attempts.
        attempt_user = prompt.user
        if retry_error is not None:
            attempt_user = (
                prompt.user + "\n\nValidation errors from prior attempt:\n" + retry_error
            )
        output, error, call_id = _invoke_validate_log(
            agent=agent,
            case_id=case_id,
            input_obj=input_obj,
            output_model=output_model,
            system=prompt.system,
            user=attempt_user,
            model_id=tier["model"],
            max_tokens=int(tier["max_tokens"]),
            use_batch=bool(tier.get("batch", False)),
            thinking=bool(tier.get("thinking", False)),
            provider=str(tier.get("provider", "anthropic")),
            openrouter_provider=tier.get("openrouter_provider"),
            as_of=as_of,
            allowed_document_ids=allowed_document_ids,
            min_deadline=min_deadline,
            force_entity_ids=force_entity_ids,
        )
        if output is not None:
            if case_id is not None:
                with connection() as conn, conn.transaction():
                    event_time = as_of or conn.execute(
                        "SELECT now() AS now"
                    ).fetchone()["now"]
                    conn.execute(
                        """
                            INSERT INTO case_events (
                              id, case_id, event_type, actor, payload, event_time
                            ) VALUES (%s, %s, 'agent_output', %s, %s, %s)
                            """,
                        (
                            new_id(),
                            case_id,
                            agent,
                            jsonb(output.model_dump(mode="json")),
                            event_time,
                        ),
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


def render_prompt(
    agent: str, input_obj: BaseModel, output_model: type[BaseModel]
) -> RenderedPrompt:
    """Split each agent markdown into a cacheable system prefix and a variable user suffix.

    Cached: ROLE / METHOD / RULES / OUTPUT schema (stable per agent).
    Not cached: per-call input_json + EVIDENCE (+ validation retry text).
    """
    template = (PROMPT_DIR / f"{agent}.md").read_text(encoding="utf-8")
    if _VARIABLE_MARKER not in template:
        raise ValueError(
            f"prompt {agent}.md missing variable marker {_VARIABLE_MARKER!r}; "
            "refusing to guess a cache boundary"
        )
    system_tmpl, _rest = template.split(_VARIABLE_MARKER, 1)
    schema = json.dumps(output_model.model_json_schema(), sort_keys=True)
    system = system_tmpl.format(schema=schema).strip()

    input_json = input_obj.model_dump(mode="json")
    # Drop EVIDENCE from the JSON blob — it is attached as its own block so
    # the model sees one copy, matching the previous prompt layout.
    payload = {k: v for k, v in input_json.items() if k != "EVIDENCE"}
    evidence = input_json.get("EVIDENCE", "") or ""
    user = (
        "Input:\n"
        + json.dumps(payload, sort_keys=True)
        + "\n\nEVIDENCE:\n"
        + evidence
    )
    return RenderedPrompt(system=system, user=user)


def _invoke_validate_log(
    *,
    agent: str,
    case_id: str | None,
    input_obj: BaseModel,
    output_model: type[BaseModel],
    system: str,
    user: str,
    model_id: str,
    max_tokens: int,
    use_batch: bool = False,
    thinking: bool = False,
    provider: str = "anthropic",
    openrouter_provider: dict[str, Any] | None = None,
    as_of: datetime | None = None,
    allowed_document_ids: set[str] | None = None,
    min_deadline: datetime | None = None,
    force_entity_ids: list[str] | None = None,
) -> tuple[BaseModel | None, str | None, str]:
    started = time.monotonic()
    text: str | None = None
    output_json: dict[str, Any] | None = None
    error: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None
    # Include every text byte sent to the provider in the ledger hash. Roles
    # remain represented by the stable system/user split in input_json.
    prompt_text = f"{system}\n\n{user}{WIRE_JSON_SUFFIX}"
    cache_key = f"desk-{agent}-{model_id}-{sha256_hex(system.encode())[:16]}"
    with connection() as conn:
        as_of = (
            as_of or conn.execute("SELECT now() AS now").fetchone()["now"]
        ).astimezone(UTC)
    input_manifest = _base_input_manifest(input_obj, as_of)

    try:
        with connection() as conn:
            input_manifest = build_input_manifest(
                conn,
                input_obj,
                allowed_document_ids=allowed_document_ids or set(),
                as_of=as_of,
            )
        call = _resolve_llm_call(provider=provider, use_batch=use_batch)
        text, input_tokens, output_tokens, cost_usd = _unpack_llm_result(
            call(
                system,
                user,
                model_id,
                max_tokens,
                thinking=thinking,
                cache_key=cache_key,
                openrouter_provider=openrouter_provider,
            )
        )
        output = output_model.model_validate_json(strip_code_fences(text))
        # Generative proposes entity_ids; when the document already carries a
        # known desk entity, deterministic code disposes and overwrites.
        if (
            force_entity_ids is not None
            and isinstance(output, CaseTrigger)
            and output.material
        ):
            output = output.model_copy(update={"entity_ids": list(force_entity_ids)})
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
    except (
        ValidationError,
        ValueError,
        json.JSONDecodeError,
        anthropic.APIError,
        httpx.HTTPError,
        KeyError,
    ) as exc:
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
                  output_tokens, cost_usd, latency_ms, event_time,
                  prompt_version, output_schema_version, policy_version,
                  model_config_sha256, input_manifest
                ) VALUES (
                  %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                  %s, %s, %s, %s, %s, %s
                )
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
                cost_usd,
                latency_ms,
                as_of,
                sha256_hex(system.encode("utf-8")),
                sha256_hex(
                    json.dumps(output_model.model_json_schema(), sort_keys=True).encode(
                        "utf-8"
                    )
                ),
                AGENT_POLICY_VERSION,
                sha256_hex(MODELS_PATH.read_bytes()),
                jsonb(input_manifest),
            ),
        )
    return output, error, call_id


def _unpack_llm_result(result: LLMResult) -> tuple[str, int | None, int | None, float | None]:
    """Accept legacy three-field provider adapters while adding cost accounting."""
    if len(result) == 3:
        text, input_tokens, output_tokens = result
        return text, input_tokens, output_tokens, None
    return result


def build_input_manifest(
    conn,
    input_obj: BaseModel,
    *,
    allowed_document_ids: set[str],
    as_of: datetime,
) -> dict[str, Any]:
    documents: list[dict[str, Any]] = []
    for document_id in sorted(allowed_document_ids):
        row = conn.execute(
            """
            SELECT id, content_sha256, event_time, event_time_inferred,
                   knowledge_time
            FROM documents
            WHERE id = %s AND knowledge_time <= %s
            """,
            (document_id, as_of),
        ).fetchone()
        if row is None:
            continue
        if row["event_time"] > as_of:
            raise ValueError(
                f"document event_time is after agent cutoff: {document_id} "
                f"({row['event_time'].isoformat()} > {as_of.isoformat()})"
            )
        documents.append(
            {
                "id": row["id"],
                "content_sha256": row["content_sha256"],
                "event_time": row["event_time"].isoformat(),
                "event_time_inferred": row["event_time_inferred"],
                "knowledge_time": row["knowledge_time"].isoformat(),
            }
        )
    manifest = _base_input_manifest(input_obj, as_of)
    manifest["documents"] = documents
    return manifest


def _base_input_manifest(input_obj: BaseModel, as_of: datetime) -> dict[str, Any]:
    input_json = input_obj.model_dump(mode="json")
    return {
        "as_of": as_of.isoformat(),
        "input_sha256": sha256_hex(
            json.dumps(input_json, sort_keys=True, separators=(",", ":")).encode(
                "utf-8"
            )
        ),
        "documents": [],
        "source_rows": _manifest_source_rows(input_json),
    }


def _manifest_source_rows(value: Any, path: str = "$") -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if isinstance(value, dict):
        if isinstance(value.get("id"), str) and value.get("knowledge_time"):
            rows.append(
                {
                    "path": path,
                    "id": value["id"],
                    "event_time": value.get("event_time"),
                    "knowledge_time": value["knowledge_time"],
                    "value_sha256": sha256_hex(
                        json.dumps(value, sort_keys=True, separators=(",", ":")).encode(
                            "utf-8"
                        )
                    ),
                }
            )
        for key, child in value.items():
            rows.extend(_manifest_source_rows(child, f"{path}.{key}"))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            rows.extend(_manifest_source_rows(child, f"{path}[{index}]"))
    return rows


def _request_params(
    system: str,
    user: str,
    model_id: str,
    max_tokens: int,
    thinking: bool,
) -> dict[str, Any]:
    # No sampling params: temperature/top_p/top_k are rejected (400) on
    # current Claude models (Opus 4.8 / Sonnet 5 / Haiku 4.5 family).
    # thinking uses the adaptive form; the old budget_tokens form also 400s.
    # Opus models run without thinking unless it is set explicitly.
    #
    # Do not pay Anthropic's cache-write premium at current case volume. The
    # stable research prompt is below the cache minimum and forecasts rarely
    # repeat inside the five-minute TTL. OpenRouter/DeepSeek implicit caching
    # is handled separately in call_openrouter.
    params: dict[str, Any] = {
        "model": model_id,
        "max_tokens": max_tokens,
        "system": system,
        "messages": [
            {"role": "user", "content": user + WIRE_JSON_SUFFIX},
        ],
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


def _resolve_llm_call(*, provider: str, use_batch: bool):
    if provider == "openrouter":
        # OpenRouter has no Anthropic Message Batches equivalent here.
        return call_openrouter
    if provider != "anthropic":
        raise ValueError(f"unknown LLM provider: {provider}")
    return call_anthropic_batch if use_batch else call_anthropic


OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_TIMEOUT_S = 120.0


def call_openrouter(
    system: str,
    user: str,
    model_id: str,
    max_tokens: int,
    thinking: bool = False,
    *,
    cache_key: str | None = None,
    openrouter_provider: dict[str, Any] | None = None,
) -> tuple[str, int | None, int | None, float | None]:
    """OpenAI-compatible chat completions via OpenRouter (triage / challenge).

    Stable task text goes in `system`; case payload in `user`. DeepSeek and
    xAI cache matching message prefixes automatically. OpenRouter `session_id`
    provides cache affinity when sticky routing is active. Sticky routing is
    skipped when `provider.order` is set (explicit failover takes priority).
    """
    del thinking  # Anthropic-adaptive thinking is not used on this path.
    settings = get_settings()
    if not settings.openrouter_key:
        raise ValueError("OPENROUTER_KEY is not set")
    headers = {
        "Authorization": f"Bearer {settings.openrouter_key}",
        "Content-Type": "application/json",
    }
    body: dict[str, Any] = {
        "model": model_id,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user + WIRE_JSON_SUFFIX},
        ],
        "response_format": {"type": "json_object"},
    }
    if openrouter_provider:
        body["provider"] = dict(openrouter_provider)
    # OpenRouter disables sticky routing when provider.order is set; skip
    # session_id in that case so we don't pretend affinity still applies.
    if cache_key and not (openrouter_provider or {}).get("order"):
        body["session_id"] = cache_key
    response = httpx.post(
        OPENROUTER_URL,
        headers=headers,
        json=body,
        timeout=OPENROUTER_TIMEOUT_S,
    )
    response.raise_for_status()
    data = response.json()
    message = data["choices"][0]["message"]
    text = openrouter_message_text(message.get("content"))
    usage = data.get("usage") or {}
    cost = usage.get("cost")
    return (
        text,
        usage.get("prompt_tokens", usage.get("input_tokens")),
        usage.get("completion_tokens", usage.get("output_tokens")),
        float(cost) if cost is not None else None,
    )


def openrouter_message_text(content: Any) -> str:
    """Normalize OpenRouter's string or content-block response forms."""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        return "".join(
            str(block.get("text", ""))
            for block in content
            if isinstance(block, dict) and block.get("type") in {"text", "output_text"}
        ).strip()
    return ""


def call_anthropic(
    system: str,
    user: str,
    model_id: str,
    max_tokens: int,
    thinking: bool = False,
    *,
    cache_key: str | None = None,
    openrouter_provider: dict[str, Any] | None = None,
) -> tuple[str, int | None, int | None]:
    del cache_key, openrouter_provider
    settings = get_settings()
    client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
    response = client.messages.create(
        **_request_params(system, user, model_id, max_tokens, thinking)
    )
    return _extract_text(response)


BATCH_POLL_INTERVAL_S = 15
BATCH_TIMEOUT_S = 3600


def call_anthropic_batch(
    system: str,
    user: str,
    model_id: str,
    max_tokens: int,
    thinking: bool = False,
    *,
    cache_key: str | None = None,
    openrouter_provider: dict[str, Any] | None = None,
) -> tuple[str, int | None, int | None]:
    """Same call via the Message Batches API: 50% cheaper, minutes of latency.

    All agent work here is EOD and non-interactive, so trading latency for
    a flat 50% token discount is free money. Enable per tier with
    `batch: true` in config/models.yaml.
    """
    del cache_key, openrouter_provider
    settings = get_settings()
    client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
    batch = client.messages.batches.create(
        requests=[
            {
                "custom_id": "call",
                "params": _request_params(system, user, model_id, max_tokens, thinking),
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
                """
                SELECT parsed_text, raw_bytes, source_url, source_type, meta,
                       event_time
                FROM documents
                WHERE id = %s AND knowledge_time <= %s
                """,
                (document_id, as_of),
            ).fetchone()
            if row is None:
                raise ValueError(f"document_id does not exist as of {as_of}: {document_id}")
            if row["event_time"] > as_of:
                raise ValueError(
                    f"document event_time is after agent cutoff: {document_id}"
                )
            documents[document_id] = document_text_for_agents(
                raw=bytes(row["raw_bytes"]),
                parsed_text=row["parsed_text"],
                source_url=row["source_url"],
                source_type=row["source_type"],
                meta=row["meta"],
            )

        if isinstance(output, CaseTrigger):
            for entity_id in output.entity_ids:
                row = conn.execute(
                    "SELECT id FROM entities WHERE id = %s AND knowledge_time <= %s",
                    (entity_id, as_of),
                ).fetchone()
                if row is None:
                    raise ValueError(f"entity_id does not exist: {entity_id}")

    verify_quote_spans(output, documents)

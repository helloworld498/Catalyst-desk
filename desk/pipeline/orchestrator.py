"""Deterministic glue between agent outputs and the case state machine.

Per AGENTS.md: orchestration is plain Python driven by the Postgres job
queue — never an LLM. Every handler here is idempotent against the queue's
at-least-once delivery: each one checks the case's current state before
acting, so a redelivered job is a no-op instead of a duplicate.

Flow: document parsed -> triage -> (material) create case TRIGGERED ->
TRIAGED -> research (RESEARCHING) -> forecast (FORECASTED, persists the
contract + forecast rows) -> challenge (CHALLENGED -> IN_REVIEW) ->
human review via the API (ACTIVE / REJECTED).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg import Connection

from desk.agents.runner import run_agent
from desk.agents.schemas import AgentInput, CaseTrigger, CounterThesis, ForecastOutput
from desk.db.json import jsonb
from desk.db.pool import connection
from desk.ids import new_id
from desk.ledger.documents import document_text_for_agents
from desk.pipeline.queue import enqueue
from desk.pipeline.states import State, create_case, transition
from desk.scoring.calibration import category_feedback

LOG = logging.getLogger(__name__)

# Version stamped on forecast_contracts / forecasts rows written by this code.
CONTRACT_SCHEMA_VERSION = "v1"

# Document types that should open a triage pass once parsed.
TRIAGE_SOURCE_TYPES = {
    "edgar_filing",
    "market_dislocation",
    "news",
    "press_release",
    "transcript",
}
EVIDENCE_DOC_LIMIT = 3
EVIDENCE_CHARS_PER_DOC = 12000
MACRO_CONTEXT_DAYS = 180
# A contract must leave the human at least this long to review before its
# deadline; enforced at the validation seam so the model gets the error back.
MIN_REVIEW_WINDOW = timedelta(hours=24)
# Probability bounds when a challenge adjustment is applied as a revision.
REVISION_P_MIN, REVISION_P_MAX = 0.01, 0.99


def _db_now(conn: Connection) -> datetime:
    """Live handlers take as_of from the DB clock — the same authority that
    stamps knowledge_time — so a row written a moment ago can never be
    invisible to its own follow-up job due to app/DB clock skew."""
    return conn.execute("SELECT now() AS now").fetchone()["now"].astimezone(UTC)


# ---------------------------------------------------------------- triage


def maybe_enqueue_triage(document_id: str) -> str | None:
    """Enqueue a triage pass for a freshly parsed document (idempotent)."""
    with connection() as conn, conn.transaction():
        row = conn.execute(
            "SELECT entity_id, source_type, parsed_text FROM documents WHERE id = %s",
            (document_id,),
        ).fetchone()
        if row is None or row["source_type"] not in TRIAGE_SOURCE_TYPES:
            return None
        if row["parsed_text"] is None:
            return None
        existing = conn.execute(
            """
            SELECT 1 FROM jobs
            WHERE job_type = 'run_agent:triage'
              AND payload->'input'->>'document_id' = %s
            LIMIT 1
            """,
            (document_id,),
        ).fetchone()
        if existing is not None:
            return None
        return enqueue(
            "run_agent:triage",
            {"agent": "triage", "case_id": None, "input": {"document_id": document_id}},
            conn=conn,
        )


def handle_triage(payload: dict[str, Any]) -> None:
    input_data = dict(payload.get("input", {}))
    document_id = input_data.get("document_id")
    force_entity_ids: list[str] | None = None

    with connection() as conn:
        as_of = _db_now(conn)
        if document_id is not None:
            already = conn.execute(
                "SELECT 1 FROM cases WHERE trigger_document_id = %s LIMIT 1",
                (document_id,),
            ).fetchone()
            if already is not None:
                LOG.info("triage skipped, case exists document_id=%s", document_id)
                return
            row = conn.execute(
                """
                SELECT entity_id, source_type, parsed_text FROM documents
                WHERE id = %s AND knowledge_time <= %s
                """,
                (document_id, as_of),
            ).fetchone()
            if row is None:
                raise ValueError(f"document not found: {document_id}")
            if row["parsed_text"] is None:
                raise RuntimeError(f"document not parsed yet: {document_id}")
            if row["entity_id"]:
                # EDGAR/FMP/dislocation docs already know their entity. Expose
                # the ULID in the prompt and force it after the model returns
                # so tickers/CIKs cannot kill a material triage.
                input_data["entity_id"] = row["entity_id"]
                input_data["allowed_entity_ids"] = [row["entity_id"]]
                force_entity_ids = [row["entity_id"]]
            if row["source_type"] == "market_dislocation":
                open_case = conn.execute(
                    """
                    SELECT id FROM cases
                    WHERE entity_id = %s
                      AND state NOT IN ('CLOSED', 'REJECTED')
                    LIMIT 1
                    """,
                    (row["entity_id"],),
                ).fetchone()
                if open_case is not None:
                    _attach_dislocation_to_case(
                        conn,
                        case_id=open_case["id"],
                        document_id=document_id,
                        as_of=as_of,
                    )
                    LOG.info(
                        "dislocation attached case_id=%s document_id=%s",
                        open_case["id"],
                        document_id,
                    )
                    return
                input_data["category"] = "dislocation"
            input_data["EVIDENCE"] = build_document_evidence(conn, [document_id], as_of)

    output, _call_id = run_agent(
        "triage",
        None,
        AgentInput.model_validate(input_data),
        as_of=as_of,
        allowed_document_ids={document_id} if document_id is not None else set(),
        force_entity_ids=force_entity_ids,
    )
    assert isinstance(output, CaseTrigger)
    if not output.material:
        LOG.info("triage not material document_id=%s", document_id)
        return

    with connection() as conn, conn.transaction():
        for entity_id in output.entity_ids:
            case_id = create_case(
                entity_id=entity_id,
                category=output.category,
                trigger_document_id=document_id,
                conn=conn,
            )
            conn.execute(
                """
                INSERT INTO case_events (id, case_id, event_type, actor, payload)
                VALUES (%s, %s, 'agent_output', 'triage', %s)
                """,
                (new_id(), case_id, jsonb(output.model_dump(mode="json"))),
            )
            transition(case_id, State.TRIAGED, "agent:triage", conn=conn)
            enqueue("run_agent:research", {"case_id": case_id}, conn=conn)
            if output.category == "dislocation" and document_id is not None:
                enqueue(
                    "run_agent:dislocation",
                    {
                        "agent": "dislocation",
                        "case_id": case_id,
                        "document_id": document_id,
                    },
                    conn=conn,
                )
            LOG.info("case opened case_id=%s entity_id=%s", case_id, entity_id)


# ---------------------------------------------------------------- research


def handle_research(payload: dict[str, Any]) -> None:
    case_id = payload["case_id"]

    with connection() as conn:
        as_of = _db_now(conn)
        case = _case(conn, case_id)
        state = State(case["state"])
        if state not in {State.TRIAGED, State.RESEARCHING}:
            LOG.info("research skipped case_id=%s state=%s", case_id, state)
            return
        document_ids = _case_document_ids(conn, case, as_of)
        evidence = build_document_evidence(conn, document_ids, as_of)
        context = market_context(conn, case["entity_id"], as_of)

    if state == State.TRIAGED:
        transition(case_id, State.RESEARCHING, "system")

    input_obj = AgentInput.model_validate(
        {
            "case_id": case_id,
            "entity_id": case["entity_id"],
            "category": case["category"],
            "market_context": context,
            "EVIDENCE": evidence,
        }
    )
    run_agent(
        "research", case_id, input_obj,
        as_of=as_of, allowed_document_ids=set(document_ids),
    )
    enqueue("run_agent:forecast", {"case_id": case_id})


def handle_research_update(payload: dict[str, Any]) -> None:
    """Analyze newly attached evidence without rewinding the case state.

    Case states describe the original forecast workflow and are monotonic.
    Later evidence therefore creates another logged research call on the same
    case rather than transitioning ACTIVE/IN_REVIEW back to RESEARCHING.
    """
    case_id = payload["case_id"]
    document_id = payload["document_id"]
    with connection() as conn:
        as_of = _db_now(conn)
        case = _case(conn, case_id)
        state = State(case["state"])
        if state in {State.CLOSED, State.REJECTED}:
            LOG.info("research update skipped case_id=%s state=%s", case_id, state)
            return
        document_ids = _case_document_ids(conn, case, as_of)
        if document_id not in document_ids:
            document_ids.insert(0, document_id)
        evidence = build_document_evidence(conn, document_ids, as_of)
        context = market_context(conn, case["entity_id"], as_of)
        signal = conn.execute(
            """
            SELECT signal_version, trigger_reasons, direction, trading_date,
                   close, prior_close, daily_return, trailing_volatility,
                   sigma_move, benchmark_return, excess_return,
                   volume_ratio_20d, five_day_return, drawdown_20d, drawdown_60d
            FROM dislocation_signals
            WHERE document_id = %s AND knowledge_time <= %s
            ORDER BY knowledge_time DESC, id DESC
            LIMIT 1
            """,
            (document_id, as_of),
        ).fetchone()
        prior = conn.execute(
            """
            SELECT output_json FROM agent_calls
            WHERE case_id = %s AND agent = 'research' AND valid
              AND knowledge_time <= %s
            ORDER BY knowledge_time DESC, id DESC
            LIMIT 1
            """,
            (case_id, as_of),
        ).fetchone()

    run_agent(
        "dislocation",
        case_id,
        AgentInput.model_validate(
            {
                "case_id": case_id,
                "entity_id": case["entity_id"],
                "category": case["category"],
                "research_update_reason": "new_market_dislocation",
                "new_document_id": document_id,
                "dislocation_signal": _plain(dict(signal)) if signal is not None else None,
                "prior_research": prior["output_json"] if prior is not None else None,
                "market_context": context,
                "EVIDENCE": evidence,
            }
        ),
        as_of=as_of,
        allowed_document_ids=set(document_ids),
    )


def _attach_dislocation_to_case(
    conn: Connection,
    *,
    case_id: str,
    document_id: str,
    as_of: datetime,
) -> None:
    existing = conn.execute(
        """
        SELECT 1 FROM case_events
        WHERE case_id = %s
          AND event_type = 'dislocation_detected'
          AND payload->>'document_id' = %s
        LIMIT 1
        """,
        (case_id, document_id),
    ).fetchone()
    if existing is not None:
        return
    signal = conn.execute(
        """
        SELECT direction, daily_return, sigma_move, excess_return,
               volume_ratio_20d, trading_date
        FROM dislocation_signals
        WHERE document_id = %s AND knowledge_time <= %s
        ORDER BY knowledge_time DESC
        LIMIT 1
        """,
        (document_id, as_of),
    ).fetchone()
    payload: dict[str, Any] = {"document_id": document_id}
    if signal is not None:
        payload.update(_plain(dict(signal)))
    else:
        # The parse worker can win the narrow race after store_document commits
        # but before the structured signal row is inserted. Document metadata
        # carries the same deterministic headline measurements.
        document = conn.execute(
            """
            SELECT meta FROM documents
            WHERE id = %s AND knowledge_time <= %s
            """,
            (document_id, as_of),
        ).fetchone()
        if document is not None:
            meta = document["meta"] or {}
            for key in (
                "trading_date",
                "daily_return",
                "sigma_move",
                "volume_ratio_20d",
                "excess_return",
            ):
                if key in meta:
                    payload[key] = meta[key]
    conn.execute(
        """
        INSERT INTO case_events (id, case_id, event_type, actor, payload)
        VALUES (%s, %s, 'dislocation_detected', 'system:dislocation_scanner', %s)
        """,
        (new_id(), case_id, jsonb(payload)),
    )
    enqueue(
        "run_agent:dislocation",
        {
            "agent": "dislocation",
            "case_id": case_id,
            "document_id": document_id,
        },
        conn=conn,
    )


# ---------------------------------------------------------------- forecast


def handle_forecast(payload: dict[str, Any]) -> None:
    case_id = payload["case_id"]

    with connection() as conn:
        as_of = _db_now(conn)
        case = _case(conn, case_id)
        state = State(case["state"])
        if state != State.RESEARCHING:
            LOG.info("forecast skipped case_id=%s state=%s", case_id, state)
            return
        research = _latest_agent_output(conn, case_id, "research", as_of)
        document_ids = _case_document_ids(conn, case, as_of)
        evidence = build_document_evidence(conn, document_ids, as_of)
        context = market_context(conn, case["entity_id"], as_of)
        feedback = category_feedback(conn, case["category"], as_of)

    input_obj = AgentInput.model_validate(
        {
            "case_id": case_id,
            "entity_id": case["entity_id"],
            "category": case["category"],
            "research": research,
            "market_context": context,
            "calibration_feedback": feedback,
            "now_utc": as_of.isoformat(),
            "EVIDENCE": evidence,
        }
    )
    output, call_id = run_agent(
        "forecast", case_id, input_obj,
        as_of=as_of,
        allowed_document_ids=set(document_ids),
        min_deadline=as_of + MIN_REVIEW_WINDOW,
    )
    assert isinstance(output, ForecastOutput)
    auto_resolution = output.contract.auto_resolution
    resolution_criteria = (
        auto_resolution.canonical_criteria()
        if auto_resolution is not None
        else output.contract.resolution_criteria
    )
    resolution_source = (
        auto_resolution.canonical_source()
        if auto_resolution is not None
        else output.contract.resolution_source
    )

    with connection() as conn, conn.transaction():
        contract_id = new_id()
        conn.execute(
            """
            INSERT INTO forecast_contracts (
              id, case_id, question, resolution_criteria, resolution_source,
              deadline, created_from_agent_call, schema_version, auto_resolution_spec,
              event_time, policy_version
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                contract_id,
                case_id,
                output.contract.question,
                resolution_criteria,
                resolution_source,
                output.contract.deadline,
                call_id,
                CONTRACT_SCHEMA_VERSION,
                jsonb(auto_resolution.model_dump(mode="json"))
                if auto_resolution is not None
                else None,
                as_of,
                "forecast-policy-v1",
            ),
        )
        conn.execute(
            """
            INSERT INTO forecasts (
              id, contract_id, probability, abstained, abstain_reason,
              scenario_json, evidence_document_ids, agent_call_id, schema_version,
              event_time, policy_version
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                new_id(),
                contract_id,
                output.probability,
                output.abstained,
                output.abstain_reason,
                jsonb(output.scenarios) if output.scenarios else None,
                output.evidence_document_ids,
                call_id,
                CONTRACT_SCHEMA_VERSION,
                as_of,
                "forecast-policy-v1",
            ),
        )
        # Transition inside the same transaction: a redelivered job sees
        # FORECASTED at the top of this handler and becomes a no-op.
        transition(case_id, State.FORECASTED, "agent:forecast", conn=conn)
        enqueue("run_agent:challenge", {"case_id": case_id}, conn=conn)


# ---------------------------------------------------------------- challenge


def handle_challenge(payload: dict[str, Any]) -> None:
    case_id = payload["case_id"]

    with connection() as conn:
        as_of = _db_now(conn)
        case = _case(conn, case_id)
        state = State(case["state"])
        if state == State.CHALLENGED:
            # Redelivery after a crash between the two transitions below.
            transition(case_id, State.IN_REVIEW, "system")
            return
        if state != State.FORECASTED:
            LOG.info("challenge skipped case_id=%s state=%s", case_id, state)
            return
        contract = conn.execute(
            """
            SELECT id, question, resolution_criteria, resolution_source, deadline
            FROM forecast_contracts
            WHERE case_id = %s AND knowledge_time <= %s
            ORDER BY knowledge_time DESC
            LIMIT 1
            """,
            (case_id, as_of),
        ).fetchone()
        forecast = None
        if contract is not None:
            forecast = conn.execute(
                """
                SELECT id, probability, abstained, abstain_reason, evidence_document_ids
                FROM forecasts
                WHERE contract_id = %s AND knowledge_time <= %s
                ORDER BY knowledge_time DESC
                LIMIT 1
                """,
                (contract["id"], as_of),
            ).fetchone()
        research = _latest_agent_output(conn, case_id, "research", as_of)
        document_ids = _case_document_ids(conn, case, as_of)
        evidence = build_document_evidence(conn, document_ids, as_of)

    input_obj = AgentInput.model_validate(
        {
            "case_id": case_id,
            "entity_id": case["entity_id"],
            "category": case["category"],
            "contract": _plain(dict(contract)) if contract is not None else None,
            "forecast": _plain(dict(forecast)) if forecast is not None else None,
            "research": research,
            "EVIDENCE": evidence,
        }
    )
    output, call_id = run_agent(
        "challenge", case_id, input_obj,
        as_of=as_of, allowed_document_ids=set(document_ids),
    )
    assert isinstance(output, CounterThesis)

    with connection() as conn, conn.transaction():
        _maybe_revise_forecast(conn, contract, forecast, output, call_id, as_of)
        transition(case_id, State.CHALLENGED, "agent:challenge", conn=conn)
    transition(case_id, State.IN_REVIEW, "system")


def _maybe_revise_forecast(
    conn: Connection,
    contract: dict[str, Any] | None,
    base: dict[str, Any] | None,
    challenge: CounterThesis,
    call_id: str,
    event_time: datetime,
) -> None:
    """Apply a challenge's suggested adjustment as an append-only forecast
    revision. The original row (p0) is preserved; scoring picks the latest
    pre-deadline row, so the revision (p1) becomes the scored forecast once
    the human approves the case. Brier(p0) - Brier(p1) measures the value
    of the challenge."""
    delta = challenge.probability_adjustment_suggested
    if (
        contract is None
        or base is None
        or challenge.verdict == "stands"
        or not delta
        or base.get("abstained")
        or base.get("probability") is None
    ):
        return
    already = conn.execute(
        "SELECT 1 FROM forecasts WHERE contract_id = %s AND revision_of IS NOT NULL LIMIT 1",
        (contract["id"],),
    ).fetchone()
    if already is not None:
        return  # idempotent under job redelivery
    revised = min(REVISION_P_MAX, max(REVISION_P_MIN, float(base["probability"]) + delta))
    contrary_ids = [c.document_id for c in challenge.strongest_contrary_evidence]
    evidence_ids = list(dict.fromkeys(list(base["evidence_document_ids"] or []) + contrary_ids))
    conn.execute(
        """
        INSERT INTO forecasts (
          id, contract_id, probability, abstained, scenario_json,
          evidence_document_ids, agent_call_id, schema_version, revision_of,
          event_time, policy_version, supersedes_id
        ) VALUES (%s, %s, %s, false, NULL, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            new_id(),
            contract["id"],
            revised,
            evidence_ids,
            call_id,
            CONTRACT_SCHEMA_VERSION,
            base["id"],
            event_time,
            "forecast-policy-v1",
            base["id"],
        ),
    )


# ---------------------------------------------------------------- helpers


def _case(conn: Connection, case_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM cases WHERE id = %s", (case_id,)).fetchone()
    if row is None:
        raise ValueError(f"case not found: {case_id}")
    return dict(row)


def _latest_agent_output(
    conn: Connection,
    case_id: str,
    agent: str,
    as_of: datetime,
) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT output_json FROM agent_calls
        WHERE case_id = %s AND agent = %s AND valid
          AND knowledge_time <= %s
        ORDER BY knowledge_time DESC
        LIMIT 1
        """,
        (case_id, agent, as_of),
    ).fetchone()
    if row is None:
        raise ValueError(f"no valid {agent} output for case: {case_id}")
    return row["output_json"]


def _case_document_ids(
    conn: Connection,
    case: dict[str, Any],
    as_of: datetime,
) -> list[str]:
    ids: list[str] = []
    if case.get("trigger_document_id"):
        ids.append(case["trigger_document_id"])
    if case.get("entity_id"):
        rows = conn.execute(
            """
            SELECT id FROM documents
            WHERE entity_id = %s
              AND parsed_text IS NOT NULL
              AND knowledge_time <= %s
              AND event_time <= %s
            ORDER BY COALESCE(publisher_time, retrieved_time) DESC
            LIMIT %s
            """,
            (case["entity_id"], as_of, as_of, EVIDENCE_DOC_LIMIT),
        ).fetchall()
        ids.extend(row["id"] for row in rows)
    return list(dict.fromkeys(ids))


def build_document_evidence(
    conn: Connection,
    document_ids: list[str],
    as_of: datetime,
) -> str:
    blocks: list[str] = []
    for document_id in document_ids:
        row = conn.execute(
            """
            SELECT parsed_text, raw_bytes, source_url, source_type, meta
            FROM documents
            WHERE id = %s AND knowledge_time <= %s AND event_time <= %s
            """,
            (document_id, as_of, as_of),
        ).fetchone()
        if row is None or row["parsed_text"] is None:
            continue
        text = document_text_for_agents(
            raw=bytes(row["raw_bytes"]),
            parsed_text=row["parsed_text"],
            source_url=row["source_url"],
            source_type=row["source_type"],
            meta=row["meta"],
        )[:EVIDENCE_CHARS_PER_DOC]
        blocks.append(f"[document_id={document_id}]\n{text}")
    return "\n\n".join(blocks)


def market_context(
    conn: Connection,
    entity_id: str | None,
    as_of: datetime,
) -> dict[str, Any]:
    macro = macro_calendar(conn, as_of)
    if entity_id is None:
        return {"macro_calendar": macro}
    price = conn.execute(
        """
        SELECT id, trading_date, event_time, knowledge_time, close, vwap
        FROM price_snapshots
        WHERE entity_id = %s AND knowledge_time <= %s AND event_time <= %s
        ORDER BY trading_date DESC, knowledge_time DESC
        LIMIT 1
        """,
        (entity_id, as_of, as_of),
    ).fetchone()
    options = conn.execute(
        """
        SELECT id, trading_date, event_time, knowledge_time, atm_iv_30d,
               implied_move_next_earnings, put_call_oi_ratio
        FROM option_surface_snapshots
        WHERE entity_id = %s AND knowledge_time <= %s AND event_time <= %s
        ORDER BY trading_date DESC, knowledge_time DESC
        LIMIT 1
        """,
        (entity_id, as_of, as_of),
    ).fetchone()
    consensus = conn.execute(
        """
        SELECT DISTINCT ON (metric, fiscal_period)
          id, event_time, knowledge_time, metric, fiscal_period,
          mean, median, high, low, n_analysts
        FROM consensus_snapshots
        WHERE entity_id = %s AND knowledge_time <= %s AND event_time <= %s
        ORDER BY metric, fiscal_period, knowledge_time DESC
        """,
        (entity_id, as_of, as_of),
    ).fetchall()
    return {
        "price": _plain(dict(price)) if price is not None else None,
        "options": _plain(dict(options)) if options is not None else None,
        "consensus": [_plain(dict(row)) for row in consensus],
        "macro_calendar": macro,
    }


def macro_calendar(conn: Connection, as_of: datetime) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT id, event_type, event_name, event_time, knowledge_time,
               source_url, details
        FROM macro_events event
        WHERE event.knowledge_time <= %s
          AND event.event_time >= %s
          AND event.event_time < %s + make_interval(days => %s)
          AND NOT EXISTS (
            SELECT 1
            FROM macro_events correction
            WHERE correction.supersedes_id = event.id
              AND correction.knowledge_time <= %s
          )
        ORDER BY event.event_time, event.id
        """,
        (as_of, as_of, as_of, MACRO_CONTEXT_DAYS, as_of),
    ).fetchall()
    return [_plain(dict(row)) for row in rows]


def _plain(value: Any) -> Any:
    """Coerce DB row values (Decimal, date, datetime) to JSON primitives."""
    if isinstance(value, dict):
        return {key: _plain(child) for key, child in value.items()}
    if isinstance(value, list):
        return [_plain(child) for child in value]
    if isinstance(value, bool) or value is None or isinstance(value, (int, float, str)):
        return value
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if hasattr(value, "isoformat"):
        return value.isoformat()
    try:
        return float(value)
    except (TypeError, ValueError):
        return str(value)

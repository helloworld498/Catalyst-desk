from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable
from typing import Any

from desk.ingest.dislocation_scanner import scan_dislocations
from desk.ingest.edgar_poller import poll_edgar
from desk.ingest.fmp_consensus import snapshot_consensus
from desk.ingest.polygon_eod import snapshot_eod
from desk.ledger.documents import parse_document, store_document
from desk.operations.health import evaluate_health
from desk.operations.runs import run_source
from desk.pipeline.orchestrator import (
    handle_challenge,
    handle_forecast,
    handle_research,
    handle_research_update,
    handle_triage,
    maybe_enqueue_triage,
)
from desk.pipeline.queue import Job, claim, complete, fail, heartbeat, reap_stale_locks
from desk.scoring.resolution import auto_resolve_contracts, mark_resolution_due

LOG = logging.getLogger(__name__)
Handler = Callable[[dict[str, Any]], None]

AGENT_HANDLERS: dict[str, Handler] = {
    "triage": handle_triage,
    "research": handle_research,
    "forecast": handle_forecast,
    "challenge": handle_challenge,
    "dislocation": handle_research_update,
}


def handle_parse_document(payload: dict[str, Any]) -> None:
    parse_document(payload["document_id"])
    maybe_enqueue_triage(payload["document_id"])


def handle_run_agent(payload: dict[str, Any]) -> None:
    handler = AGENT_HANDLERS.get(payload.get("agent", ""))
    if handler is None:
        raise ValueError(f"unknown agent payload: {payload.get('agent')}")
    handler(payload)


def handle_ingest_document(payload: dict[str, Any]) -> None:
    raw = payload["raw"]
    raw_bytes = raw.encode("utf-8") if isinstance(raw, str) else bytes(raw)
    store_document(
        source_type=payload["source_type"],
        source_url=payload["source_url"],
        raw=raw_bytes,
        publisher_time=payload.get("publisher_time"),
        entity_id=payload.get("entity_id"),
        meta=payload.get("meta", {}),
    )


def handle_resolve_check(payload: dict[str, Any]) -> None:
    def resolve() -> dict[str, int]:
        due = mark_resolution_due()
        auto = auto_resolve_contracts()
        return {
            "marked_due": due,
            "auto_checked": auto.checked,
            "auto_resolved": auto.resolved,
            "auto_unresolved": auto.unresolved,
        }

    run_source("resolution", resolve)


def handle_snapshot_eod(payload: dict[str, Any]) -> None:
    run_source("polygon_eod", snapshot_eod)


def handle_snapshot_consensus(payload: dict[str, Any]) -> None:
    run_source("fmp_consensus", snapshot_consensus)


def handle_poll_edgar(payload: dict[str, Any]) -> None:
    run_source("edgar", poll_edgar)


def handle_scan_dislocations(payload: dict[str, Any]) -> None:
    run_source("dislocation_scanner", scan_dislocations)


def handle_check_health(payload: dict[str, Any]) -> None:
    evaluate_health()


DISPATCH: dict[str, Handler] = {
    "parse_document": handle_parse_document,
    "run_agent": handle_run_agent,
    "run_agent:triage": handle_triage,
    "run_agent:research": handle_research,
    "run_agent:research_update": handle_research_update,
    "run_agent:dislocation": handle_research_update,
    "run_agent:forecast": handle_forecast,
    "run_agent:challenge": handle_challenge,
    "ingest_document": handle_ingest_document,
    "resolve_check": handle_resolve_check,
    "snapshot_eod": handle_snapshot_eod,
    "snapshot_consensus": handle_snapshot_consensus,
    "poll_edgar": handle_poll_edgar,
    "scan_dislocations": handle_scan_dislocations,
    "check_health": handle_check_health,
}


def dispatch(job: Job) -> None:
    handler = DISPATCH.get(job.job_type)
    if handler is None:
        raise ValueError(f"unknown job_type: {job.job_type}")
    handler(job.payload)


HEARTBEAT_INTERVAL_S = 300


def dispatch_with_heartbeat(job: Job) -> None:
    """Run a job while refreshing its lock, so handlers that legitimately
    run long (batch-mode LLM calls) outlive the 15-minute stale-lock reaper."""
    stop = threading.Event()

    def beat() -> None:
        while not stop.wait(HEARTBEAT_INTERVAL_S):
            try:
                heartbeat(job.id)
            except Exception:
                LOG.exception("heartbeat failed id=%s", job.id)

    thread = threading.Thread(target=beat, name=f"heartbeat-{job.id}", daemon=True)
    thread.start()
    try:
        dispatch(job)
    finally:
        stop.set()
        thread.join(timeout=1)


def run_forever(worker_id: str | None = None) -> None:
    worker_id = worker_id or f"worker-{os.getpid()}"
    last_reap = 0.0
    while True:
        now = time.monotonic()
        if now - last_reap >= 60:
            reaped = reap_stale_locks()
            if reaped:
                LOG.warning("reaped stale locks count=%s", reaped)
            last_reap = now

        job = claim(worker_id)
        if job is None:
            time.sleep(2)
            continue
        try:
            dispatch_with_heartbeat(job)
        except Exception as exc:
            LOG.exception("job failed id=%s type=%s", job.id, job.job_type)
            fail(job.id, str(exc))
        else:
            complete(job.id)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    run_forever()


if __name__ == "__main__":
    main()

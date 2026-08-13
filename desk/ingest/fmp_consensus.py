from __future__ import annotations

import json
import logging
from datetime import UTC, date, datetime
from typing import Any

import httpx

from config.settings import get_settings
from desk.db.json import jsonb
from desk.db.pool import connection
from desk.ids import new_id
from desk.ledger.documents import store_document
from desk.operations.runs import run_source
from desk.pipeline.queue import enqueue

LOG = logging.getLogger(__name__)
# FMP's "stable" API — the legacy /api/v3/ paths 403 for new accounts.
BASE_URL = "https://financialmodelingprep.com/stable"


def utcnow() -> datetime:
    return datetime.now(UTC)


def snapshot_consensus(as_of_date: date | None = None) -> None:
    settings = get_settings()
    if not settings.fmp_api_key:
        raise RuntimeError("FMP_API_KEY is required")
    as_of_date = as_of_date or utcnow().date()
    event_time = utcnow()

    with httpx.Client(timeout=60) as client, connection() as conn:
        universe = load_universe(conn, utcnow())
        for entity_id, ticker in universe:
            # Per-symbol /earnings carries the next scheduled date AND the
            # consensus EPS/revenue estimates for it — the global calendar
            # endpoint is unreliable and /analyst-estimates is plan-gated.
            earnings = fmp_get(
                client, "/earnings", settings.fmp_api_key, {"symbol": ticker}
            ) or []
            price_target = fmp_get(
                client,
                "/price-target-consensus",
                settings.fmp_api_key,
                {"symbol": ticker},
            )
            calendar = upcoming_calendar(earnings, as_of_date)
            write_earnings_rows(
                conn, entity_id, as_of_date, calendar, event_time=event_time
            )
            write_price_target_row(
                conn, entity_id, as_of_date, price_target, event_time=event_time
            )
            enqueue_if_earnings_changed(conn, entity_id, ticker, calendar)


def load_universe(conn, as_of: datetime) -> list[tuple[str, str]]:
    rows = conn.execute(
        """
        SELECT id, primary_ticker
        FROM entities
        WHERE valid_from <= %s
          AND (valid_to IS NULL OR valid_to > %s)
          AND knowledge_time <= %s
        ORDER BY primary_ticker
        """,
        (as_of, as_of, as_of),
    ).fetchall()
    return [(row["id"], row["primary_ticker"]) for row in rows]


def fmp_get(client: httpx.Client, path: str, api_key: str, params: dict[str, Any]) -> Any:
    """GET an FMP endpoint. Plan-gated endpoints (401/402/403) degrade to
    None with a warning instead of failing the whole snapshot — and errors
    never log the URL, which would leak the API key into logs."""
    merged = dict(params)
    merged["apikey"] = api_key
    response = client.get(BASE_URL + path, params=merged)
    if response.status_code in (401, 402, 403, 404):
        LOG.warning("fmp %s unavailable on this plan (HTTP %s)", path, response.status_code)
        return None
    if response.is_error:
        raise RuntimeError(f"fmp {path} failed: HTTP {response.status_code}")
    return response.json()


def upcoming_calendar(earnings: list[dict], as_of_date: date) -> list[dict]:
    """Future scheduled earnings rows (date >= as_of), soonest first."""
    future = [
        row for row in earnings
        if str(row.get("date", "")) >= as_of_date.isoformat()
    ]
    return sorted(future, key=lambda row: str(row.get("date", "")))


def write_earnings_rows(
    conn,
    entity_id: str,
    as_of_date: date,
    calendar: list[dict],
    *,
    event_time: datetime | None = None,
) -> None:
    """One eps_next_q + revenue_next_q snapshot from the nearest scheduled
    report (mean = FMP's consensus estimate for it). The full upcoming
    calendar rides along in raw for the implied-move calculation and the
    earnings-date-change trigger."""
    if not calendar:
        return
    event_time = event_time or utcnow()
    upcoming = calendar[0]
    raw = {"earnings_calendar": calendar, "source_row": upcoming}
    metric_map = {
        "epsEstimated": "eps_next_q",
        "revenueEstimated": "revenue_next_q",
    }
    with conn.transaction():
        for source_key, metric in metric_map.items():
            conn.execute(
                """
                INSERT INTO consensus_snapshots (
                  id, entity_id, as_of_date, event_time, metric, fiscal_period,
                  mean, raw
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    new_id(),
                    entity_id,
                    as_of_date,
                    event_time,
                    metric,
                    str(upcoming.get("date") or ""),
                    upcoming.get(source_key),
                    jsonb(raw),
                ),
            )


def write_price_target_row(
    conn,
    entity_id: str,
    as_of_date: date,
    payload: Any,
    *,
    event_time: datetime | None = None,
) -> None:
    if isinstance(payload, list) and payload:
        row = payload[0]
    elif isinstance(payload, dict):
        row = payload
    else:
        row = {}
    if not row:
        return
    event_time = event_time or utcnow()
    with conn.transaction():
        conn.execute(
            """
            INSERT INTO consensus_snapshots (
              id, entity_id, as_of_date, event_time, metric, mean, high, low,
              source, raw
            ) VALUES (%s, %s, %s, %s, 'price_target', %s, %s, %s, 'fmp', %s)
            """,
            (
                new_id(),
                entity_id,
                as_of_date,
                event_time,
                row.get("targetConsensus") or row.get("targetMean"),
                row.get("targetHigh"),
                row.get("targetLow"),
                jsonb(row),
            ),
        )


def enqueue_if_earnings_changed(conn, entity_id: str, ticker: str, current: list[dict]) -> None:
    current_dates = sorted(str(row.get("date")) for row in current if row.get("date"))
    if not current_dates:
        return
    previous = conn.execute(
        """
        SELECT raw->'earnings_calendar' AS earnings_calendar
        FROM consensus_snapshots
        WHERE entity_id = %s AND metric = 'eps_next_q'
        ORDER BY knowledge_time DESC
        OFFSET 1 LIMIT 1
        """,
        (entity_id,),
    ).fetchone()
    previous_dates: list[str] = []
    if previous and previous["earnings_calendar"]:
        previous_dates = sorted(
            str(row.get("date")) for row in previous["earnings_calendar"] if row.get("date")
        )
    if previous_dates and previous_dates != current_dates:
        # Evidence discipline: the trigger data becomes a stored document
        # BEFORE any agent may read or cite it — never inline prompt text.
        payload = json.dumps(
            {
                "reason": "earnings_date_changed",
                "ticker": ticker,
                "previous_dates": previous_dates,
                "current_dates": current_dates,
                "calendar": current,
            },
            sort_keys=True,
            default=str,
            indent=2,
        ).encode("utf-8")
        document_id = store_document(
            source_type="vendor_note",
            source_url=f"fmp://earning_calendar/{ticker}",
            raw=payload,
            publisher_time=None,
            entity_id=entity_id,
            meta={"content_type": "application/json", "reason": "earnings_date_changed"},
        )
        enqueue(
            "run_agent:triage",
            {
                "agent": "triage",
                "case_id": None,
                "input": {
                    "ticker": ticker,
                    "entity_id": entity_id,
                    "reason": "earnings_date_changed",
                    "document_id": document_id,
                },
            },
            conn=conn,
        )


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    # httpx logs full request URLs at INFO — including the apikey param.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    run_source("fmp_consensus", snapshot_consensus)


if __name__ == "__main__":
    main()

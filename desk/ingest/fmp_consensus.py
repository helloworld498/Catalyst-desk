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
from desk.pipeline.queue import enqueue

LOG = logging.getLogger(__name__)
BASE_URL = "https://financialmodelingprep.com"


def utcnow() -> datetime:
    return datetime.now(UTC)


def snapshot_consensus(as_of_date: date | None = None) -> None:
    settings = get_settings()
    if not settings.fmp_api_key:
        raise RuntimeError("FMP_API_KEY is required")
    as_of_date = as_of_date or utcnow().date()

    with httpx.Client(timeout=60) as client, connection() as conn:
        universe = load_universe(conn, utcnow())
        earnings_calendar = fmp_get(
            client,
            "/api/v3/earning_calendar",
            settings.fmp_api_key,
            {
                "from": as_of_date.isoformat(),
                "to": as_of_date.replace(year=as_of_date.year + 1).isoformat(),
            },
        )
        earnings_by_symbol = group_earnings(earnings_calendar, {ticker for _, ticker in universe})
        for entity_id, ticker in universe:
            estimates = fmp_get(
                client,
                f"/api/v3/analyst-estimates/{ticker}",
                settings.fmp_api_key,
                {"period": "quarter", "limit": 4},
            )
            price_target = fmp_get(
                client,
                "/api/v4/price-target-consensus",
                settings.fmp_api_key,
                {"symbol": ticker},
            )
            write_estimate_rows(
                conn,
                entity_id,
                as_of_date,
                estimates,
                earnings_by_symbol.get(ticker, []),
            )
            write_price_target_row(conn, entity_id, as_of_date, price_target)
            enqueue_if_earnings_changed(conn, entity_id, ticker, earnings_by_symbol.get(ticker, []))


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
    merged = dict(params)
    merged["apikey"] = api_key
    response = client.get(BASE_URL + path, params=merged)
    response.raise_for_status()
    return response.json()


def group_earnings(payload: list[dict], tickers: set[str]) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {}
    for row in payload:
        symbol = str(row.get("symbol", "")).upper()
        if symbol in tickers:
            grouped.setdefault(symbol, []).append(row)
    return grouped


def write_estimate_rows(
    conn,
    entity_id: str,
    as_of_date: date,
    estimates: list[dict],
    earnings_calendar: list[dict],
) -> None:
    with conn.transaction():
        for row in estimates[:4]:
            fiscal_period = row.get("date") or row.get("period")
            raw = dict(row)
            raw["earnings_calendar"] = earnings_calendar
            metric_map = {
                "epsAvg": "eps_next_q",
                "revenueAvg": "revenue_next_q",
            }
            for source_key, metric in metric_map.items():
                conn.execute(
                    """
                    INSERT INTO consensus_snapshots (
                      id, entity_id, as_of_date, metric, fiscal_period,
                      mean, high, low, n_analysts, raw
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        new_id(),
                        entity_id,
                        as_of_date,
                        metric,
                        fiscal_period,
                        row.get(source_key),
                        row.get(source_key.replace("Avg", "High")),
                        row.get(source_key.replace("Avg", "Low")),
                        row.get("numberAnalystEstimatedRevenue")
                        or row.get("numberAnalystsEstimatedEps"),
                        jsonb(raw),
                    ),
                )


def write_price_target_row(conn, entity_id: str, as_of_date: date, payload: Any) -> None:
    if isinstance(payload, list) and payload:
        row = payload[0]
    elif isinstance(payload, dict):
        row = payload
    else:
        row = {}
    if not row:
        return
    with conn.transaction():
        conn.execute(
            """
            INSERT INTO consensus_snapshots (
              id, entity_id, as_of_date, metric, mean, high, low, source, raw
            ) VALUES (%s, %s, %s, 'price_target', %s, %s, %s, 'fmp', %s)
            """,
            (
                new_id(),
                entity_id,
                as_of_date,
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
    snapshot_consensus()


if __name__ == "__main__":
    main()

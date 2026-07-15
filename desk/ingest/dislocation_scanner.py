from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, time
from decimal import Decimal
from statistics import stdev
from typing import Any
from zoneinfo import ZoneInfo

from desk.db.pool import connection
from desk.ledger.documents import store_document

LOG = logging.getLogger(__name__)

LOOKBACK_RETURNS = 60
SIGMA_THRESHOLD = 2.0
EASTERN = ZoneInfo("America/New_York")
TERMINAL_CASE_STATES = ("CLOSED", "REJECTED")


@dataclass(frozen=True)
class DislocationSignal:
    entity_id: str
    ticker: str
    trading_date: date
    prior_trading_date: date
    close: float
    prior_close: float
    daily_return: float
    trailing_volatility: float
    sigma_move: float
    lookback_returns: int
    source_snapshot_ids: list[str]


def calculate_signal(
    *,
    entity_id: str,
    ticker: str,
    rows: list[dict[str, Any]],
) -> DislocationSignal | None:
    """Compare the newest daily return with the prior 60-return volatility."""
    required_closes = LOOKBACK_RETURNS + 2
    if len(rows) < required_closes:
        return None

    window = rows[-required_closes:]
    closes = [float(row["close"]) for row in window]
    if any(close <= 0 for close in closes):
        return None

    returns = [
        current / prior - 1.0
        for prior, current in zip(closes[:-1], closes[1:], strict=True)
    ]
    baseline = returns[:-1]
    volatility = stdev(baseline)
    if volatility <= 0:
        return None

    daily_return = returns[-1]
    sigma_move = abs(daily_return) / volatility
    current = window[-1]
    prior = window[-2]
    return DislocationSignal(
        entity_id=entity_id,
        ticker=ticker,
        trading_date=current["trading_date"],
        prior_trading_date=prior["trading_date"],
        close=closes[-1],
        prior_close=closes[-2],
        daily_return=daily_return,
        trailing_volatility=volatility,
        sigma_move=sigma_move,
        lookback_returns=len(baseline),
        source_snapshot_ids=[row["id"] for row in window],
    )


def scan_dislocations(
    trading_date: date | None = None,
    *,
    as_of: datetime | None = None,
) -> list[str]:
    """Persist >2 sigma signals for names without a nonterminal case."""
    with connection() as conn:
        as_of = as_of or conn.execute("SELECT now() AS now").fetchone()["now"]
        if trading_date is None:
            row = conn.execute(
                """
                SELECT max(trading_date) AS trading_date
                FROM price_snapshots
                WHERE knowledge_time <= %s
                """,
                (as_of,),
            ).fetchone()
            trading_date = row["trading_date"]
        if trading_date is None:
            LOG.info("dislocation scan skipped: no price snapshots")
            return []

        entities = conn.execute(
            """
            SELECT DISTINCT ON (p.entity_id)
              p.entity_id, e.primary_ticker
            FROM price_snapshots p
            JOIN entities e ON e.id = p.entity_id
            WHERE p.trading_date = %s
              AND p.knowledge_time <= %s
              AND e.knowledge_time <= %s
              AND e.valid_from <= %s
              AND (e.valid_to IS NULL OR e.valid_to > %s)
              AND NOT EXISTS (
                SELECT 1
                FROM cases c
                WHERE c.entity_id = p.entity_id
                  AND c.state <> ALL(%s)
              )
            ORDER BY p.entity_id, p.knowledge_time DESC
            """,
            (
                trading_date,
                as_of,
                as_of,
                as_of,
                as_of,
                list(TERMINAL_CASE_STATES),
            ),
        ).fetchall()

        signals: list[DislocationSignal] = []
        for entity in entities:
            rows = conn.execute(
                """
                SELECT DISTINCT ON (trading_date)
                  id, trading_date, close, knowledge_time
                FROM price_snapshots
                WHERE entity_id = %s
                  AND trading_date <= %s
                  AND knowledge_time <= %s
                  AND close IS NOT NULL
                ORDER BY trading_date DESC, knowledge_time DESC
                LIMIT %s
                """,
                (
                    entity["entity_id"],
                    trading_date,
                    as_of,
                    LOOKBACK_RETURNS + 2,
                ),
            ).fetchall()
            history = [dict(row) for row in reversed(rows)]
            signal = calculate_signal(
                entity_id=entity["entity_id"],
                ticker=entity["primary_ticker"],
                rows=history,
            )
            if signal is not None and signal.sigma_move > SIGMA_THRESHOLD:
                signals.append(signal)

    document_ids = [_store_signal(signal) for signal in signals]
    LOG.info(
        "dislocation scan done trading_date=%s candidates=%s signals=%s",
        trading_date,
        len(entities),
        len(document_ids),
    )
    return document_ids


def _store_signal(signal: DislocationSignal) -> str:
    payload = _json_ready(asdict(signal))
    payload["threshold_sigma"] = SIGMA_THRESHOLD
    payload["calculation"] = "abs(daily_return) / sample_stdev(prior_60_daily_returns)"
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    event_time = datetime.combine(signal.trading_date, time(16, 0), EASTERN).astimezone(UTC)
    return store_document(
        source_type="market_dislocation",
        source_url=f"sensor://dislocation/{signal.ticker}/{signal.trading_date.isoformat()}",
        raw=raw,
        publisher_time=event_time,
        entity_id=signal.entity_id,
        meta={
            "content_type": "application/json",
            "event_time": event_time.isoformat(),
            "trading_date": signal.trading_date.isoformat(),
            "daily_return": signal.daily_return,
            "trailing_volatility": signal.trailing_volatility,
            "sigma_move": signal.sigma_move,
            "lookback_returns": signal.lookback_returns,
            "threshold_sigma": SIGMA_THRESHOLD,
            "source_snapshot_ids": signal.source_snapshot_ids,
        },
    )


def _json_ready(value: Any) -> Any:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {key: _json_ready(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_ready(item) for item in value]
    return value


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    scan_dislocations()


if __name__ == "__main__":
    main()

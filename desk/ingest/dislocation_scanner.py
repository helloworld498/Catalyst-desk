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
from desk.ids import new_id
from desk.ledger.documents import store_document
from desk.operations.runs import run_source

LOG = logging.getLogger(__name__)

LOOKBACK_RETURNS = 60
SIGMA_THRESHOLD = 2.0
RAW_RETURN_THRESHOLD = 0.08
VOLUME_RETURN_THRESHOLD = 0.05
VOLUME_RATIO_THRESHOLD = 2.5
SIGNAL_VERSION = "v1"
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
    direction: str
    benchmark_return: float | None
    excess_return: float | None
    volume_ratio_20d: float | None
    five_day_return: float | None
    drawdown_20d: float | None
    drawdown_60d: float | None
    trigger_reasons: list[str]
    lookback_returns: int
    source_snapshot_ids: list[str]


def calculate_signal(
    *,
    entity_id: str,
    ticker: str,
    rows: list[dict[str, Any]],
    benchmark_return: float | None = None,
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
    volumes = [row.get("volume") for row in window]
    current_volume = volumes[-1]
    baseline_volumes = [float(value) for value in volumes[-21:-1] if value is not None]
    volume_ratio = None
    if current_volume is not None and baseline_volumes:
        mean_volume = sum(baseline_volumes) / len(baseline_volumes)
        if mean_volume > 0:
            volume_ratio = float(current_volume) / mean_volume
    five_day_return = closes[-1] / closes[-6] - 1.0 if len(closes) >= 6 else None

    def drawdown(days: int) -> float | None:
        history = closes[-(days + 1):-1]
        peak = max(history) if history else None
        return closes[-1] / peak - 1.0 if peak and peak > 0 else None

    trigger_reasons: list[str] = []
    if sigma_move > SIGMA_THRESHOLD:
        trigger_reasons.append("sigma_move")
    if abs(daily_return) > RAW_RETURN_THRESHOLD:
        trigger_reasons.append("raw_return")
    if (
        volume_ratio is not None
        and volume_ratio > VOLUME_RATIO_THRESHOLD
        and abs(daily_return) > VOLUME_RETURN_THRESHOLD
    ):
        trigger_reasons.append("high_volume_move")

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
        direction="down" if daily_return < 0 else "up",
        benchmark_return=benchmark_return,
        excess_return=(daily_return - benchmark_return)
        if benchmark_return is not None
        else None,
        volume_ratio_20d=volume_ratio,
        five_day_return=five_day_return,
        drawdown_20d=drawdown(20),
        drawdown_60d=drawdown(60),
        trigger_reasons=trigger_reasons,
        lookback_returns=len(baseline),
        source_snapshot_ids=[row["id"] for row in window],
    )


def scan_dislocations(
    trading_date: date | None = None,
    *,
    as_of: datetime | None = None,
) -> list[str]:
    """Persist >2 sigma signals, including names with a nonterminal case."""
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

        benchmark_return = _universe_benchmark_return(conn, trading_date, as_of)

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
            ORDER BY p.entity_id, p.knowledge_time DESC
            """,
            (
                trading_date,
                as_of,
                as_of,
                as_of,
                as_of,
            ),
        ).fetchall()

        signals: list[DislocationSignal] = []
        for entity in entities:
            rows = conn.execute(
                """
                SELECT DISTINCT ON (trading_date)
                  id, trading_date, close, volume, knowledge_time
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
                benchmark_return=benchmark_return,
            )
            if signal is not None and signal.trigger_reasons:
                signals.append(signal)

    document_ids = [_store_signal(signal, as_of=as_of) for signal in signals]
    LOG.info(
        "dislocation scan done trading_date=%s candidates=%s signals=%s",
        trading_date,
        len(entities),
        len(document_ids),
    )
    return document_ids


def _universe_benchmark_return(
    conn, trading_date: date, as_of: datetime
) -> float | None:
    """Equal-weight covered-universe return using only point-in-time rows."""
    row = conn.execute(
        """
        WITH prior_date AS (
          SELECT max(trading_date) AS value
          FROM price_snapshots
          WHERE trading_date < %s AND knowledge_time <= %s
        ), current_prices AS (
          SELECT DISTINCT ON (entity_id) entity_id, close
          FROM price_snapshots
          WHERE trading_date = %s AND knowledge_time <= %s AND close > 0
          ORDER BY entity_id, knowledge_time DESC
        ), prior_prices AS (
          SELECT DISTINCT ON (p.entity_id) p.entity_id, p.close
          FROM price_snapshots p, prior_date d
          WHERE p.trading_date = d.value AND p.knowledge_time <= %s AND p.close > 0
          ORDER BY p.entity_id, p.knowledge_time DESC
        )
        SELECT avg(c.close / p.close - 1.0)::float AS benchmark_return
        FROM current_prices c
        JOIN prior_prices p USING (entity_id)
        """,
        (trading_date, as_of, trading_date, as_of, as_of),
    ).fetchone()
    return row["benchmark_return"] if row is not None else None


def _store_signal(signal: DislocationSignal, *, as_of: datetime) -> str:
    payload = _json_ready(asdict(signal))
    payload["threshold_sigma"] = SIGMA_THRESHOLD
    payload["threshold_raw_return"] = RAW_RETURN_THRESHOLD
    payload["threshold_volume_return"] = VOLUME_RETURN_THRESHOLD
    payload["threshold_volume_ratio"] = VOLUME_RATIO_THRESHOLD
    payload["calculation"] = "abs(daily_return) / sample_stdev(prior_60_daily_returns)"
    payload["signal_version"] = SIGNAL_VERSION
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    event_time = datetime.combine(signal.trading_date, time(16, 0), EASTERN).astimezone(UTC)
    document_id = store_document(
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
            "direction": signal.direction,
            "trailing_volatility": signal.trailing_volatility,
            "sigma_move": signal.sigma_move,
            "benchmark_return": signal.benchmark_return,
            "excess_return": signal.excess_return,
            "volume_ratio_20d": signal.volume_ratio_20d,
            "lookback_returns": signal.lookback_returns,
            "threshold_sigma": SIGMA_THRESHOLD,
            "source_snapshot_ids": signal.source_snapshot_ids,
            "signal_version": SIGNAL_VERSION,
            "trigger_reasons": signal.trigger_reasons,
        },
    )
    with connection() as conn, conn.transaction():
        open_case = conn.execute(
            """
            SELECT id FROM cases
            WHERE entity_id = %s AND state <> ALL(%s)
              AND opened_at <= %s
            ORDER BY opened_at DESC, id DESC
            LIMIT 1
            """,
            (signal.entity_id, list(TERMINAL_CASE_STATES), as_of),
        ).fetchone()
        conn.execute(
            """
            INSERT INTO dislocation_signals (
              id, entity_id, case_id, document_id, trading_date, event_time,
              signal_version, trigger_reasons, direction, close, prior_close, daily_return,
              trailing_volatility, sigma_move, benchmark_return, excess_return,
              volume_ratio_20d, five_day_return, drawdown_20d, drawdown_60d,
              lookback_returns, source_snapshot_ids
            ) VALUES (
              %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
              %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
            )
            ON CONFLICT (entity_id, trading_date, signal_version) DO NOTHING
            """,
            (
                new_id(), signal.entity_id,
                open_case["id"] if open_case is not None else None,
                document_id, signal.trading_date, event_time, SIGNAL_VERSION,
                signal.trigger_reasons, signal.direction, signal.close, signal.prior_close,
                signal.daily_return, signal.trailing_volatility, signal.sigma_move,
                signal.benchmark_return, signal.excess_return,
                signal.volume_ratio_20d, signal.five_day_return,
                signal.drawdown_20d, signal.drawdown_60d,
                signal.lookback_returns, signal.source_snapshot_ids,
            ),
        )
    return document_id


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
    run_source("dislocation_scanner", scan_dislocations)


if __name__ == "__main__":
    main()

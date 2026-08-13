from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import UTC, date, datetime
from typing import Any

from psycopg import Connection

from desk.db.pool import connection
from desk.ingest.dislocation_scanner import LOOKBACK_RETURNS, calculate_signal


def historical_validation(
    conn: Connection,
    *,
    date_from: date,
    date_to: date,
    as_of: datetime,
    tickers: set[str] | None = None,
) -> dict[str, Any]:
    """Evaluate v1 triggers over point-in-time price history without writes."""
    if date_from > date_to:
        raise ValueError("date_from must be on or before date_to")
    rows = conn.execute(
        """
        WITH prices AS (
          SELECT DISTINCT ON (entity_id, trading_date)
            id, entity_id, trading_date, close, volume, knowledge_time
          FROM price_snapshots
          WHERE trading_date <= %s AND knowledge_time <= %s AND close > 0
          ORDER BY entity_id, trading_date, knowledge_time DESC, id DESC
        )
        SELECT p.*, e.primary_ticker
        FROM prices p
        JOIN entities e ON e.id = p.entity_id
        WHERE e.knowledge_time <= %s
          AND e.valid_from <= %s
          AND (e.valid_to IS NULL OR e.valid_to > %s)
        ORDER BY p.entity_id, p.trading_date
        """,
        (date_to, as_of, as_of, as_of, as_of),
    ).fetchall()

    all_grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        ticker = row["primary_ticker"]
        all_grouped[(row["entity_id"], ticker)].append(dict(row))

    grouped = {
        key: history
        for key, history in all_grouped.items()
        if tickers is None or key[1] in tickers
    }

    returns_by_date: dict[date, list[float]] = defaultdict(list)
    for history in all_grouped.values():
        for prior, current in zip(history[:-1], history[1:], strict=True):
            returns_by_date[current["trading_date"]].append(
                float(current["close"]) / float(prior["close"]) - 1.0
            )
    benchmark_by_date = {
        trading_date: sum(values) / len(values)
        for trading_date, values in returns_by_date.items()
        if values
    }

    evaluated = 0
    signals = []
    required_rows = LOOKBACK_RETURNS + 2
    for (entity_id, ticker), history in grouped.items():
        for index in range(required_rows - 1, len(history)):
            current = history[index]
            if not date_from <= current["trading_date"] <= date_to:
                continue
            evaluated += 1
            signal = calculate_signal(
                entity_id=entity_id,
                ticker=ticker,
                rows=history[index - required_rows + 1 : index + 1],
                benchmark_return=benchmark_by_date.get(current["trading_date"]),
            )
            if signal is not None and signal.trigger_reasons:
                signals.append(signal)

    reason_counts = Counter(
        reason for signal in signals for reason in signal.trigger_reasons
    )
    direction_counts = Counter(signal.direction for signal in signals)
    top = sorted(signals, key=lambda item: item.sigma_move, reverse=True)[:25]
    return {
        "protocol": "dislocation-v1",
        "as_of": as_of.astimezone(UTC).isoformat(),
        "date_from": date_from.isoformat(),
        "date_to": date_to.isoformat(),
        "tickers": sorted(tickers) if tickers is not None else None,
        "entities": len(grouped),
        "evaluated_entity_days": evaluated,
        "signals": len(signals),
        "signal_rate": len(signals) / evaluated if evaluated else None,
        "by_direction": dict(sorted(direction_counts.items())),
        "by_trigger_reason": dict(sorted(reason_counts.items())),
        "top_signals": [_json_ready(asdict(signal)) for signal in top],
    }


def _json_ready(value: Any) -> Any:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _json_ready(child) for key, child in value.items()}
    if isinstance(value, list):
        return [_json_ready(child) for child in value]
    return value


def parse_as_of(value: str | None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("--as-of must include timezone")
    return parsed.astimezone(UTC)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--from", required=True, dest="date_from", type=date.fromisoformat)
    parser.add_argument("--to", required=True, dest="date_to", type=date.fromisoformat)
    parser.add_argument("--as-of")
    parser.add_argument("--ticker", action="append", dest="tickers")
    args = parser.parse_args(argv)
    with connection() as conn:
        report = historical_validation(
            conn,
            date_from=args.date_from,
            date_to=args.date_to,
            as_of=parse_as_of(args.as_of),
            tickers=set(args.tickers) if args.tickers else None,
        )
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

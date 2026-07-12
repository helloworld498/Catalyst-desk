from __future__ import annotations

import logging
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import httpx

from config.settings import get_settings
from desk.db.json import jsonb
from desk.db.pool import connection
from desk.ids import new_id
from desk.ingest._ratelimit import polygon_bucket

LOG = logging.getLogger(__name__)
BASE_URL = "https://api.polygon.io"
EASTERN = ZoneInfo("America/New_York")


def default_trading_date(now: datetime | None = None) -> date:
    now = now or datetime.now(UTC)
    return now.astimezone(EASTERN).date()


def snapshot_eod(trading_date: date | None = None) -> None:
    settings = get_settings()
    if not settings.polygon_api_key:
        raise RuntimeError("POLYGON_API_KEY is required")
    trading_date = trading_date or default_trading_date()
    as_of = datetime.now(UTC)

    with httpx.Client(timeout=60) as client, connection() as conn:
        universe = load_universe(conn, as_of)
        grouped = polygon_get(
            client,
            f"/v2/aggs/grouped/locale/us/market/stocks/{trading_date.isoformat()}",
            settings.polygon_api_key,
        )
        results = grouped.get("results", [])
        if not results:
            LOG.warning("holiday_or_outage trading_date=%s", trading_date)
            return

        by_ticker = {row.get("T"): row for row in results}
        failures = 0
        for entity_id, ticker in universe:
            try:
                price = by_ticker.get(ticker)
                if price is not None:
                    write_price_snapshot(conn, entity_id, trading_date, price)
                chain = fetch_option_chain(client, settings.polygon_api_key, ticker)
                fields = derive_option_fields(
                    chain,
                    spot=spot_from_price(price),
                    next_earnings_date=next_earnings_date(conn, entity_id, trading_date),
                )
                write_option_snapshot(conn, entity_id, trading_date, fields, chain)
            except Exception:
                failures += 1
                LOG.exception("polygon_eod per-name failure ticker=%s", ticker)
        if universe and failures / len(universe) > 0.20:
            raise RuntimeError(f"polygon_eod failed for {failures}/{len(universe)} names")


def next_earnings_date(conn, entity_id: str, as_of_date: date) -> date | None:
    """Next scheduled earnings date from the latest FMP consensus snapshot.

    The earnings calendar rides along in consensus_snapshots.raw (written by
    snapshot_consensus). Without it the implied-move field is null — which
    was silently always the case before this plumbing existed.
    """
    row = conn.execute(
        """
        SELECT raw->'earnings_calendar' AS calendar
        FROM consensus_snapshots
        WHERE entity_id = %s
          AND metric = 'eps_next_q'
          AND raw ? 'earnings_calendar'
        ORDER BY knowledge_time DESC
        LIMIT 1
        """,
        (entity_id,),
    ).fetchone()
    if row is None or not row["calendar"]:
        return None
    candidates = []
    for item in row["calendar"]:
        value = str(item.get("date", ""))[:10]
        try:
            candidates.append(date.fromisoformat(value))
        except ValueError:
            continue
    future = sorted(d for d in candidates if d >= as_of_date)
    return future[0] if future else None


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


def polygon_get(
    client: httpx.Client,
    path_or_url: str,
    api_key: str,
    params: dict | None = None,
) -> dict:
    polygon_bucket.wait()
    url = path_or_url if path_or_url.startswith("http") else BASE_URL + path_or_url
    merged = {"apiKey": api_key}
    if params:
        merged.update(params)
    response = client.get(url, params=merged)
    response.raise_for_status()
    return response.json()


def fetch_option_chain(client: httpx.Client, api_key: str, ticker: str) -> dict:
    results: list[dict] = []
    path_or_url = f"/v3/snapshot/options/{ticker}"
    params: dict | None = {"limit": 250}
    while path_or_url:
        payload = polygon_get(client, path_or_url, api_key, params=params)
        results.extend(payload.get("results", []))
        path_or_url = payload.get("next_url")
        params = None
    return {"results": results}


def spot_from_price(price: dict | None) -> float | None:
    if not price:
        return None
    value = price.get("c") or price.get("vw")
    return None if value is None else float(value)


def write_price_snapshot(conn, entity_id: str, trading_date: date, raw: dict) -> None:
    with conn.transaction():
        conn.execute(
            """
            INSERT INTO price_snapshots (
              id, entity_id, trading_date, open, high, low, close, volume, vwap, raw
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                new_id(),
                entity_id,
                trading_date,
                raw.get("o"),
                raw.get("h"),
                raw.get("l"),
                raw.get("c"),
                raw.get("v"),
                raw.get("vw"),
                jsonb(raw),
            ),
        )


def write_option_snapshot(
    conn,
    entity_id: str,
    trading_date: date,
    fields: dict[str, float | None],
    raw: dict,
) -> None:
    with conn.transaction():
        conn.execute(
            """
            INSERT INTO option_surface_snapshots (
              id, entity_id, trading_date, atm_iv_30d,
              implied_move_next_earnings, put_call_oi_ratio, raw
            ) VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                new_id(),
                entity_id,
                trading_date,
                fields.get("atm_iv_30d"),
                fields.get("implied_move_next_earnings"),
                fields.get("put_call_oi_ratio"),
                jsonb(raw),
            ),
        )


def derive_option_fields(
    chain: dict,
    *,
    spot: float | None,
    next_earnings_date: date | None = None,
) -> dict[str, float | None]:
    options = chain.get("results", [])
    return {
        "atm_iv_30d": atm_iv_30d(options, spot),
        "implied_move_next_earnings": implied_move_next_earnings(options, spot, next_earnings_date),
        "put_call_oi_ratio": put_call_oi_ratio(options),
    }


def atm_iv_30d(options: list[dict], spot: float | None) -> float | None:
    if spot is None:
        return None
    today = default_trading_date()
    candidates = []
    for option in options:
        expiry = option_expiry(option)
        strike = option_strike(option)
        iv = option.get("implied_volatility")
        if expiry is None or strike is None or iv is None:
            continue
        days = (expiry - today).days
        if 15 <= days <= 60:
            candidates.append((abs(days - 30), abs(float(strike) - spot), float(iv)))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[0][2]


def implied_move_next_earnings(
    options: list[dict],
    spot: float | None,
    next_earnings_date: date | None,
) -> float | None:
    if spot is None or spot <= 0 or next_earnings_date is None:
        return None
    expiries = sorted({expiry for option in options if (expiry := option_expiry(option))})
    expiry = next((item for item in expiries if item >= next_earnings_date), None)
    if expiry is None:
        return None
    calls = [
        option
        for option in options
        if option_expiry(option) == expiry and option_type(option) == "call"
    ]
    puts = [
        option
        for option in options
        if option_expiry(option) == expiry and option_type(option) == "put"
    ]
    call = nearest_strike(calls, spot)
    put = nearest_strike(puts, spot)
    if call is None or put is None:
        return None
    call_mid = option_mid(call)
    put_mid = option_mid(put)
    if call_mid is None or put_mid is None:
        return None
    return (call_mid + put_mid) / spot


def put_call_oi_ratio(options: list[dict]) -> float | None:
    put_oi = 0.0
    call_oi = 0.0
    for option in options:
        oi = option.get("open_interest") or 0
        if option_type(option) == "put":
            put_oi += float(oi)
        elif option_type(option) == "call":
            call_oi += float(oi)
    if call_oi == 0:
        return None
    return put_oi / call_oi


def option_expiry(option: dict) -> date | None:
    value = option.get("details", {}).get("expiration_date")
    if not value:
        return None
    return date.fromisoformat(value)


def option_strike(option: dict) -> float | None:
    value = option.get("details", {}).get("strike_price")
    return None if value is None else float(value)


def option_type(option: dict) -> str | None:
    value = option.get("details", {}).get("contract_type")
    return None if value is None else str(value).lower()


def nearest_strike(options: list[dict], spot: float) -> dict | None:
    candidates = [(abs(float(option_strike(option) or 0) - spot), option) for option in options]
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


def option_mid(option: dict) -> float | None:
    quote = option.get("last_quote") or {}
    bid = quote.get("bid") or quote.get("bid_price")
    ask = quote.get("ask") or quote.get("ask_price")
    if bid is not None and ask is not None:
        return (float(bid) + float(ask)) / 2
    day = option.get("day") or {}
    close = day.get("close")
    return None if close is None else float(close)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    snapshot_eod()


if __name__ == "__main__":
    main()

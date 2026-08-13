from __future__ import annotations

import argparse
import logging
import time
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from config.settings import get_settings
from desk.db.json import jsonb
from desk.db.pool import connection
from desk.ids import new_id
from desk.ingest._ratelimit import polygon_bucket
from desk.operations.runs import run_source

LOG = logging.getLogger(__name__)
BASE_URL = "https://api.polygon.io"
EASTERN = ZoneInfo("America/New_York")


def previous_weekday(day: date) -> date:
    """Strict previous Mon–Fri calendar day (holidays still possible)."""
    day = day - timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def default_trading_date(now: datetime | None = None) -> date:
    """Most recent US equity session delayed Polygon plans usually allow.

    Starter/delayed keys return 403 for *today's* grouped aggregates
    ("Attempted to request today's data"). Cron at 21:45 UTC still hits
    that wall if we pass Eastern today. Always target the previous
    weekday so EOD history compounds without waiting for same-day unlock.
    """
    now = now or datetime.now(UTC)
    return previous_weekday(now.astimezone(EASTERN).date())


def snapshot_eod(
    trading_date: date | None = None,
    *,
    include_options: bool = True,
) -> date | None:
    """Write universe EOD prices (and optionally live option surfaces).

    Returns the trading_date written, or None if the day had no bars
    (holiday / empty). Option chains are live snapshots — only request
    them on the daily cron / latest backfill day, not every historical day.
    """
    settings = get_settings()
    if not settings.polygon_api_key:
        raise RuntimeError("POLYGON_API_KEY is required")
    trading_date = trading_date or default_trading_date()
    as_of = datetime.now(UTC)

    with httpx.Client(timeout=60) as client, connection() as conn:
        universe = load_universe(conn, as_of)
        if (
            not include_options
            and universe
            and day_prices_complete(conn, trading_date, universe)
        ):
            LOG.info("snapshot_eod skip existing prices trading_date=%s", trading_date)
            return trading_date
        try:
            grouped = polygon_get(
                client,
                f"/v2/aggs/grouped/locale/us/market/stocks/{trading_date.isoformat()}",
                settings.polygon_api_key,
            )
        except httpx.HTTPStatusError as exc:
            # Delayed plans reject "today"; fall back one session and retry once.
            body = (exc.response.text or "").lower()
            if (
                exc.response.status_code == 403
                and "today" in body
                and trading_date == now_eastern_date()
            ):
                fallback = previous_weekday(trading_date)
                LOG.warning(
                    "polygon rejected today=%s; retrying trading_date=%s",
                    trading_date,
                    fallback,
                )
                return snapshot_eod(fallback, include_options=include_options)
            raise

        results = grouped.get("results", [])
        if not results:
            LOG.warning("holiday_or_outage trading_date=%s", trading_date)
            return None

        by_ticker = {row.get("T"): row for row in results}
        failures = 0
        for entity_id, ticker in universe:
            try:
                price = by_ticker.get(ticker)
                if price is not None and not price_exists(conn, entity_id, trading_date):
                    write_price_snapshot(conn, entity_id, trading_date, price)
                if include_options:
                    # Fast idempotency path for normal same-day reruns.
                    if option_exists(conn, entity_id, now_eastern_date()):
                        continue
                    chain = fetch_option_chain(client, settings.polygon_api_key, ticker)
                    option_trading_date = option_snapshot_trading_date(chain)
                    if option_exists(conn, entity_id, option_trading_date):
                        continue
                    fields = derive_option_fields(
                        chain,
                        spot=spot_from_price(price),
                        next_earnings_date=next_earnings_date(
                            conn, entity_id, option_trading_date
                        ),
                        as_of_date=option_trading_date,
                    )
                    write_option_snapshot(
                        conn, entity_id, option_trading_date, fields, chain
                    )
            except Exception:
                failures += 1
                LOG.exception("polygon_eod per-name failure ticker=%s", ticker)
        if universe and failures / len(universe) > 0.20:
            raise RuntimeError(
                f"polygon_eod failed for {failures}/{len(universe)} names"
            )
    LOG.info(
        "snapshot_eod done trading_date=%s options=%s universe=%s",
        trading_date,
        include_options,
        len(universe),
    )
    return trading_date


def now_eastern_date(now: datetime | None = None) -> date:
    now = now or datetime.now(UTC)
    return now.astimezone(EASTERN).date()


def market_close_time(trading_date: date) -> datetime:
    local_close = datetime.combine(
        trading_date, datetime.min.time().replace(hour=16), EASTERN
    )
    return local_close.astimezone(UTC)


def backfill_prices(days: int = 60) -> None:
    """Fill missing daily price bars for the last N calendar weekdays.

    Options are written only for the most recent successful session (live
    chain endpoint is not historical).
    """
    if days < 1:
        raise ValueError("days must be >= 1")
    end = default_trading_date()
    dates: list[date] = []
    cursor = end
    while len(dates) < days:
        dates.append(cursor)
        cursor = previous_weekday(cursor)
    # Oldest → newest; options are a live snapshot on the latest good day only.
    dates.reverse()
    latest_ok: date | None = None
    for trading_date in dates:
        try:
            written = snapshot_eod(trading_date, include_options=False)
        except httpx.HTTPStatusError as exc:
            if exc.response is not None and exc.response.status_code == 429:
                LOG.warning(
                    "backfill stopped on rate limit at trading_date=%s "
                    "(rerun --backfill-days to resume; complete days are skipped)",
                    trading_date,
                )
                break
            raise
        if written is not None:
            latest_ok = written
        time.sleep(0.5)  # breathe between grouped-day calls on starter tiers
    if latest_ok is not None:
        try:
            snapshot_eod(latest_ok, include_options=True)
        except httpx.HTTPStatusError as exc:
            if exc.response is None or exc.response.status_code != 429:
                raise
            LOG.warning(
                "options snapshot deferred (429) for trading_date=%s; "
                "rerun without --backfill-days later",
                latest_ok,
            )
    LOG.info("backfill_prices done days=%s latest=%s", days, latest_ok)


def day_prices_complete(
    conn, trading_date: date, universe: list[tuple[str, str]]
) -> bool:
    """True when every universe entity already has a bar for this session."""
    entity_ids = [entity_id for entity_id, _ticker in universe]
    row = conn.execute(
        """
        SELECT count(DISTINCT entity_id) AS n
        FROM price_snapshots
        WHERE trading_date = %s
          AND entity_id = ANY(%s)
        """,
        (trading_date, entity_ids),
    ).fetchone()
    return int(row["n"]) >= len(entity_ids)


def price_exists(conn, entity_id: str, trading_date: date) -> bool:
    row = conn.execute(
        """
        SELECT 1 FROM price_snapshots
        WHERE entity_id = %s AND trading_date = %s
        LIMIT 1
        """,
        (entity_id, trading_date),
    ).fetchone()
    return row is not None


def option_exists(conn, entity_id: str, trading_date: date) -> bool:
    row = conn.execute(
        """
        SELECT 1 FROM option_surface_snapshots
        WHERE entity_id = %s AND trading_date = %s
        LIMIT 1
        """,
        (entity_id, trading_date),
    ).fetchone()
    return row is not None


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
    # Starter tiers burst-limit; backfills need a short retry rather than dying mid-run.
    last_error: httpx.HTTPStatusError | None = None
    for attempt in range(8):
        response = client.get(url, params=merged)
        if response.status_code != 429:
            response.raise_for_status()
            return response.json()
        last_error = httpx.HTTPStatusError(
            f"429 Too Many Requests for {url.split('?', 1)[0]}",
            request=response.request,
            response=response,
        )
        sleep_for = min(120.0, 5.0 * (2**attempt))
        LOG.warning("polygon 429; sleeping %.1ss (attempt %s)", sleep_for, attempt + 1)
        time.sleep(sleep_for)
    assert last_error is not None
    raise last_error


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


def option_snapshot_trading_date(
    chain: dict, *, fallback: date | None = None
) -> date:
    """Market date represented by a live Polygon option-chain snapshot.

    The stock bar can be delayed by one session, so its trading_date must
    never label the live option surface. Polygon's per-contract
    `day.last_updated` is a nanosecond epoch at the represented market date.
    """
    timestamps = [
        option.get("day", {}).get("last_updated")
        for option in chain.get("results", [])
        if option.get("day", {}).get("last_updated") is not None
    ]
    if not timestamps:
        return fallback or now_eastern_date()
    latest_ns = max(int(value) for value in timestamps)
    return datetime.fromtimestamp(latest_ns / 1_000_000_000, UTC).astimezone(
        EASTERN
    ).date()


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
              id, entity_id, trading_date, event_time, open, high, low, close,
              volume, vwap, raw
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                new_id(),
                entity_id,
                trading_date,
                market_close_time(trading_date),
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
              id, entity_id, trading_date, event_time, atm_iv_30d,
              implied_move_next_earnings, put_call_oi_ratio, raw
            ) VALUES (%s, %s, %s, now(), %s, %s, %s, %s)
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
    as_of_date: date | None = None,
) -> dict[str, float | None]:
    options = chain.get("results", [])
    return {
        "atm_iv_30d": atm_iv_30d(options, spot, as_of_date=as_of_date),
        "implied_move_next_earnings": implied_move_next_earnings(
            options, spot, next_earnings_date
        ),
        "put_call_oi_ratio": put_call_oi_ratio(options),
    }


def atm_iv_30d(
    options: list[dict],
    spot: float | None,
    *,
    as_of_date: date | None = None,
) -> float | None:
    if spot is None:
        return None
    # DTE is measured from the snapshot session, not "previous weekday" default.
    today = as_of_date or now_eastern_date()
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


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(description="Polygon EOD price / option snapshots")
    parser.add_argument(
        "--trading-date",
        type=date.fromisoformat,
        help="YYYY-MM-DD session to snapshot (default: previous weekday)",
    )
    parser.add_argument(
        "--backfill-days",
        type=int,
        default=0,
        help="Fill missing price bars for this many prior weekdays; options on latest only",
    )
    parser.add_argument(
        "--prices-only",
        action="store_true",
        help="Skip option-chain fetches",
    )
    args = parser.parse_args(argv)
    if args.backfill_days:
        run_source(
            "polygon_eod_backfill",
            lambda: backfill_prices(args.backfill_days),
        )
    else:
        run_source(
            "polygon_eod",
            lambda: snapshot_eod(
                args.trading_date,
                include_options=not args.prices_only,
            ),
        )


if __name__ == "__main__":
    main()

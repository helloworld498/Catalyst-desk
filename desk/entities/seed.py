from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import yaml

from config.settings import get_settings
from desk.db.pool import connection
from desk.ids import new_id

ROOT = Path(__file__).resolve().parents[2]
UNIVERSE_PATH = ROOT / "config" / "universe.yaml"
SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"


def utcnow() -> datetime:
    return datetime.now(UTC)


def load_universe() -> list[str]:
    data = yaml.safe_load(UNIVERSE_PATH.read_text(encoding="utf-8"))
    return list(data["universe"])


def fetch_sec_ticker_map() -> dict[str, dict[str, Any]]:
    settings = get_settings()
    headers = {"User-Agent": settings.edgar_user_agent}
    response = httpx.get(SEC_TICKERS_URL, headers=headers, timeout=30)
    response.raise_for_status()
    payload = response.json()
    by_ticker: dict[str, dict[str, Any]] = {}
    for item in payload.values():
        ticker = str(item["ticker"]).upper()
        cik = str(item["cik_str"]).zfill(10)
        by_ticker[ticker] = {"cik": cik, "name": item.get("title") or ticker}
    return by_ticker


def seed() -> None:
    tickers = load_universe()
    sec_map = fetch_sec_ticker_map()
    now = utcnow()

    with connection() as conn, conn.transaction():
        for ticker in tickers:
            existing = conn.execute(
                """
                    SELECT entity_id
                    FROM entity_aliases
                    WHERE namespace = 'ticker'
                      AND value = %s
                      AND valid_to IS NULL
                    ORDER BY knowledge_time DESC
                    LIMIT 1
                    """,
                (ticker,),
            ).fetchone()
            if existing:
                continue

            sec = sec_map.get(ticker, {})
            entity_id = new_id()
            cik = sec.get("cik")
            conn.execute(
                """
                    INSERT INTO entities (
                      id, name, cik, primary_ticker, sector, valid_from
                    ) VALUES (%s, %s, %s, %s, 'TMT', %s)
                    """,
                (entity_id, sec.get("name", ticker), cik, ticker, now),
            )
            aliases = [
                ("ticker", ticker),
                ("polygon", ticker),
                ("fmp", ticker),
            ]
            if cik:
                aliases.extend([("cik", cik), ("edgar", cik)])
            for namespace, value in aliases:
                conn.execute(
                    """
                        INSERT INTO entity_aliases (
                          id, entity_id, namespace, value, valid_from
                        ) VALUES (%s, %s, %s, %s, %s)
                        """,
                    (new_id(), entity_id, namespace, value, now),
                )


def main() -> None:
    seed()


if __name__ == "__main__":
    main()

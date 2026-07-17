"""Polygon EOD session dating and option DTE as-of."""

from __future__ import annotations

from datetime import UTC, date, datetime

from desk.ingest.polygon_eod import (
    atm_iv_30d,
    default_trading_date,
    option_snapshot_trading_date,
    previous_weekday,
)


def test_previous_weekday_skips_weekend():
    assert previous_weekday(date(2026, 7, 13)) == date(2026, 7, 10)  # Mon → Fri
    assert previous_weekday(date(2026, 7, 14)) == date(2026, 7, 13)  # Tue → Mon


def test_default_trading_date_is_previous_weekday_not_eastern_today():
    # Tuesday 23:00 UTC = Tuesday afternoon ET — must not ask Polygon for "today".
    now = datetime(2026, 7, 14, 23, 0, tzinfo=UTC)
    assert default_trading_date(now) == date(2026, 7, 13)


def test_atm_iv_uses_as_of_date_not_previous_weekday_default():
    options = [
        {
            "details": {
                "expiration_date": "2026-08-14",
                "strike_price": 100,
                "contract_type": "call",
            },
            "implied_volatility": 0.42,
        }
    ]
    # ~31 DTE from 2026-07-14; would be wrong if measured from previous weekday.
    iv = atm_iv_30d(options, spot=100.0, as_of_date=date(2026, 7, 14))
    assert iv == 0.42


def test_option_snapshot_uses_provider_market_date_not_delayed_stock_date():
    chain = {
        "results": [
            {
                "day": {
                    # 2026-07-14 00:00 America/New_York, in nanoseconds.
                    "last_updated": 1_784_001_600_000_000_000
                }
            }
        ]
    }
    assert option_snapshot_trading_date(chain) == date(2026, 7, 14)


def test_option_snapshot_date_falls_back_when_provider_omits_timestamp():
    assert option_snapshot_trading_date(
        {"results": []}, fallback=date(2026, 7, 10)
    ) == date(2026, 7, 10)

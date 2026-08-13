from datetime import UTC, date, datetime, timedelta

from desk.dislocations.validation import historical_validation


def test_historical_validation_finds_large_downside_move(conn):
    start = date(2026, 1, 1)
    for entity_id, ticker, final_return in (
        ("entity_mu", "MU", -0.09),
        ("entity_peer", "PEER", -0.01),
    ):
        conn.execute(
            """
            INSERT INTO entities (id, name, primary_ticker, valid_from, knowledge_time)
            VALUES (%s, %s, %s, '2025-01-01T00:00:00Z', '2025-01-01T00:00:00Z')
            """,
            (entity_id, ticker, ticker),
        )
        close = 100.0
        for index in range(70):
            move = final_return if index == 69 else (0.01 if index % 2 else -0.01)
            close *= 1.0 + move
            conn.execute(
                """
                INSERT INTO price_snapshots (
                  id, entity_id, trading_date, close, volume, knowledge_time, raw
                ) VALUES (%s, %s, %s, %s, %s, %s, '{}'::jsonb)
                """,
                (
                    f"price_{entity_id}_{index}", entity_id,
                    start + timedelta(days=index), close,
                    3_000_000 if index == 69 else 1_000_000,
                    datetime(2026, 4, 1, tzinfo=UTC),
                ),
            )
    conn.commit()

    report = historical_validation(
        conn,
        date_from=start + timedelta(days=61),
        date_to=start + timedelta(days=69),
        as_of=datetime(2026, 5, 1, tzinfo=UTC),
        tickers={"MU"},
    )

    assert report["entities"] == 1
    assert report["evaluated_entity_days"] == 9
    assert report["signals"] >= 1
    assert report["by_direction"]["down"] >= 1
    mu = next(item for item in report["top_signals"] if item["ticker"] == "MU")
    assert mu["daily_return"] < -0.08
    assert mu["excess_return"] < 0
    assert "raw_return" in mu["trigger_reasons"]

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from desk.pipeline.orchestrator import macro_calendar, market_context


def test_seeded_macro_calendar_is_injected_in_time_order(conn):
    as_of = conn.execute("SELECT now() AS now").fetchone()["now"]
    for event_id, event_type, offset in (
        ("macro_fomc_20260729", "fomc", 15),
        ("macro_jobs_20260807", "jobs", 24),
        ("macro_cpi_20260812", "cpi", 29),
    ):
        conn.execute(
            """
            INSERT INTO macro_events (
              id, event_type, event_name, event_time, source_url
            ) VALUES (%s, %s, %s, %s, 'fixture://macro')
            """,
            (event_id, event_type, event_type.upper(), as_of + timedelta(days=offset)),
        )

    context = market_context(conn, None, as_of)

    events = context["macro_calendar"]
    assert [event["id"] for event in events[:3]] == [
        "macro_fomc_20260729",
        "macro_jobs_20260807",
        "macro_cpi_20260812",
    ]
    assert all(
        datetime.fromisoformat(event["event_time"]).tzinfo is not None
        for event in events
    )


def test_macro_calendar_respects_knowledge_time_and_supersession(conn):
    as_of = datetime.now(UTC)
    original_id = "macro_test_original"
    correction_id = "macro_test_correction"
    conn.execute(
        """
        INSERT INTO macro_events (
          id, event_type, event_name, event_time, source_url, knowledge_time
        ) VALUES (%s, 'jobs', 'Original jobs date', %s, 'fixture://original', %s)
        """,
        (original_id, as_of + timedelta(days=20), as_of - timedelta(hours=1)),
    )
    conn.execute(
        """
        INSERT INTO macro_events (
          id, event_type, event_name, event_time, source_url,
          knowledge_time, supersedes_id
        ) VALUES (%s, 'jobs', 'Corrected jobs date', %s, 'fixture://correction', %s, %s)
        """,
        (
            correction_id,
            as_of + timedelta(days=21),
            as_of + timedelta(hours=1),
            original_id,
        ),
    )
    conn.commit()

    early = {event["id"] for event in macro_calendar(conn, as_of)}
    late = {
        event["id"]
        for event in macro_calendar(conn, as_of + timedelta(hours=2))
    }

    assert original_id in early
    assert correction_id not in early
    assert original_id not in late
    assert correction_id in late

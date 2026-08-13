from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from desk.replay import collect_document_ids, replay

FIXTURE = Path(__file__).parent / "fixtures" / "case_fixture.sql"


def test_replay_collects_dislocation_input_document():
    assert collect_document_ids({"new_document_id": "doc_signal"}) == {"doc_signal"}


def test_fixture_case_replays_and_missing_document_fails(conn):
    conn.execute(FIXTURE.read_text(encoding="utf-8"))
    conn.commit()
    as_of = datetime(2026, 7, 10, tzinfo=UTC)
    assert replay("TMT-20260709-EARNINGS-01", as_of) == 0

    conn.execute(
        "UPDATE cases SET trigger_document_id = NULL WHERE id = 'TMT-20260709-EARNINGS-01'"
    )
    conn.execute("ALTER TABLE documents DISABLE TRIGGER documents_forbid_mutation")
    conn.execute("DELETE FROM documents WHERE id = 'doc_fixture'")
    conn.execute("ALTER TABLE documents ENABLE TRIGGER documents_forbid_mutation")
    conn.commit()
    assert replay("TMT-20260709-EARNINGS-01", as_of) == 1

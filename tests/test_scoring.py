from __future__ import annotations

import math

from desk.scoring.calibration import brier, log_score, reliability_bins
from desk.scoring.resolution import record_resolution


def test_brier_log_score_and_bins():
    assert brier(0.7, True) == (0.7 - 1.0) ** 2
    assert math.isclose(log_score(0.7, True), math.log(0.7))
    assert math.isclose(log_score(0.0, True), math.log(0.001))
    bins = reliability_bins([(0.05, False), (0.95, True)], n_bins=2)
    assert bins[0]["count"] == 1
    assert bins[1]["event_rate"] == 1.0


def test_post_deadline_forecast_excluded_from_scoring(conn):
    conn.execute(
        """
        INSERT INTO cases (id, category, state)
        VALUES ('case_score', 'earnings', 'RESOLVING')
        """
    )
    conn.execute(
        """
        INSERT INTO forecast_contracts (
          id, case_id, question, resolution_criteria, resolution_source, deadline
        ) VALUES (
          'contract_score', 'case_score', 'Question?', 'Criteria', 'Source',
          '2026-07-10T20:00:00Z'
        )
        """
    )
    conn.execute(
        """
        INSERT INTO forecasts (id, contract_id, probability, abstained, knowledge_time)
        VALUES
          ('forecast_before', 'contract_score', 0.25, false, '2026-07-10T19:59:00Z'),
          ('forecast_after', 'contract_score', 0.99, false, '2026-07-10T20:01:00Z')
        """
    )
    conn.commit()

    record_resolution(
        "contract_score",
        outcome=True,
        resolution_document_id=None,
        resolved_by="human:test",
    )
    row = conn.execute(
        "SELECT forecast_id FROM scores WHERE contract_id = 'contract_score'"
    ).fetchone()
    assert row["forecast_id"] == "forecast_before"

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from desk.scoring.calibration import category_feedback

AS_OF_MARGIN = timedelta(minutes=5)


def seed_graded_history(conn, category: str, forecasts: list[tuple[float, bool]]) -> None:
    conn.execute(
        """
        INSERT INTO entities (id, name, primary_ticker, valid_from)
        VALUES ('e_fb', 'Feedback Co', 'FDBK', '2026-01-01T00:00:00Z')
        ON CONFLICT (id) DO NOTHING
        """
    )
    for i, (p, outcome) in enumerate(forecasts):
        case_id = f"case_fb_{category}_{i}"
        conn.execute(
            """
            INSERT INTO cases (id, entity_id, category, state)
            VALUES (%s, 'e_fb', %s, 'CLOSED')
            """,
            (case_id, category),
        )
        contract_id = f"contract_fb_{category}_{i}"
        conn.execute(
            """
            INSERT INTO forecast_contracts (
              id, case_id, question, resolution_criteria, resolution_source, deadline
            ) VALUES (%s, %s, 'Q?', 'C', 'S', '2026-06-01T00:00:00Z')
            """,
            (contract_id, case_id),
        )
        forecast_id = f"forecast_fb_{category}_{i}"
        conn.execute(
            """
            INSERT INTO forecasts (id, contract_id, probability, abstained)
            VALUES (%s, %s, %s, false)
            """,
            (forecast_id, contract_id, p),
        )
        conn.execute(
            """
            INSERT INTO resolutions (id, contract_id, outcome, resolved_by)
            VALUES (%s, %s, %s, 'human:test')
            """,
            (f"res_fb_{category}_{i}", contract_id, outcome),
        )
        y = 1.0 if outcome else 0.0
        conn.execute(
            """
            INSERT INTO scores (id, contract_id, forecast_id, brier, log_score)
            VALUES (%s, %s, %s, %s, -0.5)
            """,
            (f"score_fb_{category}_{i}", contract_id, forecast_id, (p - y) ** 2),
        )
    conn.commit()


def test_no_history_anchors_on_base_rates(conn):
    fb = category_feedback(conn, "earnings", datetime.now(UTC) + AS_OF_MARGIN)
    assert fb["scope"] == "none"
    assert fb["graded"] == 0
    assert "base rates" in fb["note"]


def test_overconfident_history_is_called_out(conn):
    # Said ~85% on average; it happened 1 time in 3.
    seed_graded_history(conn, "earnings", [(0.9, False), (0.8, True), (0.85, False)])
    fb = category_feedback(conn, "earnings", datetime.now(UTC) + AS_OF_MARGIN)
    assert fb["scope"] == "category:earnings"
    assert fb["graded"] == 3
    assert fb["overconfidence_bias"] > 0.05
    assert "OVERCONFIDENT" in fb["note"]


def test_falls_back_to_all_categories(conn):
    seed_graded_history(conn, "earnings", [(0.6, True), (0.7, True)])
    fb = category_feedback(conn, "product", datetime.now(UTC) + AS_OF_MARGIN)
    assert fb["scope"] == "all_categories"
    assert fb["graded"] == 2
    assert "No graded history in this category" in fb["note"]


def test_bitemporal_cutoff_hides_future_scores(conn):
    seed_graded_history(conn, "earnings", [(0.9, False)])
    past = datetime.now(UTC) - timedelta(days=1)
    fb = category_feedback(conn, "earnings", past)
    assert fb["scope"] == "none"

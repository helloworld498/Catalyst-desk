from __future__ import annotations

import math
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from psycopg import Connection


def brier(p: float, outcome: bool) -> float:
    y = 1.0 if outcome else 0.0
    return (p - y) ** 2


def log_score(p: float, outcome: bool) -> float:
    clipped = min(max(p, 0.001), 0.999)
    return math.log(clipped if outcome else 1.0 - clipped)


def category_feedback(conn: Connection, category: str, as_of: datetime) -> dict[str, Any]:
    """The system's own graded record for a category, for injection into the
    forecast prompt (superforecaster step: confront your own calibration).

    Deterministic query over the ledger, filtered by knowledge_time so a
    replayed forecast sees exactly the feedback it saw live. Falls back to
    the all-category record when the category has no graded history yet.
    """

    def _stats(where_category: bool) -> dict[str, Any] | None:
        sql = """
            SELECT count(*) AS graded,
                   avg(s.brier)::float AS mean_brier,
                   avg(f.probability)::float AS mean_forecast,
                   avg(CASE WHEN r.outcome THEN 1.0 ELSE 0.0 END)::float AS event_rate
            FROM scores s
            JOIN forecasts f ON f.id = s.forecast_id
            JOIN resolutions r ON r.contract_id = s.contract_id
            JOIN forecast_contracts fc ON fc.id = s.contract_id
            JOIN cases c ON c.id = fc.case_id
            WHERE r.outcome IS NOT NULL
              AND s.knowledge_time <= %s
              AND f.knowledge_time <= %s
              AND r.knowledge_time <= %s
              AND fc.knowledge_time <= %s
              AND c.knowledge_time <= %s
        """
        params: list[Any] = [as_of] * 5
        if where_category:
            sql += " AND c.category = %s"
            params.append(category)
        row = conn.execute(sql, params).fetchone()
        if row is None or not row["graded"]:
            return None
        bias = round(row["mean_forecast"] - row["event_rate"], 3)
        if bias > 0.05:
            note = (
                f"Your average stated probability exceeded the realized event rate "
                f"by {abs(bias):.0%} — you have been OVERCONFIDENT; shade toward the base rate."
            )
        elif bias < -0.05:
            note = (
                f"The realized event rate exceeded your average stated probability "
                f"by {abs(bias):.0%} — you have been UNDERCONFIDENT; trust strong evidence more."
            )
        else:
            note = "Your stated probabilities have tracked realized outcomes well; keep it up."
        return {
            "graded": int(row["graded"]),
            "mean_brier": round(row["mean_brier"], 3),
            "mean_forecast": round(row["mean_forecast"], 3),
            "event_rate": round(row["event_rate"], 3),
            "overconfidence_bias": bias,
            "note": note,
        }

    in_category = _stats(where_category=True)
    if in_category is not None:
        return {"scope": f"category:{category}", **in_category}
    overall = _stats(where_category=False)
    if overall is not None:
        return {"scope": "all_categories", **overall,
                "note": overall["note"] + " (No graded history in this category yet; "
                "stats are across all categories.)"}
    return {
        "scope": "none",
        "graded": 0,
        "note": "No graded forecast history exists yet. Anchor firmly on base rates "
                "and avoid probabilities beyond 0.10-0.90 without strong evidence.",
    }


def reliability_bins(
    pairs: Iterable[tuple[float, bool]],
    n_bins: int = 10,
) -> list[dict[str, float | int | None]]:
    if n_bins <= 0:
        raise ValueError("n_bins must be positive")
    bins: list[list[tuple[float, bool]]] = [[] for _ in range(n_bins)]
    for p, outcome in pairs:
        clipped = min(max(p, 0.0), 1.0)
        idx = min(int(clipped * n_bins), n_bins - 1)
        bins[idx].append((p, outcome))

    result: list[dict[str, float | int | None]] = []
    for idx, items in enumerate(bins):
        if not items:
            result.append(
                {
                    "bin": idx,
                    "count": 0,
                    "mean_probability": None,
                    "event_rate": None,
                }
            )
            continue
        result.append(
            {
                "bin": idx,
                "count": len(items),
                "mean_probability": sum(p for p, _ in items) / len(items),
                "event_rate": sum(1.0 if outcome else 0.0 for _, outcome in items) / len(items),
            }
        )
    return result

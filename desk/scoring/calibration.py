from __future__ import annotations

import math
from collections.abc import Iterable


def brier(p: float, outcome: bool) -> float:
    y = 1.0 if outcome else 0.0
    return (p - y) ** 2


def log_score(p: float, outcome: bool) -> float:
    clipped = min(max(p, 0.001), 0.999)
    return math.log(clipped if outcome else 1.0 - clipped)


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

from math import isfinite
from statistics import median

from app.schemas import MetricsIn


def _percentile(value: float, reference: list[float]) -> float:
    if not reference:
        return 50.0
    ordered = sorted(reference)
    if len(ordered) == 1 or ordered[0] == ordered[-1]:
        return 50.0 if value == ordered[0] else (100.0 if value > ordered[0] else 0.0)
    below = sum(item < value for item in ordered)
    equal = sum(item == value for item in ordered)
    return 100.0 * (below + 0.5 * equal) / len(ordered)


def performance_score(metrics: MetricsIn, baseline: list[MetricsIn]) -> float:
    """Return a bounded account/format-relative score robust to viral outliers."""
    engagement = (metrics.saves + metrics.shares) / max(metrics.reach, 1)
    reference_engagement = [
        (item.saves + item.shares) / max(item.reach, 1) for item in baseline
    ]
    completion = metrics.completion_rate
    reference_completion = [item.completion_rate for item in baseline]
    ctr = metrics.ctr
    reference_ctr = [item.ctr for item in baseline]
    reach = metrics.reach
    reference_reach = [item.reach for item in baseline]

    score = (
        0.4 * _percentile(engagement, reference_engagement)
        + 0.25 * _percentile(completion, reference_completion)
        + 0.2 * _percentile(ctr, reference_ctr)
        + 0.15 * _percentile(reach, reference_reach)
    )
    return round(max(0.0, min(100.0, score)), 2) if isfinite(score) else 50.0


def robust_center(values: list[float]) -> float:
    """Median is used for summaries so a single viral post cannot shift the baseline."""
    return median(values) if values else 0.0

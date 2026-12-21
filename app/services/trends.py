from datetime import datetime, timezone
from math import log1p

from app.schemas import TrendRecord


def normalize_trends(records: list[TrendRecord]) -> list[TrendRecord]:
    """Deduplicate active signals and rank by recency plus non-negative velocity."""
    now = datetime.now(timezone.utc)
    selected: dict[tuple[str, str, str], TrendRecord] = {}
    for record in records:
        if record.expires_at <= now:
            continue
        key = (record.platform, record.kind, record.identifier.casefold())
        previous = selected.get(key)
        if previous is None or record.fetched_at > previous.fetched_at:
            selected[key] = record

    def rank(item: TrendRecord) -> tuple[float, datetime]:
        age_hours = max(0.0, (now - item.fetched_at).total_seconds() / 3600)
        recency = 1.0 / (1.0 + age_hours)
        velocity = log1p(max(0.0, item.velocity))
        engagement = log1p(max(0.0, item.engagement_score))
        score = 0.3 * recency + 0.3 * velocity + 0.2 * engagement + 0.2 * item.niche_relevance
        return score, item.fetched_at

    return sorted(selected.values(), key=rank, reverse=True)

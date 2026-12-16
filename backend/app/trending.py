"""Cluster trending score based on independent source count plus recency."""
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Optional, Sequence

TRENDING_WINDOW_HOURS = 24
MIN_TRENDING_SOURCES = 2


def parse_timestamp(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = (
            value
            if isinstance(value, datetime)
            else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        )
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def independent_source_count(members: Sequence[Mapping[str, Any]]) -> int:
    """Count distinct normalized publisher sources in a cluster."""
    sources = {
        str(member.get("source") or "").strip().casefold()
        for member in members
        if str(member.get("source") or "").strip()
    }
    if sources:
        return len(sources)
    distinct_items = {
        str(member.get("id") or member.get("url") or index)
        for index, member in enumerate(members)
    }
    return len(distinct_items)


def cluster_trending_score(
    members: Sequence[Mapping[str, Any]],
    now: Optional[datetime] = None,
) -> float:
    """Rank clusters by independent source count plus a bounded recency term in (0, 1]."""
    if not members:
        return 0.0
    current = now or datetime.now(timezone.utc)
    sources = independent_source_count(members)
    timestamps = [
        parsed
        for parsed in (parse_timestamp(m.get("published_at") or m.get("created_at")) for m in members)
        if parsed is not None
    ]
    if timestamps:
        newest = max(timestamps)
        age_hours = max(0.0, (current - newest).total_seconds() / 3600.0)
    else:
        age_hours = 48.0
    recency = 1.0 / (1.0 + age_hours / 12.0)
    return round(float(sources) + recency, 6)


def is_high_trending(
    members: Sequence[Mapping[str, Any]],
    now: Optional[datetime] = None,
    min_sources: int = MIN_TRENDING_SOURCES,
    window_hours: int = TRENDING_WINDOW_HOURS,
) -> bool:
    """Return True when a cluster has enough independent recent sources."""
    if independent_source_count(members) < min_sources:
        return False
    current = now or datetime.now(timezone.utc)
    cutoff = current - timedelta(hours=window_hours)
    return any(
        (parsed := parse_timestamp(m.get("published_at") or m.get("created_at"))) is not None
        and parsed >= cutoff
        for m in members
    )

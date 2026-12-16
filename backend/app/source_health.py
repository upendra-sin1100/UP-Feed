"""Per-source fetch health tracking and 24-hour cooldown for repeatedly failing feeds."""
from datetime import datetime, timedelta, timezone
import logging
import threading
from typing import Any, Optional

logger = logging.getLogger(__name__)

SOURCE_HEALTH_TABLE = "upfeed_source_health"
FAILURE_SKIP_THRESHOLD = 3
SKIP_COOLDOWN_HOURS = 24
_health_lock = threading.Lock()


def load_skipped_sources(
    client: Any,
    now: Optional[datetime] = None,
) -> set[str]:
    """Return source keys whose skip_until timestamp is still in the future."""
    if not hasattr(client, "table"):
        return set()
    current_iso = (now or datetime.now(timezone.utc)).isoformat()
    try:
        rows = (
            client.table(SOURCE_HEALTH_TABLE)
            .select("source_key")
            .gt("skip_until", current_iso)
            .execute()
            .data
        )
        return {str(row["source_key"]) for row in rows if row.get("source_key")}
    except Exception:
        logger.warning("Could not load source health skip list", exc_info=True)
        return set()


def record_source_result(
    client: Any,
    source_key: str,
    source_type: str = "rss",
    article_count: int = 0,
    error: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Optional[dict[str, Any]]:
    """Log success/failure counts for a feed and apply a 24h skip after repeated failures."""
    if not hasattr(client, "table"):
        return None
    current = now or datetime.now(timezone.utc)
    current_iso = current.isoformat()

    with _health_lock:
        try:
            existing_rows = (
                client.table(SOURCE_HEALTH_TABLE)
                .select(
                    "source_key,consecutive_failures,total_successes,total_failures,last_success_at"
                )
                .eq("source_key", source_key)
                .limit(1)
                .execute()
                .data
            )
            existing = existing_rows[0] if existing_rows else {}
            prev_consecutive = int(existing.get("consecutive_failures") or 0)
            prev_successes = int(existing.get("total_successes") or 0)
            prev_failures = int(existing.get("total_failures") or 0)

            if error is None:
                payload = {
                    "source_key": source_key,
                    "source_type": source_type,
                    "consecutive_failures": 0,
                    "total_successes": prev_successes + 1,
                    "total_failures": prev_failures,
                    "last_article_count": max(0, int(article_count)),
                    "last_error": None,
                    "last_attempt_at": current_iso,
                    "last_success_at": current_iso,
                    "skip_until": None,
                }
            else:
                consecutive = prev_consecutive + 1
                skip_until = (
                    (current + timedelta(hours=SKIP_COOLDOWN_HOURS)).isoformat()
                    if consecutive >= FAILURE_SKIP_THRESHOLD
                    else None
                )
                payload = {
                    "source_key": source_key,
                    "source_type": source_type,
                    "consecutive_failures": consecutive,
                    "total_successes": prev_successes,
                    "total_failures": prev_failures + 1,
                    "last_article_count": 0,
                    "last_error": str(error)[:200],
                    "last_attempt_at": current_iso,
                    "last_success_at": existing.get("last_success_at"),
                    "skip_until": skip_until,
                }

            client.table(SOURCE_HEALTH_TABLE).upsert(
                payload,
                on_conflict="source_key",
            ).execute()
            return payload
        except Exception:
            logger.warning("Could not record source health for %s", source_key, exc_info=True)
            return None

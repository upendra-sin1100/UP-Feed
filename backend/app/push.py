"""Authenticated push subscriptions and bounded article notifications."""
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field

from .ingest import TABLE_NAME, _database_client
from .preferences import PREFERENCES_TABLE
from .saved import Identity, current_user, database
from .trending import cluster_trending_score, is_high_trending

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api")
SUBSCRIPTIONS_TABLE = "upfeed_push_subscriptions"
DELIVERIES_RPC = "upfeed_reserve_push_delivery"
DAILY_DELIVERY_LIMIT = 3
PUSH_TIMEOUT_SECONDS = 10
PAGE_SIZE = 1000


class PushKeys(BaseModel):
    model_config = ConfigDict(extra="forbid")

    p256dh: str = Field(min_length=1, max_length=512)
    auth: str = Field(min_length=1, max_length=512)


class PushSubscriptionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    endpoint: AnyHttpUrl = Field(max_length=2048)
    keys: PushKeys


@router.post("/push-subscriptions")
def save_push_subscription(
    request: PushSubscriptionRequest,
    user: Identity = Depends(current_user),
):
    rows = database(
        "POST",
        SUBSCRIPTIONS_TABLE,
        user,
        payload={
            "user_id": user.user_id,
            "endpoint": str(request.endpoint),
            "p256dh": request.keys.p256dh,
            "auth": request.keys.auth,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
        params={"on_conflict": "user_id,endpoint"},
        prefer="resolution=merge-duplicates,return=representation",
    )
    if not rows:
        raise HTTPException(503, "Could not save your notification subscription.")
    return {"status": "success", "data": {"subscribed": True}}


@router.delete("/push-subscriptions")
def delete_push_subscription(
    request: PushSubscriptionRequest,
    user: Identity = Depends(current_user),
):
    database(
        "DELETE",
        SUBSCRIPTIONS_TABLE,
        user,
        params={
            "user_id": f"eq.{user.user_id}",
            "endpoint": f"eq.{request.endpoint}",
        },
    )
    return {"status": "success", "data": {"subscribed": False}}


def _fetch_all(client: Any, table: str, fields: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        page = (
            client.table(table)
            .select(fields)
            .range(offset, offset + PAGE_SIZE - 1)
            .execute()
            .data
        )
        rows.extend(page)
        if len(page) < PAGE_SIZE:
            return rows
        offset += PAGE_SIZE


def _send_web_push(
    subscription: dict[str, Any],
    payload: dict[str, str],
    private_key: str,
    subject: str,
    timeout: float,
) -> None:
    from pywebpush import webpush

    webpush(
        subscription_info={
            "endpoint": subscription["endpoint"],
            "keys": {
                "p256dh": subscription["p256dh"],
                "auth": subscription["auth"],
            },
        },
        data=json.dumps(payload),
        vapid_private_key=private_key,
        vapid_claims={"sub": subject},
        timeout=timeout,
    )


def _response_status(error: Exception) -> Optional[int]:
    response = getattr(error, "response", None)
    status = getattr(response, "status_code", None)
    return status if isinstance(status, int) else None


def _cluster_members(client: Any, cluster_id: Any, cutoff: str) -> list[dict[str, Any]]:
    if not cluster_id:
        return []
    return (
        client.table(TABLE_NAME)
        .select("id,source,published_at,cluster_id")
        .eq("cluster_id", cluster_id)
        .gte("published_at", cutoff)
        .limit(50)
        .execute()
        .data
    )


def _reserve_delivery(client: Any, user_id: str, article_hash: str) -> bool:
    response = client.rpc(
        DELIVERIES_RPC,
        {"p_user_id": user_id, "p_article_hash": article_hash},
    ).execute()
    value = response.data
    if isinstance(value, list):
        return bool(value and value[0] is True)
    return value is True


def send_new_article_notifications(
    article_ids: list[str],
    deadline: Optional[float] = None,
    require_trending: bool = False,
) -> dict[str, Any]:
    """Send only to interested users, reserving at most three article alerts per UTC day."""
    summary: dict[str, Any] = {
        "status": "complete",
        "articles": 0,
        "matched_users": 0,
        "reserved": 0,
        "sent": 0,
        "failed": 0,
        "removed": 0,
        "rate_limited": 0,
    }
    if not article_ids:
        return summary

    public_key = os.getenv("VAPID_PUBLIC_KEY", "")
    private_key = os.getenv("VAPID_PRIVATE_KEY", "")
    subject = os.getenv("VAPID_SUBJECT", "")
    if not all((public_key, private_key, subject)):
        logger.warning("Push notifications skipped because VAPID settings are incomplete")
        summary["status"] = "skipped"
        summary["reason"] = "vapid_not_configured"
        return summary

    from .factcheck import CACHE_TABLE

    client = _database_client()
    articles = (
        client.table(TABLE_NAME)
        .select(
            "id,url,source,category,cluster_id,published_at,notification_title,notification_body"
        )
        .in_("id", article_ids)
        .execute()
        .data
    )
    summary["articles"] = len(articles)
    if not articles:
        return summary

    ids = [article["id"] for article in articles]
    cached = (
        client.table(CACHE_TABLE)
        .select("article_hash,result")
        .in_("article_hash", ids)
        .execute()
        .data
    )
    verdicts = {
        row["article_hash"]: row["result"]
        for row in cached
        if isinstance(row.get("result"), dict)
    }
    preferences = _fetch_all(
        client,
        PREFERENCES_TABLE,
        "user_id,interests,allow_unverified_push",
    )
    subscriptions = _fetch_all(
        client,
        SUBSCRIPTIONS_TABLE,
        "user_id,endpoint,p256dh,auth",
    )
    subscriptions_by_user: dict[str, list[dict[str, Any]]] = {}
    for subscription in subscriptions:
        subscriptions_by_user.setdefault(subscription["user_id"], []).append(subscription)
    preferences_by_user = {
        preference["user_id"]: preference
        for preference in preferences
        if isinstance(preference.get("interests"), list)
    }
    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(hours=24)).isoformat()
    trending_clusters: set[str] = set()
    cluster_scores: dict[str, float] = {}
    seen_clusters: set[str] = set()
    for article in articles:
        if deadline is not None and time.monotonic() >= deadline:
            break
        cluster_id = article.get("cluster_id")
        if cluster_id and cluster_id not in seen_clusters:
            seen_clusters.add(cluster_id)
            members = _cluster_members(client, cluster_id, cutoff)
            if not members:
                members = [a for a in articles if a.get("cluster_id") == cluster_id]
            cluster_scores[cluster_id] = cluster_trending_score(members, now=now)
            if is_high_trending(members, now=now):
                trending_clusters.add(cluster_id)

    prioritized_articles = sorted(
        articles,
        key=lambda article: (
            cluster_scores.get(article.get("cluster_id"), 0.0),
            str(article.get("published_at") or ""),
        ),
        reverse=True,
    )

    for article in prioritized_articles:
        if deadline is not None and time.monotonic() >= deadline:
            break
        cluster_id = article.get("cluster_id")
        cluster_is_trending = cluster_id in trending_clusters
        if require_trending and not cluster_is_trending:
            continue
        title = article.get("notification_title")
        body = article.get("notification_body")
        if (
            not isinstance(title, str)
            or not title.strip()
            or len(title.strip()) > 60
            or not isinstance(body, str)
            or not body.strip()
            or len(body.strip()) > 100
        ):
            logger.warning("Skipping article %s without validated notification copy", article["id"])
            continue
        factcheck = verdicts.get(article["id"])
        verdict = factcheck.get("verdict") if factcheck else "unverified"
        if verdict == "disputed":
            continue
        is_verified = verdict in {"verified", "reported"}

        for user_id, preference in preferences_by_user.items():
            if deadline is not None and time.monotonic() >= deadline:
                break
            interests = preference["interests"]
            matches_category = article.get("category") in interests
            matches_trending = cluster_is_trending and "trending" in interests
            if not (matches_category or matches_trending):
                continue
            if not is_verified and not preference.get("allow_unverified_push", False):
                continue
            user_subscriptions = subscriptions_by_user.get(user_id, [])
            if not user_subscriptions:
                continue
            summary["matched_users"] += 1

            try:
                reserved = _reserve_delivery(client, user_id, article["id"])
            except Exception as error:
                summary["failed"] += 1
                logger.warning(
                    "Could not reserve push delivery for user %s (%s)",
                    user_id,
                    type(error).__name__,
                )
                continue
            if not reserved:
                summary["rate_limited"] += 1
                continue
            summary["reserved"] += 1
            payload = {
                "title": title.strip(),
                "body": body.strip(),
                "url": article["url"],
            }
            user_sent = False
            for subscription in user_subscriptions:
                if deadline is not None and time.monotonic() >= deadline:
                    break
                timeout = PUSH_TIMEOUT_SECONDS
                if deadline is not None:
                    timeout = min(timeout, max(0.1, deadline - time.monotonic()))
                try:
                    _send_web_push(
                        subscription,
                        payload,
                        private_key,
                        subject,
                        timeout,
                    )
                    summary["sent"] += 1
                    user_sent = True
                except Exception as error:
                    status = _response_status(error)
                    if status in (404, 410):
                        try:
                            (
                                client.table(SUBSCRIPTIONS_TABLE)
                                .delete()
                                .eq("user_id", user_id)
                                .eq("endpoint", subscription["endpoint"])
                                .execute()
                            )
                            summary["removed"] += 1
                        except Exception as delete_error:
                            summary["failed"] += 1
                            logger.warning(
                                "Could not remove expired push subscription (%s)",
                                type(delete_error).__name__,
                            )
                    else:
                        summary["failed"] += 1
                        logger.warning(
                            "Push delivery failed with status %s (%s)",
                            status or "unknown",
                            type(error).__name__,
                        )
            if user_sent:
                logger.info("Push notification sent to user %s for article %s", user_id, article["id"])

    return summary

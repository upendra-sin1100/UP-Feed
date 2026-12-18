"""Authenticated push subscriptions and bounded article notifications."""
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
import requests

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
FCM_TIMEOUT_SECONDS = 6
FCM_DEVICES_TABLE = "upfeed_fcm_devices"
PAGE_SIZE = 1000


class PushKeys(BaseModel):
    model_config = ConfigDict(extra="forbid")

    p256dh: str = Field(min_length=1, max_length=512)
    auth: str = Field(min_length=1, max_length=512)


class PushSubscriptionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    endpoint: AnyHttpUrl = Field(max_length=2048)
    keys: PushKeys


class FcmDeviceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    token: str = Field(min_length=20, max_length=4096)
    platform: str = Field(default="android", pattern="^android$")


@router.get("/fcm-devices")
def get_fcm_devices(user: Identity = Depends(current_user)):
    rows = database(
        "GET", FCM_DEVICES_TABLE, user,
        params={"select": "id", "user_id": f"eq.{user.user_id}", "limit": "1"},
    )
    return {"status": "success", "data": {"enabled": bool(rows)}}


@router.post("/fcm-devices")
def save_fcm_device(request: FcmDeviceRequest, user: Identity = Depends(current_user)):
    rows = database(
        "POST", FCM_DEVICES_TABLE, user,
        payload={
            "user_id": user.user_id,
            "token": request.token,
            "platform": request.platform,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
        params={"on_conflict": "token"},
        prefer="resolution=merge-duplicates,return=representation",
    )
    if not rows:
        raise HTTPException(503, "Could not save this device's notification registration.")
    return {"status": "success", "data": {"enabled": True}}


@router.delete("/fcm-devices")
def delete_fcm_devices(request: FcmDeviceRequest | None = None, user: Identity = Depends(current_user)):
    params = {"user_id": f"eq.{user.user_id}"}
    if request is not None:
        params["token"] = f"eq.{request.token}"
    database("DELETE", FCM_DEVICES_TABLE, user, params=params)
    return {"status": "success", "data": {"enabled": False}}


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


def _load_fcm_credentials():
    raw = os.getenv("FCM_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw:
        return None
    try:
        from google.auth.transport.requests import Request
        from google.oauth2 import service_account

        info = json.loads(raw)
        credentials = service_account.Credentials.from_service_account_info(
            info,
            scopes=["https://www.googleapis.com/auth/firebase.messaging"],
        )
        return info["project_id"], credentials, Request
    except (ValueError, KeyError, TypeError, ImportError) as error:
        logger.warning("FCM is unavailable because service account settings are invalid (%s)", type(error).__name__)
        return None


def _send_fcm_notification(
    project_id: str,
    credentials: Any,
    request_factory: Any,
    token: str,
    payload: dict[str, str],
    timeout: float = FCM_TIMEOUT_SECONDS,
) -> None:
    if not credentials.valid:
        credentials.refresh(request_factory())
    response = requests.post(
        f"https://fcm.googleapis.com/v1/projects/{project_id}/messages:send",
        headers={"Authorization": f"Bearer {credentials.token}", "Content-Type": "application/json"},
        json={"message": {
            "token": token,
            "notification": {"title": payload["title"], "body": payload["body"]},
            "data": {"url": payload["url"]},
            "android": {"priority": "HIGH"},
        }},
        timeout=timeout,
    )
    if not response.ok:
        response.raise_for_status()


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
        "native_sent": 0,
        "native_failed": 0,
        "failed": 0,
        "removed": 0,
        "rate_limited": 0,
    }
    if not article_ids:
        return summary

    public_key = os.getenv("VAPID_PUBLIC_KEY", "")
    private_key = os.getenv("VAPID_PRIVATE_KEY", "")
    subject = os.getenv("VAPID_SUBJECT", "")
    web_push_enabled = all((public_key, private_key, subject))
    fcm_config = _load_fcm_credentials()
    if not web_push_enabled and fcm_config is None:
        logger.warning("Push notifications skipped because web push and FCM settings are incomplete")
        summary["status"] = "skipped"
        summary["reason"] = "push_not_configured"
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
    devices_by_user: dict[str, list[dict[str, Any]]] = {}
    if fcm_config is not None:
        for device in _fetch_all(client, FCM_DEVICES_TABLE, "user_id,token"):
            devices_by_user.setdefault(device["user_id"], []).append(device)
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
            user_devices = devices_by_user.get(user_id, [])
            if not user_subscriptions and not user_devices:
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
            for subscription in user_subscriptions if web_push_enabled else []:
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
            if fcm_config is not None:
                project_id, credentials, request_factory = fcm_config
                for device in user_devices:
                    if deadline is not None and time.monotonic() >= deadline:
                        break
                    timeout = FCM_TIMEOUT_SECONDS
                    if deadline is not None:
                        timeout = min(timeout, max(0.1, deadline - time.monotonic()))
                    try:
                        _send_fcm_notification(
                            project_id, credentials, request_factory, device["token"], payload, timeout
                        )
                        summary["sent"] += 1
                        summary["native_sent"] += 1
                        user_sent = True
                    except Exception as error:
                        summary["native_failed"] += 1
                        status = _response_status(error)
                        if status in (404, 410):
                            try:
                                client.table(FCM_DEVICES_TABLE).delete().eq("token", device["token"]).execute()
                            except Exception as delete_error:
                                logger.warning("Could not remove expired FCM device token (%s)", type(delete_error).__name__)
                        else:
                            logger.warning("FCM delivery failed with status %s (%s)", status or "unknown", type(error).__name__)
            if user_sent:
                logger.info("Push notification sent to user %s for article %s", user_id, article["id"])

    return summary

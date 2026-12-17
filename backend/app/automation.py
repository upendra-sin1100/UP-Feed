"""Secret-protected cron endpoints for ingest, classify, and fact-check jobs."""
import gc
import hmac
import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, TypedDict

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.security import HTTPAuthorizationCredentials

from .saved import bearer, current_user, database
from .trending import cluster_trending_score, independent_source_count

logger = logging.getLogger(__name__)
router = APIRouter()
_run_lock = threading.Lock()
PIPELINE_RUNS_TABLE = "upfeed_pipeline_runs"

DEFAULT_TIME_BUDGET_SECONDS = 120
MAX_TIME_BUDGET_SECONDS = 300
DEFAULT_INGEST_LIMIT = 25
DEFAULT_CLASSIFY_LIMIT = 4
DEFAULT_FACTCHECK_LIMIT = 2
DEFAULT_REPAIR_LIMIT = 3
MAX_INGEST_LIMIT = 100
MAX_CLASSIFY_LIMIT = 50
MAX_FACTCHECK_LIMIT = 10
MAX_REPAIR_LIMIT = 25
FACTCHECK_LOOKBACK_HOURS = 24
FACTCHECK_SCAN_LIMIT = 200
REPAIR_LIMIT = 3
REPAIR_SCAN_LIMIT = 100


class RunSettings(TypedDict):
    time_budget: int
    ingest_limit: int
    classify_limit: int
    factcheck_limit: int
    repair_limit: int
    categories: Optional[list[str]]


def _bounded_setting(name: str, default: int, maximum: int) -> int:
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    try:
        parsed = int(value)
    except ValueError as error:
        raise HTTPException(503, f"Invalid server setting: {name}") from error
    if not 1 <= parsed <= maximum:
        raise HTTPException(503, f"{name} must be between 1 and {maximum}")
    return parsed


def _run_settings() -> RunSettings:
    categories = os.getenv("CRON_INGEST_CATEGORIES", "").strip()
    repair_value = os.getenv("CRON_REPAIR_LIMIT")
    try:
        repair_limit = DEFAULT_REPAIR_LIMIT if repair_value is None or not repair_value.strip() else int(repair_value)
    except ValueError as error:
        raise HTTPException(503, "Invalid server setting: CRON_REPAIR_LIMIT") from error
    if repair_limit < 1:
        raise HTTPException(503, "CRON_REPAIR_LIMIT must be at least 1")
    return {
        "time_budget": _bounded_setting(
            "CRON_TIME_BUDGET_SECONDS",
            DEFAULT_TIME_BUDGET_SECONDS,
            MAX_TIME_BUDGET_SECONDS,
        ),
        "ingest_limit": _bounded_setting(
            "CRON_INGEST_LIMIT", DEFAULT_INGEST_LIMIT, MAX_INGEST_LIMIT
        ),
        "classify_limit": _bounded_setting(
            "CRON_CLASSIFY_LIMIT", DEFAULT_CLASSIFY_LIMIT, MAX_CLASSIFY_LIMIT
        ),
        "factcheck_limit": _bounded_setting(
            "CRON_FACTCHECK_LIMIT", DEFAULT_FACTCHECK_LIMIT, MAX_FACTCHECK_LIMIT
        ),
        "repair_limit": min(repair_limit, MAX_REPAIR_LIMIT),
        "categories": (
            [category.strip() for category in categories.split(",") if category.strip()]
            if categories
            else None
        ),
    }


def _check_cron_token(token: Optional[str]) -> None:
    expected = os.getenv("CRON_SECRET", "")
    if not expected:
        raise HTTPException(503, "Cron endpoint is not configured.")
    if not token or not hmac.compare_digest(
        expected.encode("utf-8"), token.encode("utf-8")
    ):
        raise HTTPException(403, "Invalid cron token.")


def _record_stage_error(summary: dict[str, Any], stage: str, error: Exception) -> None:
    logger.exception("Cron pipeline stage %s failed", stage)
    summary["errors"].append({"stage": stage, "error": type(error).__name__})


def _now() -> float:
    return time.monotonic()


def _budget_nearly_used(deadline: float, safety_margin: float) -> bool:
    return (deadline - _now()) <= safety_margin


def _factcheck_candidates(client: Any, limit: int, deadline: float) -> list[dict[str, Any]]:
    if time.monotonic() >= deadline:
        return []
    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(hours=FACTCHECK_LOOKBACK_HOURS)).isoformat()
    rows = (
        client.table("upfeed_articles")
        .select(
            "id,title,url,source,published_at,cluster_id,category,tags,summary_2_lines,text"
        )
        .gte("published_at", cutoff)
        .order("published_at", desc=True)
        .limit(FACTCHECK_SCAN_LIMIT)
        .execute()
        .data
    )
    classified = [
        row for row in rows
        if row.get("summary_2_lines") and row.get("cluster_id")
    ]
    if not classified:
        return []

    ids = [row["id"] for row in classified]
    cached_rows = (
        client.table("upfeed_factchecks")
        .select("article_hash")
        .in_("article_hash", ids)
        .execute()
        .data
    )
    cached_ids = {row["article_hash"] for row in cached_rows}

    all_clusters: dict[str, list[dict[str, Any]]] = {}
    for row in classified:
        all_clusters.setdefault(str(row["cluster_id"]), []).append(row)

    trending_clusters = [
        members for members in all_clusters.values()
        if independent_source_count(members) > 1
        and any(row["id"] not in cached_ids for row in members)
    ]

    selected = sorted(
        trending_clusters,
        key=lambda members: -cluster_trending_score(members, now=now),
    )[:limit]
    candidates = []
    for members in selected:
        uncached = [row for row in members if row["id"] not in cached_ids]
        article = dict(uncached[0])
        article["sort"] = "top"
        article["trending_score"] = cluster_trending_score(members, now=now)
        candidates.append(article)
    return candidates


def _run_stage(
    summary: dict[str, Any],
    stage: str,
    operation: Any,
    fallback: Any,
) -> Any:
    try:
        result = operation()
        summary[stage] = result
        return result
    except Exception as error:
        _record_stage_error(summary, stage, error)
        summary[stage] = fallback
        return fallback
    finally:
        gc.collect()


def _repair_existing_articles(
    client: Any,
    deadline: float,
    limit: int = REPAIR_LIMIT,
) -> dict[str, int]:
    """Repair a small set of incomplete articles and pre-version fact checks."""
    from .classify import CLASSIFICATION_LOGIC_VERSION, classify_article
    from .factcheck import CACHE_TABLE, FACTCHECK_LOGIC_VERSION, check_claim
    from .ingest import TABLE_NAME, _clean_image_url, _fetch_og_image
    from .publishers import canonical_article_url, rss_image_map

    rows = (
        client.table(TABLE_NAME)
        .select("id,title,url,source,image_url,summary_2_lines,text,cluster_id,category,tags,classification_version")
        .order("created_at", desc=True)
        .limit(REPAIR_SCAN_LIMIT)
        .execute()
        .data
    )
    cache_rows = (
        client.table(CACHE_TABLE)
        .select("article_hash,result")
        .limit(REPAIR_SCAN_LIMIT)
        .execute()
        .data
    )
    old_verdicts = {
        row.get("article_hash"): row.get("result") or {}
        for row in cache_rows
        if isinstance(row, dict)
        and isinstance(row.get("result"), dict)
        and row["result"].get("verdict") in {"verified", "reported", "unverified", "disputed"}
        and row["result"].get("logic_version") != FACTCHECK_LOGIC_VERSION
    }

    candidates = []
    for row in rows:
        article_id = row.get("id")
        needs_image = not row.get("image_url")
        needs_summary = row.get("summary_2_lines") is None
        tags = row.get("tags") if isinstance(row.get("tags"), list) else []
        title = str(row.get("title") or "").strip().casefold()
        has_title_prefix_tag = len(tags) == 1 and bool(str(tags[0]).strip()) and title.startswith(str(tags[0]).strip().casefold())
        needs_classification = row.get("classification_version") != CLASSIFICATION_LOGIC_VERSION
        needs_factcheck = article_id in old_verdicts
        if needs_image or needs_summary or needs_classification or has_title_prefix_tag or needs_factcheck:
            candidates.append((row, needs_image, needs_summary, needs_classification, has_title_prefix_tag, needs_factcheck))
    result = {"selected": 0, "images_filled": 0, "classified": 0, "factchecks": 0, "failed": 0}
    rss_images = rss_image_map({row.get("category") for row, *_ in candidates if row.get("category")}) if any(item[1] for item in candidates) else {}
    blocked_domains: set[str] = set()

    for row, needs_image, needs_summary, needs_classification, has_title_prefix_tag, needs_factcheck in candidates[:limit]:
        if time.monotonic() >= deadline:
            break
        result["selected"] += 1
        article_id = row.get("id")
        if needs_image:
            image = _clean_image_url(row.get("image_url"), row.get("url"))
            if not image:
                image = _clean_image_url(rss_images.get(canonical_article_url(row.get("url"))))
            if not image and isinstance(row.get("url"), str):
                image = _fetch_og_image(row["url"], deadline, blocked_domains)
            if image:
                client.table(TABLE_NAME).update({"image_url": image}).eq("id", article_id).execute()
                result["images_filled"] += 1

        if needs_summary or needs_classification or has_title_prefix_tag:
            classified = classify_article(row, deadline=deadline)
            if classified:
                if has_title_prefix_tag:
                    classified["tags"] = []
                client.table(TABLE_NAME).update(classified).eq("id", article_id).execute()
                result["classified"] += 1
            else:
                result["failed"] += 1

        if needs_factcheck and row.get("cluster_id"):
            article = dict(row)
            article["sort"] = "top"
            checked = check_claim(article, deadline=deadline, force=True)
            if checked is None:
                result["failed"] += 1
            elif checked.get("status") != "skipped":
                result["factchecks"] += 1
    return result


@router.post("/run")
def run_pipeline(x_cron_token: Optional[str] = Header(default=None, alias="X-Cron-Token")):
    _check_cron_token(x_cron_token)
    settings = _run_settings()
    if not _run_lock.acquire(blocking=False):
        raise HTTPException(409, "A cron pipeline run is already in progress.")

    started = _now()
    deadline = started + settings["time_budget"]
    safety_margin = min(5.0, settings["time_budget"] * 0.05)
    stopped_early = False
    summary: dict[str, Any] = {
        "status": "running",
        "time_budget_seconds": settings["time_budget"],
        "limits": {
            "ingest": settings["ingest_limit"],
            "classify": settings["classify_limit"],
            "factcheck": settings["factcheck_limit"],
        },
        "errors": [],
    }
    try:
        from .classify import classify_pending_articles
        from .factcheck import check_claim
        from .ingest import _database_client, cleanup_old_articles, ingest_articles

        if not _budget_nearly_used(deadline, safety_margin):
            _run_stage(
                summary,
                "retention",
                lambda: cleanup_old_articles(retention_days=7, client=_database_client()),
                {"deleted": 0, "retention_days": 7},
            )
        else:
            stopped_early = True
            summary["retention"] = {"skipped": "time budget exhausted"}

        if not _budget_nearly_used(deadline, safety_margin):
            _run_stage(
                summary,
                "ingest",
                lambda: ingest_articles(
                    categories=settings["categories"],
                    max_articles=settings["ingest_limit"],
                    deadline=deadline,
                ),
                {"fetched": 0, "skipped": 0, "inserted": 0, "clusters": 0},
            )
        else:
            stopped_early = True
            summary["ingest"] = {"skipped": "time budget exhausted"}

        classified_article_ids: list[str] = []
        if not _budget_nearly_used(deadline, safety_margin):
            classification = _run_stage(
                summary,
                "classify",
                lambda: classify_pending_articles(
                    batch_size=min(10, settings["classify_limit"]),
                    max_articles=settings["classify_limit"],
                    deadline=deadline,
                ),
                {"classified": 0, "failed": 0, "batches": 0, "article_ids": []},
            )
            article_ids = None
            if isinstance(classification, dict):
                if classification.get("stopped_early"):
                    stopped_early = True
                article_ids = classification.get("article_ids")
                if isinstance(article_ids, list):
                    classified_article_ids = [
                        article_id for article_id in article_ids
                        if isinstance(article_id, str)
                    ]
                summary["classify"] = {
                    key: value for key, value in classification.items()
                    if key != "article_ids"
                }
            del classification, article_ids
            gc.collect()
        else:
            stopped_early = True
            summary["classify"] = {"skipped": "time budget exhausted"}

        factcheck_summary = {"selected": 0, "checked": 0, "failed": 0}
        if not _budget_nearly_used(deadline, safety_margin):
            client = None
            candidates = []
            article = None
            result = None
            try:
                client = _database_client()
                candidates = _factcheck_candidates(
                    client, settings["factcheck_limit"], deadline
                )
                factcheck_summary["selected"] = len(candidates)
                for article in candidates:
                    if _budget_nearly_used(deadline, safety_margin):
                        stopped_early = True
                        break
                    result = check_claim(article, deadline=deadline)
                    if result is None:
                        factcheck_summary["failed"] += 1
                    elif result.get("status") != "skipped":
                        factcheck_summary["checked"] += 1
                summary["factcheck"] = factcheck_summary
            except Exception as error:
                _record_stage_error(summary, "factcheck", error)
                summary["factcheck"] = factcheck_summary
            finally:
                candidates.clear()
                client = None
                article = None
                result = None
                gc.collect()
        else:
            stopped_early = True
            summary["factcheck"] = {"skipped": "time budget exhausted"}

        if classified_article_ids and not _budget_nearly_used(deadline, safety_margin):
            from .push import send_new_article_notifications

            _run_stage(
                summary,
                "push",
                lambda: send_new_article_notifications(
                    classified_article_ids,
                    deadline=deadline,
                    require_trending=True,
                ),
                {"status": "failed", "sent": 0, "failed": len(classified_article_ids)},
            )
        elif not classified_article_ids:
            summary["push"] = {"status": "skipped", "reason": "no_new_classifications"}
        else:
            stopped_early = True
            summary["push"] = {"status": "skipped", "reason": "time_budget_exhausted"}

        if not _budget_nearly_used(deadline, safety_margin):
            _run_stage(
                summary,
                "repair",
                lambda: _repair_existing_articles(
                    _database_client(), deadline, limit=settings["repair_limit"]
                ),
                {"selected": 0, "images_filled": 0, "classified": 0, "factchecks": 0, "failed": 0},
            )
        else:
            stopped_early = True
            summary["repair"] = {"skipped": "time budget exhausted"}

        summary["elapsed_seconds"] = round(_now() - started, 2)
        summary["time_budget_exhausted"] = stopped_early or _budget_nearly_used(deadline, safety_margin)
        summary["status"] = (
            "partial" if summary["errors"] or summary["time_budget_exhausted"] else "complete"
        )
        _record_pipeline_run(summary)
        return summary
    finally:
        _run_lock.release()


def _record_pipeline_run(summary: dict[str, Any]) -> None:
    try:
        from .ingest import _database_client

        client = _database_client()
        if not hasattr(client, "table"):
            return
        ingest_info = summary.get("ingest") if isinstance(summary.get("ingest"), dict) else {}
        classify_info = summary.get("classify") if isinstance(summary.get("classify"), dict) else {}
        factcheck_info = summary.get("factcheck") if isinstance(summary.get("factcheck"), dict) else {}
        push_info = summary.get("push") if isinstance(summary.get("push"), dict) else {}
        retention_info = summary.get("retention") if isinstance(summary.get("retention"), dict) else {}
        now_iso = datetime.now(timezone.utc).isoformat()
        client.table(PIPELINE_RUNS_TABLE).insert({
            "status": str(summary.get("status") or "complete"),
            "finished_at": now_iso,
            "elapsed_seconds": summary.get("elapsed_seconds"),
            "ingested_count": int(ingest_info.get("inserted") or 0),
            "classified_count": int(classify_info.get("classified") or 0),
            "factchecked_count": int(factcheck_info.get("checked") or 0),
            "pushes_sent_count": int(push_info.get("sent") or 0),
            "deleted_count": int(retention_info.get("deleted") or 0),
            "errors": summary.get("errors") if isinstance(summary.get("errors"), list) else [],
        }).execute()
    except Exception:
        logger.warning("Could not record pipeline run summary", exc_info=True)


def _exact_count(query: Any) -> int:
    response = query.execute()
    count = getattr(response, "count", None)
    if isinstance(count, int):
        return count
    data = getattr(response, "data", None)
    return len(data) if isinstance(data, list) else 0


@router.get("/stats")
def get_stats(x_cron_token: Optional[str] = Header(default=None, alias="X-Cron-Token")):
    _check_cron_token(x_cron_token)
    try:
        from .factcheck import CACHE_TABLE
        from .ingest import TABLE_NAME, _database_client

        client = _database_client()
        ingested = _exact_count(
            client.table(TABLE_NAME).select("id", count="exact", head=True)
        )
        classified = _exact_count(
            client.table(TABLE_NAME)
            .select("id", count="exact", head=True)
            .not_.is_("category", "null")
        )
        fact_checked = _exact_count(
            client.table(CACHE_TABLE).select("article_hash", count="exact", head=True)
        )
        pushes_sent = _exact_count(
            client.table("upfeed_push_deliveries").select("article_hash", count="exact", head=True)
        )
        runs = (
            client.table(PIPELINE_RUNS_TABLE)
            .select("status,finished_at,errors")
            .order("finished_at", desc=True)
            .limit(1)
            .execute()
            .data
        )
        last_run = runs[0] if runs else None
        return {
            "ingested": ingested,
            "classified": classified,
            "fact_checked": fact_checked,
            "pushes_sent": pushes_sent,
            "last_run_time": last_run.get("finished_at") if last_run else None,
            "last_run_status": last_run.get("status") if last_run else None,
            "errors": last_run.get("errors", []) if last_run else [],
        }
    except Exception as error:
        logger.exception("Could not retrieve pipeline stats")
        raise HTTPException(503, "Pipeline stats are temporarily unavailable.") from error


@router.get("/articles")
def get_articles(
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer),
):
    try:
        from .preferences import ARTICLE_INTEREST_CATEGORIES, SUPPORTED_INTERESTS
        from .factcheck import CACHE_TABLE
        from .ingest import TABLE_NAME, _database_client

        client = _database_client()
        start = (page - 1) * limit
        interests = []
        if credentials:
            user = current_user(credentials)
            preference_rows = database(
                "GET",
                "upfeed_user_preferences",
                user,
                params={
                    "select": "interests",
                    "user_id": f"eq.{user.user_id}",
                },
            )
            if preference_rows and isinstance(preference_rows[0].get("interests"), list):
                interests = [
                    interest for interest in preference_rows[0]["interests"]
                    if interest in SUPPORTED_INTERESTS
                ]

        if interests:
            selected = set(interests)
            categories = [
                category for category in ARTICLE_INTEREST_CATEGORIES
                if category in selected
            ]
            rows = client.rpc(
                "upfeed_rank_articles",
                {
                    "p_categories": categories,
                    "p_include_trending": "trending" in selected,
                    "p_offset": start,
                    "p_limit": limit + 1,
                },
            ).execute().data
        else:
            rows = (
                client.table(TABLE_NAME)
                .select(
                    "id,title,url,image_url,source,published_at,category,tags,summary_2_lines"
                )
                .not_.is_("summary_2_lines", "null")
                .order("published_at", desc=True)
                .range(start, start + limit)
                .execute()
                .data
            )
        has_more = len(rows) > limit
        rows = rows[:limit]
        hashes = [row["id"] for row in rows]
        factchecks = {}
        if hashes:
            cached = (
                client.table(CACHE_TABLE)
                .select("article_hash,result")
                .in_("article_hash", hashes)
                .execute()
                .data
            )
            factchecks = {row["article_hash"]: row["result"] for row in cached}

        articles = []
        for row in rows:
            result = factchecks.get(row["id"]) or {}
            if not isinstance(result, dict):
                result = {}
            articles.append({
                "id": row["id"],
                "title": row["title"],
                "url": row["url"],
                "image_url": row.get("image_url"),
                "source": row["source"],
                "published_at": row["published_at"],
                "category": row["category"],
                "summary": row["summary_2_lines"],
                "tags": row["tags"] or [],
                "verdict": result.get("verdict"),
                "confidence": result.get("confidence"),
                "reasons": result.get("reasons") if isinstance(result.get("reasons"), list) else [],
                "sources": result.get("sources") if isinstance(result.get("sources"), list) else [],
            })
        return {
            "status": "success",
            "data": articles,
            "has_more": has_more,
            "next_page": page + 1 if has_more else None,
        }
    except Exception as error:
        logger.exception("Could not retrieve classified articles")
        raise HTTPException(503, "Articles are temporarily unavailable.") from error

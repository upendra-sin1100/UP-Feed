"""Fetch, deduplicate, cluster, and store publisher news articles."""
import hashlib
import logging
import math
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from itertools import chain
from pathlib import Path
import time
from typing import Any, Mapping, Optional, Sequence
import unicodedata
from urllib.parse import urljoin, urlsplit
from uuid import uuid4

from bs4 import BeautifulSoup
import numpy as np
from dotenv import load_dotenv
import requests
from supabase import Client, create_client

from .publishers import fetch_publisher_feeds
from .reader import validate_url
from .source_health import load_skipped_sources, record_source_result

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

logger = logging.getLogger(__name__)

TABLE_NAME = "upfeed_articles"
EMBEDDING_DIMENSION = 384
ENCODING_BATCH_SIZE = 25
DB_MATCH_BATCH_SIZE = 25
DB_BATCH_SIZE = 25


def _configured_similarity_threshold() -> float:
    value = os.getenv("ARTICLE_SIMILARITY_THRESHOLD", "0.72")
    try:
        threshold = float(value)
    except ValueError as error:
        raise RuntimeError(
            "ARTICLE_SIMILARITY_THRESHOLD must be a number from 0 to 1."
        ) from error
    if not math.isfinite(threshold) or not 0 <= threshold <= 1:
        raise RuntimeError("ARTICLE_SIMILARITY_THRESHOLD must be a number from 0 to 1.")
    return threshold


SIMILARITY_THRESHOLD = _configured_similarity_threshold()


def _database_client() -> Client:
    url = os.getenv("SUPABASE_URL") or os.getenv("VITE_SUPABASE_URL")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY")
    if not url or not key:
        raise RuntimeError(
            "Set SUPABASE_URL and the backend-only SUPABASE_SERVICE_ROLE_KEY "
            "before running ingestion."
        )
    return create_client(url, key)


def _category_sources(
    categories: Optional[Sequence[str]] = None,
    deadline: Optional[float] = None,
    client: Optional[Client] = None,
) -> list[dict[str, Any]]:
    from .main import CATEGORY_MAP, _fetch_gnews, _fetch_newsapi

    selected = list(categories) if categories is not None else list(CATEGORY_MAP)
    skipped_sources = load_skipped_sources(client) if client is not None else set()

    def on_rss_result(feed_url: str, count: int, error: Optional[str]) -> None:
        if client is not None:
            record_source_result(client, feed_url, "rss", count, error)

    articles: list[dict[str, Any]] = []
    for category in selected:
        if deadline is not None and time.monotonic() >= deadline:
            logger.warning("Ingestion source fetch stopped at the run deadline")
            break
        if category not in CATEGORY_MAP:
            raise ValueError(f"Unknown news category: {category}")
        sources = (
            (f"newsapi:{category}", "newsapi", lambda category=category: _fetch_newsapi(category, page=1, page_size=100)),
            (f"gnews:{category}", "gnews", lambda category=category: _fetch_gnews(category, page=1)),
            (
                None,
                "rss",
                lambda category=category: fetch_publisher_feeds(
                    category.replace("-", " "),
                    skip_urls=skipped_sources,
                    on_result=on_rss_result if client is not None else None,
                ),
            ),
        )
        for source_key, source_type, fetch in sources:
            if deadline is not None and time.monotonic() >= deadline:
                logger.warning("Ingestion source fetch stopped at the run deadline")
                return articles
            if source_key and source_key in skipped_sources:
                continue
            try:
                fetched = fetch()
                articles.extend(fetched)
                if source_key and client is not None:
                    record_source_result(client, source_key, source_type, len(fetched), None)
            except Exception as error:
                logger.exception("A news source failed while fetching %s", category)
                if source_key and client is not None:
                    record_source_result(client, source_key, source_type, 0, type(error).__name__)
    return articles


def _parse_published_at(value: Any) -> Optional[str]:
    if not value:
        return None
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(
            str(value).replace("Z", "+00:00")
        )
    except (TypeError, ValueError):
        try:
            from email.utils import parsedate_to_datetime

            parsed = parsedate_to_datetime(str(value))
        except (TypeError, ValueError, OverflowError):
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat()


def _is_http_url(url: str) -> bool:
    try:
        parsed_url = urlsplit(url)
    except ValueError:
        return False
    return parsed_url.scheme in ("http", "https") and bool(parsed_url.netloc)


def _clean_image_url(value: Any, base_url: Optional[str] = None) -> Optional[str]:
    if not isinstance(value, str) or not value.strip():
        return None
    candidate = value.strip()
    if base_url:
        candidate = urljoin(base_url, candidate)
    return candidate if _is_http_url(candidate) and urlsplit(candidate).scheme == "https" else None


def _rss_image(raw: Mapping[str, Any], base_url: str) -> Optional[str]:
    candidates: list[tuple[int, str]] = []
    for key in ("media_thumbnail", "media:thumbnail", "media_content", "media:content", "enclosures", "enclosure"):
        values = raw.get(key) or []
        if isinstance(values, Mapping):
            values = [values]
        elif isinstance(values, str):
            values = [{"url": values}]
        for item in values:
            if not isinstance(item, Mapping):
                continue
            url = item.get("url") or item.get("href")
            typ = str(item.get("type") or item.get("medium") or "").lower()
            if key.startswith("enclosure") and not typ.startswith("image/"):
                continue
            cleaned = _clean_image_url(url, base_url)
            if cleaned:
                try:
                    width = int(item.get("width") or 0)
                    height = int(item.get("height") or 0)
                    size = width * height if height else width
                except (TypeError, ValueError):
                    size = 0
                candidates.append((size, cleaned))
    desc = raw.get("description") or ""
    soup = BeautifulSoup(desc, "html.parser")
    img = soup.find("img")
    if img and img.get("src"):
        cleaned = _clean_image_url(img["src"], base_url)
        if cleaned:
            candidates.append((0, cleaned))
    return max(candidates, default=(0, None), key=lambda item: item[0])[1]


def _fetch_og_image(
    url: str,
    deadline: Optional[float] = None,
    blocked_domains: Optional[set[str]] = None,
) -> Optional[str]:
    """Fetch og:image (or twitter:image) from the article page when feed media is missing."""
    timeout = 4.0
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0.2:
            return None
        timeout = min(timeout, remaining)
    try:
        domain = (urlsplit(url).hostname or "").casefold().removeprefix("www.")
    except ValueError:
        return None
    if blocked_domains is not None and domain in blocked_domains:
        return None
    try:
        validate_url(url)
        response = requests.get(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; UpFeed/1.0)",
                "Accept": "text/html,application/xhtml+xml",
            },
            timeout=timeout,
            allow_redirects=True,
        )
        response.raise_for_status()
        if "html" not in response.headers.get("Content-Type", "").lower():
            return None
        soup = BeautifulSoup(response.content[:262144], "html.parser")
        for attr_key, attr_val in (
            ("property", "og:image"),
            ("name", "og:image"),
            ("name", "twitter:image"),
            ("property", "twitter:image"),
            ("name", "twitter:image:src"),
        ):
            tag = soup.find("meta", attrs={attr_key: attr_val})
            if tag and tag.get("content"):
                cleaned = _clean_image_url(tag["content"], base_url=response.url or url)
                if cleaned:
                    return cleaned
    except requests.HTTPError as error:
        response = error.response
        if blocked_domains is not None and response is not None and response.status_code == 403 and domain:
            blocked_domains.add(domain)
        return None
    except Exception:
        return None
    return None


def normalize_article(article: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """Return one article in the storage shape, or None if required fields are missing."""
    url = article.get("url") or article.get("id")
    title = article.get("title")
    if not isinstance(url, str) or not url.strip() or not isinstance(title, str) or not title.strip():
        return None

    url = url.strip()
    if not _is_http_url(url):
        return None
    description = article.get("description")
    fallback = description.strip() if isinstance(description, str) else ""
    return {
        "id": hashlib.sha256(url.encode("utf-8")).hexdigest(),
        "title": title.strip(),
        "url": url,
        "image_url": _clean_image_url(article.get("image_url"), base_url=url),
        "source": str(article.get("source") or "Unknown").strip(),
        "published_at": _parse_published_at(article.get("published_at")),
        "text": fallback,
    }


def _metadata(article: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """Build the canonical fields without fetching the article body yet."""
    url = article.get("url") or article.get("id")
    title = article.get("title")
    if not isinstance(url, str) or not url.strip() or not isinstance(title, str) or not title.strip():
        return None
    url = url.strip()
    if not _is_http_url(url):
        return None
    parsed = urlsplit(url)
    host = (parsed.hostname or "").casefold().removeprefix("www.")
    path = parsed.path.casefold()
    if host == "theguardian.com" or host.endswith(".theguardian.com"):
        if "/thefilter/" in path or "/thefilter-us/" in path:
            return None
    return {
        "id": hashlib.sha256(url.encode("utf-8")).hexdigest(),
        "title": title.strip(),
        "url": url,
        "image_url": _clean_image_url(article.get("image_url"), base_url=url) or _rss_image(article, url),
        "source": str(article.get("source") or "Unknown").strip(),
        "published_at": _parse_published_at(article.get("published_at")),
        "text": "",
    }


def _existing_ids(client: Client, article_ids: Sequence[str]) -> set[str]:
    found: set[str] = set()
    for start in range(0, len(article_ids), DB_BATCH_SIZE):
        batch = article_ids[start : start + DB_BATCH_SIZE]
        response = (
            client.table(TABLE_NAME)
            .select("id")
            .in_("id", batch)
            .execute()
        )
        found.update(row["id"] for row in response.data)
    return found


def _encode_titles(titles: Sequence[str]) -> np.ndarray:
    embeddings = np.zeros((len(titles), EMBEDDING_DIMENSION), dtype=np.float32)
    for batch_start in range(0, len(titles), ENCODING_BATCH_SIZE):
        batch_end = min(batch_start + ENCODING_BATCH_SIZE, len(titles))
        for row_index in range(batch_start, batch_end):
            normalized = unicodedata.normalize("NFKC", titles[row_index]).casefold()
            words = re.findall(r"\w+", normalized, flags=re.UNICODE)
            vector = embeddings[row_index]
            for feature in chain(
                (f"u:{word}" for word in words),
                (f"b:{first} {second}" for first, second in zip(words, words[1:])),
            ):
                digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
                index = int.from_bytes(digest[:4], "little") % EMBEDDING_DIMENSION
                vector[index] += 1.0 if digest[4] & 1 else -1.0
            norm = float(np.linalg.norm(vector))
            if norm:
                vector /= norm
    return embeddings


def _vector_literal(vector: np.ndarray) -> str:
    return "[" + ",".join(str(float(value)) for value in vector) + "]"


def _database_matches(client: Client, embeddings: np.ndarray) -> dict[int, tuple[str, float]]:
    matches = {}
    for start in range(0, len(embeddings), DB_MATCH_BATCH_SIZE):
        batch = embeddings[start : start + DB_MATCH_BATCH_SIZE]
        query = [
            {"index": start + offset, "embedding": _vector_literal(vector)}
            for offset, vector in enumerate(batch)
        ]
        response = client.rpc(
            "match_upfeed_article_clusters",
            {
                "query_embeddings": query,
                "similarity_threshold": SIMILARITY_THRESHOLD,
            },
        ).execute()
        for row in response.data:
            if row.get("cluster_id") is not None and row.get("similarity") is not None:
                matches[int(row["query_index"])] = (
                    str(row["cluster_id"]),
                    float(row["similarity"]),
                )
        del batch, query, response
    return matches


def _assign_clusters(
    embeddings: np.ndarray,
    database_matches: Mapping[int, tuple[str, float]],
) -> list[str]:
    clusters: list[str] = []
    for index, embedding in enumerate(embeddings):
        best_cluster: Optional[str] = None
        best_similarity = SIMILARITY_THRESHOLD
        database_match = database_matches.get(index)
        if database_match and database_match[1] >= best_similarity:
            best_cluster, best_similarity = database_match

        if index:
            similarities = embeddings[:index] @ embedding
            nearest_index = int(np.argmax(similarities))
            nearest_similarity = float(similarities[nearest_index])
            if nearest_similarity >= best_similarity:
                best_cluster = clusters[nearest_index]

        clusters.append(best_cluster or str(uuid4()))
    return clusters


def _insert_articles(client: Client, rows: Sequence[Mapping[str, Any]]) -> int:
    inserted = 0
    for start in range(0, len(rows), DB_BATCH_SIZE):
        batch = rows[start : start + DB_BATCH_SIZE]
        response = (
            client.table(TABLE_NAME)
            .upsert(batch, on_conflict="id", ignore_duplicates=True)
            .execute()
        )
        inserted += len(response.data)
    return inserted


def ingest_articles(
    categories: Optional[Sequence[str]] = None,
    max_articles: Optional[int] = None,
    deadline: Optional[float] = None,
) -> dict[str, int]:
    """Ingest existing news sources; requires the migration and a service-role key."""
    if max_articles is not None and max_articles < 0:
        raise ValueError("max_articles cannot be negative")
    client = _database_client()
    raw_articles = (
        _category_sources(categories, deadline, client=client)
        if hasattr(client, "table")
        else _category_sources(categories, deadline)
    )
    fetched_count = len(raw_articles)

    unique_metadata: dict[str, dict[str, Any]] = {}
    for raw in raw_articles:
        article = _metadata(raw)
        if article:
            unique_metadata.setdefault(article["id"], article)

    existing = _existing_ids(client, list(unique_metadata))
    new_articles = []
    for article_id, article in unique_metadata.items():
        if max_articles is not None and len(new_articles) >= max_articles:
            break
        if article_id not in existing:
            new_articles.append(article)
    if not new_articles:
        return {
            "fetched": fetched_count,
            "skipped": fetched_count,
            "inserted": 0,
            "clusters": 0,
        }

    selected_urls = {article["url"] for article in new_articles}
    source_by_url: dict[str, Mapping[str, Any]] = {}
    for raw in raw_articles:
        source_url = raw.get("url") or raw.get("id")
        if isinstance(source_url, str) and source_url.strip() in selected_urls:
            source_by_url.setdefault(source_url.strip(), {
                "description": raw.get("description"),
                "image_url": raw.get("image_url"),
                "media_thumbnail": raw.get("media_thumbnail") or raw.get("media:thumbnail"),
                "media_content": raw.get("media_content") or raw.get("media:content"),
                "enclosures": raw.get("enclosures") or raw.get("enclosure"),
            })
    del raw_articles, unique_metadata, existing, selected_urls

    ready_articles = []
    for article in new_articles:
        if deadline is not None and time.monotonic() >= deadline:
            logger.warning("Ingestion article processing stopped at the run deadline")
            break
        raw = source_by_url[article["url"]]
        description = raw.get("description")
        article["text"] = description.strip() if isinstance(description, str) else ""
        if not article.get("image_url"):
            article["image_url"] = _clean_image_url(raw.get("image_url"), base_url=article["url"])
        ready_articles.append(article)
    del source_by_url

    missing_images = [a for a in ready_articles if not a.get("image_url")][:5]
    if missing_images and (deadline is None or time.monotonic() < deadline):
        with ThreadPoolExecutor(max_workers=3) as executor:
            futures = {
                executor.submit(_fetch_og_image, article["url"], deadline): article
                for article in missing_images
            }
            for future, article in futures.items():
                try:
                    og_image = future.result()
                except Exception:
                    og_image = None
                if og_image:
                    article["image_url"] = og_image

    new_articles = ready_articles
    del ready_articles
    if not new_articles:
        return {
            "fetched": fetched_count,
            "skipped": fetched_count,
            "inserted": 0,
            "clusters": 0,
        }

    embeddings = _encode_titles([article["title"] for article in new_articles])
    if deadline is not None and time.monotonic() >= deadline:
        logger.warning("Ingestion stopped before database matching at the run deadline")
        return {
            "fetched": fetched_count,
            "skipped": fetched_count,
            "inserted": 0,
            "clusters": 0,
        }
    database_matches = _database_matches(client, embeddings)
    if deadline is not None and time.monotonic() >= deadline:
        logger.warning("Ingestion stopped before writing at the run deadline")
        return {
            "fetched": fetched_count,
            "skipped": fetched_count,
            "inserted": 0,
            "clusters": 0,
        }
    clusters = _assign_clusters(embeddings, database_matches)
    inserted = 0
    for start in range(0, len(new_articles), DB_BATCH_SIZE):
        end = start + DB_BATCH_SIZE
        rows = [
            {
                **new_articles[index],
                "cluster_id": clusters[index],
                "embedding": _vector_literal(embeddings[index]),
            }
            for index in range(start, min(end, len(new_articles)))
        ]
        inserted += _insert_articles(client, rows)
        del rows

    logger.info(
        "Ingested %d articles (%d skipped, %d clusters)",
        inserted,
        fetched_count - inserted,
        len(set(clusters)),
    )
    return {
        "fetched": fetched_count,
        "skipped": fetched_count - inserted,
        "inserted": inserted,
        "clusters": len(set(clusters)),
    }


def cleanup_old_articles(
    retention_days: int = 7,
    client: Optional[Client] = None,
) -> dict[str, int]:
    """Delete ingested articles older than retention_days unless saved by a user."""
    if retention_days < 1:
        raise ValueError("retention_days must be at least 1")
    db = client if client is not None else _database_client()
    if not hasattr(db, "rpc"):
        return {"deleted": 0, "retention_days": retention_days}
    response = db.rpc(
        "upfeed_cleanup_old_articles",
        {"p_retention_days": retention_days},
    ).execute()
    deleted = response.data
    if isinstance(deleted, list):
        deleted = deleted[0] if deleted else 0
    return {
        "deleted": int(deleted or 0),
        "retention_days": retention_days,
    }


if __name__ == "__main__":
    result = ingest_articles()
    print(result)

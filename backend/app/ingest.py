"""Fetch, deduplicate, cluster, and store publisher news articles."""
import hashlib
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import time
from typing import Any, Mapping, Optional, Sequence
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
EMBEDDING_MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"
EMBEDDING_DIMENSION = 384
SIMILARITY_THRESHOLD = 0.84
DB_BATCH_SIZE = 100

_embedding_model: Any = None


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
    return candidate if _is_http_url(candidate) else None


def _fetch_og_image(url: str, deadline: Optional[float] = None) -> Optional[str]:
    """Fetch og:image (or twitter:image) from the article page when feed media is missing."""
    timeout = 4.0
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0.2:
            return None
        timeout = min(timeout, remaining)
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
    return {
        "id": hashlib.sha256(url.encode("utf-8")).hexdigest(),
        "title": title.strip(),
        "url": url,
        "image_url": _clean_image_url(article.get("image_url"), base_url=url),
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


def _get_embedding_model() -> Any:
    global _embedding_model
    if _embedding_model is None:
        from sentence_transformers import SentenceTransformer

        _embedding_model = SentenceTransformer(EMBEDDING_MODEL_NAME)
    return _embedding_model


def _encode_titles(titles: Sequence[str]) -> np.ndarray:
    vectors = _get_embedding_model().encode(
        list(titles),
        convert_to_numpy=True,
        normalize_embeddings=True,
        show_progress_bar=False,
    )
    embeddings = np.asarray(vectors, dtype=np.float32)
    if embeddings.shape != (len(titles), EMBEDDING_DIMENSION):
        raise ValueError(
            f"Embedding model returned shape {embeddings.shape}; expected "
            f"({len(titles)}, {EMBEDDING_DIMENSION})."
        )
    return embeddings


def _vector_literal(vector: np.ndarray) -> str:
    return "[" + ",".join(str(float(value)) for value in vector) + "]"


def _database_matches(client: Client, embeddings: np.ndarray) -> dict[int, tuple[str, float]]:
    query = [
        {"index": index, "embedding": _vector_literal(vector)}
        for index, vector in enumerate(embeddings)
    ]
    response = client.rpc(
        "match_upfeed_article_clusters",
        {
            "query_embeddings": query,
            "similarity_threshold": SIMILARITY_THRESHOLD,
        },
    ).execute()
    matches = {}
    for row in response.data:
        if row.get("cluster_id") is not None and row.get("similarity") is not None:
            matches[int(row["query_index"])] = (
                str(row["cluster_id"]),
                float(row["similarity"]),
            )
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
        batch = list(rows[start : start + DB_BATCH_SIZE])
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

    unique_metadata: dict[str, dict[str, Any]] = {}
    for raw in raw_articles:
        article = _metadata(raw)
        if article:
            unique_metadata.setdefault(article["id"], article)

    existing = _existing_ids(client, list(unique_metadata))
    new_articles = [
        article for article_id, article in unique_metadata.items()
        if article_id not in existing
    ]
    if max_articles is not None:
        new_articles = new_articles[:max_articles]
    if not new_articles:
        return {
            "fetched": len(raw_articles),
            "skipped": len(raw_articles),
            "inserted": 0,
            "clusters": 0,
        }

    source_by_url: dict[str, Mapping[str, Any]] = {}
    for raw in raw_articles:
        source_url = raw.get("url") or raw.get("id")
        if isinstance(source_url, str):
            source_by_url.setdefault(source_url.strip(), raw)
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

    missing_images = [a for a in ready_articles if not a.get("image_url")]
    if missing_images and (deadline is None or time.monotonic() < deadline):
        with ThreadPoolExecutor(max_workers=5) as executor:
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
    if not new_articles:
        return {
            "fetched": len(raw_articles),
            "skipped": len(raw_articles),
            "inserted": 0,
            "clusters": 0,
        }

    embeddings = _encode_titles([article["title"] for article in new_articles])
    if deadline is not None and time.monotonic() >= deadline:
        logger.warning("Ingestion stopped before database matching at the run deadline")
        return {
            "fetched": len(raw_articles),
            "skipped": len(raw_articles),
            "inserted": 0,
            "clusters": 0,
        }
    database_matches = _database_matches(client, embeddings)
    if deadline is not None and time.monotonic() >= deadline:
        logger.warning("Ingestion stopped before writing at the run deadline")
        return {
            "fetched": len(raw_articles),
            "skipped": len(raw_articles),
            "inserted": 0,
            "clusters": 0,
        }
    clusters = _assign_clusters(embeddings, database_matches)
    rows = [
        {
            **article,
            "cluster_id": cluster_id,
            "embedding": _vector_literal(embedding),
        }
        for article, cluster_id, embedding in zip(new_articles, clusters, embeddings)
    ]
    inserted = _insert_articles(client, rows)

    logger.info(
        "Ingested %d articles (%d skipped, %d clusters)",
        inserted,
        len(raw_articles) - inserted,
        len(set(clusters)),
    )
    return {
        "fetched": len(raw_articles),
        "skipped": len(raw_articles) - inserted,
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

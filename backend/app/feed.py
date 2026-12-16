"""Short-lived, stable editions: scrolling never reshuffles a reader's feed."""
from collections import OrderedDict
from datetime import datetime, timezone
import hashlib
from threading import RLock
from time import monotonic
from uuid import uuid4
import re
from fastapi import HTTPException

FRESH_SECONDS = 300
EDITION_SECONDS = 1800
MAX_EDITIONS = 128
_editions = OrderedDict()
_lock = RLock()


from .publishers import fetch_publisher_feeds as fetch_rss


def url_hash(url):
    return hashlib.sha256(url.strip().encode('utf-8')).hexdigest()


def _is_sha256(value):
    return isinstance(value, str) and bool(re.fullmatch(r'[0-9a-fA-F]{64}', value))


def edition(scope, fetcher, page=1, limit=20, after=None, refresh=False, latest=False, allow_empty=False):
    now = monotonic()
    with _lock:
        for key in list(_editions):
            if now - _editions[key]['created'] > EDITION_SECONDS:
                del _editions[key]
        if after:
            entry = _editions.get(after)
            if not entry or entry['scope'] != scope or entry['limit'] != limit:
                raise HTTPException(410, 'This edition expired. Refresh to load the latest stories.')
            token = after
            cached = True
        else:
            if page != 1:
                raise HTTPException(400, 'Pass next_after to continue this edition.')
            found = next(((k, v) for k, v in reversed(_editions.items())
                if v['scope'] == scope and v['limit'] == limit and now - v['created'] < FRESH_SECONDS), None)
            token, entry = found if found and not refresh else (None, None)
            cached = entry is not None
    if entry is None:
        articles = fetcher()
        seen_hashes, seen_clusters, seen_titles, unique = set(), set(), set(), []
        for article in articles:
            url = article.get('url')
            title = re.sub(r'\W+', ' ', article.get('title', '').lower()).strip()
            if not isinstance(url, str) or not url.strip() or not title:
                continue
            item_hash = url_hash(url)
            raw_id = article.get('id')
            alt_hash = raw_id.lower() if _is_sha256(raw_id) else None
            cluster_id = article.get('cluster_id')
            cluster_key = str(cluster_id).strip() if cluster_id else None
            if (
                item_hash in seen_hashes
                or (alt_hash and alt_hash in seen_hashes)
                or (cluster_key and cluster_key in seen_clusters)
                or title in seen_titles
            ):
                continue
            seen_hashes.add(item_hash)
            if alt_hash:
                seen_hashes.add(alt_hash)
            if cluster_key:
                seen_clusters.add(cluster_key)
            seen_titles.add(title)
            cleaned = dict(article)
            cleaned['_pipeline'] = bool(cleaned.get('_pipeline'))
            unique.append(cleaned)
        if not unique and not allow_empty:
            raise HTTPException(503, 'News sources are temporarily unavailable. Please try again.')
        if latest:
            def sort_key(article):
                try:
                    ts = datetime.fromisoformat((article.get('published_at') or '').replace('Z', '+00:00')).timestamp()
                except (ValueError, TypeError):
                    ts = 0
                return (0 if article.get('_pipeline') else 1, -ts)
            unique.sort(key=sort_key)
        else:
            unique.sort(key=lambda article: 0 if article.get('_pipeline') else 1)
        for article in unique:
            article.pop('_pipeline', None)
        token = uuid4().hex
        entry = dict(scope=scope, limit=limit, created=monotonic(), articles=unique,
            updated_at=datetime.now(timezone.utc).isoformat())
        with _lock:
            _editions[token] = entry
            while len(_editions) > MAX_EDITIONS:
                _editions.popitem(last=False)
    start = (page - 1) * limit
    more = start + limit < len(entry['articles'])
    return dict(status='success', data=entry['articles'][start:start + limit],
        has_more=more, next_page=page + 1 if more else None,
        next_after=token if more else None, from_cache=cached, updated_at=entry['updated_at'])

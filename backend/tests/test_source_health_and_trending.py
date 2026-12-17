import test_safety
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import requests

from app import publishers, source_health, trending


class FakeHealthQuery:
    def __init__(self, client, table):
        self.client = client
        self.table_name = table
        self.filters = []
        self.upsert_payload = None

    def select(self, *_args):
        return self

    def eq(self, field, value):
        self.filters.append((field, "eq", value))
        return self

    def gt(self, field, value):
        self.filters.append((field, "gt", value))
        return self

    def limit(self, _value):
        return self

    def upsert(self, payload, **_kwargs):
        self.upsert_payload = dict(payload)
        return self

    def execute(self):
        rows = self.client.rows
        if self.upsert_payload is not None:
            rows[self.upsert_payload["source_key"]] = self.upsert_payload
            return SimpleNamespace(data=[self.upsert_payload])
        matched = []
        for row in rows.values():
            ok = True
            for field, op, val in self.filters:
                current = row.get(field)
                if op == "eq" and current != val:
                    ok = False
                elif op == "gt" and (not current or current <= val):
                    ok = False
            if ok:
                matched.append(row)
        return SimpleNamespace(data=matched)


class FakeHealthClient:
    def __init__(self):
        self.rows = {}

    def table(self, name):
        return FakeHealthQuery(self, name)


class TrendingAndHealthTests(unittest.TestCase):
    def test_trending_score_ranks_independent_sources_plus_recency(self):
        now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
        duplicate_same_source = [
            {"id": "1", "source": "BBC", "published_at": now.isoformat()},
            {"id": "2", "source": "bbc", "published_at": now.isoformat()},
        ]
        two_sources_older = [
            {"id": "3", "source": "BBC", "published_at": (now - timedelta(hours=12)).isoformat()},
            {"id": "4", "source": "Reuters", "published_at": (now - timedelta(hours=12)).isoformat()},
        ]
        two_sources_newer = [
            {"id": "5", "source": "BBC", "published_at": (now - timedelta(hours=1)).isoformat()},
            {"id": "6", "source": "AP", "published_at": (now - timedelta(hours=1)).isoformat()},
        ]

        self.assertEqual(trending.independent_source_count(duplicate_same_source), 1)
        self.assertFalse(trending.is_high_trending(duplicate_same_source, now=now))
        self.assertTrue(trending.is_high_trending(two_sources_newer, now=now))
        self.assertGreater(
            trending.cluster_trending_score(two_sources_newer, now=now),
            trending.cluster_trending_score(two_sources_older, now=now),
        )
        self.assertGreater(
            trending.cluster_trending_score(two_sources_older, now=now),
            trending.cluster_trending_score(duplicate_same_source, now=now),
        )

    def test_source_health_skips_after_repeated_failures_and_resets_on_success(self):
        client = FakeHealthClient()
        now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
        feed_url = "https://feeds.bbci.co.uk/news/world/rss.xml"

        for i in range(source_health.FAILURE_SKIP_THRESHOLD):
            record = source_health.record_source_result(
                client,
                feed_url,
                source_type="rss",
                error="Timeout",
                now=now + timedelta(minutes=i),
            )
        self.assertEqual(record["consecutive_failures"], 3)
        self.assertEqual(record["total_failures"], 3)
        self.assertIsNotNone(record["skip_until"])

        skipped = source_health.load_skipped_sources(client, now=now + timedelta(hours=1))
        self.assertIn(feed_url, skipped)

        not_skipped_after_24h = source_health.load_skipped_sources(
            client, now=now + timedelta(hours=25)
        )
        self.assertNotIn(feed_url, not_skipped_after_24h)

        recovered = source_health.record_source_result(
            client,
            feed_url,
            source_type="rss",
            article_count=12,
            now=now + timedelta(hours=25),
        )
        self.assertEqual(recovered["consecutive_failures"], 0)
        self.assertEqual(recovered["total_successes"], 1)
        self.assertEqual(recovered["last_article_count"], 12)
        self.assertIsNone(recovered["skip_until"])

    def test_fetch_publisher_feeds_respects_skip_urls_and_reports_results(self):
        events = []

        def fake_fetch(url, _bucket):
            if "bbci" in url:
                raise requests.Timeout("timed out")
            return [{"url": "https://guardian.example/1", "title": "Story", "description": "Desc"}]

        with patch.object(publishers, "_fetch", side_effect=fake_fetch):
            articles = publishers.fetch_publisher_feeds(
                "world",
                skip_urls={"https://www.theguardian.com/world/rss"},
                on_result=lambda url, count, err: events.append((url, count, err)),
            )

        self.assertEqual(articles, [])
        self.assertEqual(
            events,
            [("https://feeds.bbci.co.uk/news/world/rss.xml", 0, "Timeout")],
        )


if __name__ == "__main__":
    unittest.main()

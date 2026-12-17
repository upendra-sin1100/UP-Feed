import test_safety
import os
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import automation
from app.main import app


class ArticlesQuery:
    def __init__(self, client, table):
        self.client = client
        self.table_name = table

    @property
    def not_(self):
        return self

    def select(self, fields):
        return self

    def is_(self, field, value):
        return self

    def order(self, field, desc=False):
        return self

    def range(self, start, end):
        return self

    def in_(self, field, values):
        return self

    def execute(self):
        return type("Response", (), {"data": self.client.data[self.table_name]})()


class ArticlesClient:
    def __init__(self, data):
        self.data = data
        self.rpc_args = None

    def table(self, name):
        return ArticlesQuery(self, name)

    def rpc(self, name, params):
        self.rpc_args = (name, params)
        return ArticlesQuery(self, "ranked_articles")


class AutomationTests(unittest.TestCase):
    def test_repair_limit_defaults_to_three_and_is_capped_at_25(self):
        with patch.dict(os.environ, {}, clear=True):
            settings = automation._run_settings()
            self.assertEqual(settings["repair_limit"], 3)
            self.assertEqual(settings["classify_limit"], 4)
        with patch.dict(os.environ, {"CRON_REPAIR_LIMIT": "40"}, clear=True):
            self.assertEqual(automation._run_settings()["repair_limit"], 25)

    def test_run_stage_collects_garbage_after_returning_its_result(self):
        summary = {}
        result = {"finished": True}

        with patch.object(automation.gc, "collect") as collect:
            returned = automation._run_stage(
                summary,
                "sample",
                lambda: result,
                {},
            )

        self.assertIs(returned, result)
        self.assertEqual(summary["sample"], result)
        collect.assert_called_once_with()

    def test_run_endpoint_checks_secret_then_runs_bounded_stages(self):
        settings = {
            "time_budget": 60,
            "ingest_limit": 25,
            "classify_limit": 10,
            "factcheck_limit": 2,
            "repair_limit": 3,
            "categories": ["world"],
        }
        events = []
        client = TestClient(app)

        with patch.dict(os.environ, {"CRON_SECRET": "test-secret"}), \
                patch.object(automation, "_run_settings", return_value=settings), \
                patch("app.ingest._database_client", return_value=object()), \
                patch("app.ingest.ingest_articles", side_effect=lambda **kwargs: (
                    events.append(("ingest", kwargs))
                    or {"fetched": 2, "skipped": 0, "inserted": 2, "clusters": 2}
                )), \
                patch("app.classify.classify_pending_articles", side_effect=lambda **kwargs: (
                    events.append(("classify", kwargs))
                    or {
                        "classified": 2,
                        "failed": 0,
                        "batches": 1,
                        "article_ids": ["new-article-hash"],
                    }
                )), \
                patch.object(automation, "_factcheck_candidates", side_effect=lambda *args: (
                    events.append(("select_factcheck", args[1]))
                    or [{
                        "id": "article-id",
                        "cluster_id": "cluster-id",
                        "sort": "trending",
                    }]
                )), \
                patch("app.factcheck.check_claim", side_effect=lambda article, **kwargs: (
                    events.append(("factcheck", article["sort"]))
                    or {"verdict": "verified"}
                )), \
                patch.object(automation, "_repair_existing_articles", side_effect=lambda *args, **kwargs: (
                    events.append(("repair", None))
                    or {"selected": 0, "images_filled": 0, "classified": 0, "factchecks": 0, "failed": 0}
                )), \
                patch("app.push.send_new_article_notifications", side_effect=lambda ids, **kwargs: (
                    events.append(("push", ids))
                    or {"status": "complete", "sent": 1}
                )):
            self.assertEqual(client.post("/run").status_code, 403)
            response = client.post(
                "/run",
                headers={"X-Cron-Token": "test-secret"},
            )

        self.assertEqual(response.status_code, 200)
        summary = response.json()
        self.assertEqual(summary["status"], "complete")
        self.assertEqual(summary["retention"], {"deleted": 0, "retention_days": 7})
        self.assertEqual(summary["ingest"]["inserted"], 2)
        self.assertEqual(summary["classify"]["classified"], 2)
        self.assertEqual(summary["factcheck"]["checked"], 1)
        self.assertEqual(summary["push"]["sent"], 1)
        self.assertEqual(
            [event[0] for event in events],
            ["ingest", "classify", "select_factcheck", "factcheck", "push", "repair"],
        )
        self.assertEqual(events[0][1]["max_articles"], 25)
        self.assertEqual(events[1][1]["max_articles"], 10)
        self.assertEqual(next(event[1] for event in events if event[0] == "push"), ["new-article-hash"])

    def test_repair_fills_image_classifies_and_rechecks_old_verdict_within_limit(self):
        class Query:
            def __init__(self, db, table):
                self.db, self.table_name, self.payload, self.row_id = db, table, None, None
            def select(self, *_args): return self
            def order(self, *_args, **_kwargs): return self
            def limit(self, *_args): return self
            def update(self, payload): self.payload = payload; return self
            def eq(self, _field, value): self.row_id = value; return self
            def execute(self):
                if self.payload is not None:
                    row = next(r for r in self.db.data[self.table_name] if r.get("id") == self.row_id)
                    row.update(self.payload)
                    self.db.updates.append((self.table_name, self.row_id, self.payload))
                    return type("Resp", (), {"data": [row]})()
                return type("Resp", (), {"data": self.db.data[self.table_name]})()
        class Client:
            def __init__(self):
                self.updates = []
                self.data = {
                    "upfeed_articles": [{
                        "id": "a" * 64, "title": "A report", "url": "https://reuters.com/a",
                        "source": "Reuters", "image_url": None, "summary_2_lines": None,
                        "text": "Report text", "cluster_id": "cluster", "category": "world",
                        "tags": ["A report"],
                    }],
                    "upfeed_factchecks": [{
                        "article_hash": "a" * 64,
                        "result": {"verdict": "unverified", "confidence": 0.1},
                    }],
                }
            def table(self, name): return Query(self, name)
        client = Client()
        with patch("app.publishers.rss_image_map", return_value={
                    "https://reuters.com/a": "https://cdn.example/rss-image.jpg"
                }) as rss_map, \
                patch("app.ingest._fetch_og_image", return_value="https://cdn.example/image.jpg") as og, \
                patch("app.classify.classify_article", return_value={"category": "world", "summary_2_lines": "One.\nTwo.", "tags": ["report"], "classification_version": 1}) as classify, \
                patch("app.factcheck.check_claim", return_value={"verdict": "verified"}) as check:
            result = automation._repair_existing_articles(client, deadline=10**12, limit=1)

        self.assertEqual(result, {"selected": 1, "images_filled": 1, "classified": 1, "factchecks": 1, "failed": 0})
        rss_map.assert_called_once_with({"world"})
        og.assert_not_called()
        classify.assert_called_once()
        check.assert_called_once()
        self.assertTrue(check.call_args.kwargs["force"])
        self.assertEqual(len(client.updates), 2)
        self.assertEqual(client.data["upfeed_articles"][0]["image_url"], "https://cdn.example/rss-image.jpg")
        self.assertEqual(client.data["upfeed_articles"][0]["tags"], [])
        self.assertEqual(
            client.data["upfeed_articles"][0]["classification_version"],
            1,
        )

    def test_unconfigured_secret_disables_run_endpoint(self):
        with patch.dict(os.environ, {"CRON_SECRET": ""}), self.assertRaises(HTTPException) as error:
            automation._check_cron_token("anything")
        self.assertEqual(error.exception.status_code, 503)

    def test_get_articles_returns_summary_tags_and_cached_verdict(self):
        article_hash = "a" * 64
        client = ArticlesClient({
            "upfeed_articles": [{
                "id": article_hash,
                "title": "Headline",
                "url": "https://example.com/story",
                "source": "Example",
                "published_at": "2026-12-16T12:00:00+00:00",
                "category": "world",
                "tags": ["news"],
                "summary_2_lines": "First line.\nSecond line.",
            }, {
                "id": "b" * 64,
                "title": "Another headline",
                "url": "https://example.com/another",
                "source": "Example",
                "published_at": "2026-12-15T12:00:00+00:00",
                "category": "world",
                "tags": [],
                "summary_2_lines": "Another first line.\nAnother second line.",
            }],
            "upfeed_factchecks": [{
                "article_hash": article_hash,
                "result": {
                    "verdict": "reported",
                    "confidence": 0.8,
                    "reasons": ["Reports conflict."],
                    "sources": ["https://example.com/fact-check"],
                },
            }, {
                "article_hash": "b" * 64,
                "result": ["malformed"],
            }],
        })
        with patch("app.ingest._database_client", return_value=client):
            response = TestClient(app).get("/articles?page=1&limit=20")

        self.assertEqual(response.status_code, 200)
        article = response.json()["data"][0]
        self.assertEqual(article["summary"], "First line.\nSecond line.")
        self.assertEqual(article["tags"], ["news"])
        self.assertEqual(article["verdict"], "reported")
        self.assertEqual(article["reasons"], ["Reports conflict."])
        self.assertEqual(article["sources"], ["https://example.com/fact-check"])
        self.assertIsNone(response.json()["data"][1]["verdict"])

    def test_get_articles_ranks_matching_interests_and_keeps_other_categories(self):
        ranked_rows = [
            {
                "id": "a" * 64,
                "title": "Tech story",
                "url": "https://example.com/tech",
                "source": "Example",
                "published_at": "2026-12-16T12:00:00+00:00",
                "category": "technology",
                "tags": [],
                "summary_2_lines": "Not rendered in the client.",
            },
            {
                "id": "b" * 64,
                "title": "World story",
                "url": "https://example.com/world",
                "source": "Example",
                "published_at": "2026-12-16T11:00:00+00:00",
                "category": "world",
                "tags": [],
                "summary_2_lines": "Not rendered in the client.",
            },
            {
                "id": "c" * 64,
                "title": "Science story",
                "url": "https://example.com/science",
                "source": "Example",
                "published_at": "2026-12-16T10:00:00+00:00",
                "category": "science",
                "tags": [],
                "summary_2_lines": "Not rendered in the client.",
            },
        ]
        client = ArticlesClient({
            "ranked_articles": ranked_rows,
            "upfeed_factchecks": [],
        })
        user = type("User", (), {"user_id": "user-1"})()
        with patch("app.automation.current_user", return_value=user), \
                patch("app.automation.database", return_value=[{
                    "interests": ["technology", "trending"],
                }]), \
                patch("app.ingest._database_client", return_value=client):
            response = TestClient(app).get(
                "/articles?page=1&limit=2",
                headers={"Authorization": "Bearer user-token"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [article["category"] for article in response.json()["data"]],
            ["technology", "world"],
        )
        self.assertTrue(response.json()["has_more"])
        self.assertEqual(client.rpc_args[0], "upfeed_rank_articles")
        self.assertEqual(client.rpc_args[1]["p_categories"], ["technology"])
        self.assertTrue(client.rpc_args[1]["p_include_trending"])

    def test_health_endpoint_does_not_touch_database(self):
        with patch("app.ingest._database_client", side_effect=AssertionError("DB should not be called")):
            response = TestClient(app).get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_run_stops_cleanly_as_partial_when_budget_nearly_used(self):
        settings = {
            "time_budget": 100,
            "ingest_limit": 25,
            "classify_limit": 10,
            "factcheck_limit": 2,
            "repair_limit": 3,
            "categories": ["world"],
        }
        client = TestClient(app)
        calls = iter([0.0, 96.0])
        with patch.dict(os.environ, {"CRON_SECRET": "test-secret"}), \
                patch("app.ingest._database_client", return_value=object()), \
                patch.object(automation, "_run_settings", return_value=settings), \
                patch.object(automation, "_now", side_effect=lambda: next(calls, 98.0)):
            response = client.post("/run", headers={"X-Cron-Token": "test-secret"})

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["status"], "partial")
        self.assertTrue(body["time_budget_exhausted"])
        self.assertEqual(body["ingest"], {"skipped": "time budget exhausted"})

    def test_factcheck_candidates_skip_single_source_clusters(self):
        class Query:
            def __init__(self, rows):
                self.rows = rows

            def select(self, *_args):
                return self

            def gte(self, *_args):
                return self

            def order(self, *_args, **_kwargs):
                return self

            def limit(self, *_args):
                return self

            def in_(self, *_args):
                return self

            def execute(self):
                return type("Resp", (), {"data": self.rows})()

        class Client:
            def __init__(self, tables):
                self.tables = tables

            def table(self, name):
                return Query(self.tables[name])

        client = Client({
            "upfeed_articles": [
                {
                    "id": "a" * 64,
                    "title": "Single source",
                    "url": "https://one.example/a",
                    "source": "One",
                    "published_at": "2026-12-16T12:00:00+00:00",
                    "cluster_id": "single-cluster",
                    "summary_2_lines": "Line 1.\nLine 2.",
                },
                {
                    "id": "b" * 64,
                    "title": "Trending story 1",
                    "url": "https://one.example/b",
                    "source": "Source A",
                    "published_at": "2026-12-16T11:00:00+00:00",
                    "cluster_id": "multi-cluster",
                    "summary_2_lines": "Line 1.\nLine 2.",
                },
                {
                    "id": "c" * 64,
                    "title": "Trending story 2",
                    "url": "https://two.example/c",
                    "source": "Source B",
                    "published_at": "2026-12-16T10:00:00+00:00",
                    "cluster_id": "multi-cluster",
                    "summary_2_lines": "Line 1.\nLine 2.",
                },
            ],
            "upfeed_factchecks": [],
        })
        candidates = automation._factcheck_candidates(client, limit=5, deadline=9999999999.0)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["cluster_id"], "multi-cluster")

    def test_stats_endpoint_requires_cron_token_and_returns_pipeline_counts(self):
        class StatsQuery:
            def __init__(self, client, table_name):
                self.client = client
                self.table_name = table_name
                self.filters = []

            @property
            def not_(self):
                return self

            def select(self, *_args, **_kwargs):
                return self

            def is_(self, field, value):
                self.filters.append((field, value))
                return self

            def order(self, *_args, **_kwargs):
                return self

            def limit(self, *_args):
                return self

            def execute(self):
                if self.table_name == "upfeed_articles":
                    rows = self.client.data["upfeed_articles"]
                    if ("category", "null") in self.filters:
                        rows = [r for r in rows if r.get("category") is not None]
                    return type("Resp", (), {"count": len(rows), "data": rows})()
                rows = self.client.data.get(self.table_name, [])
                return type("Resp", (), {"count": len(rows), "data": rows})()

        class StatsClient:
            def __init__(self, data):
                self.data = data

            def table(self, name):
                return StatsQuery(self, name)

        client = StatsClient({
            "upfeed_articles": [
                {"id": "1", "category": "world"},
                {"id": "2", "category": None},
            ],
            "upfeed_factchecks": [{"article_hash": "1"}],
            "upfeed_push_deliveries": [{"article_hash": "1"}, {"article_hash": "2"}],
            "upfeed_pipeline_runs": [{
                "status": "complete",
                "finished_at": "2026-12-16T12:00:00+00:00",
                "errors": [],
            }],
        })
        api_client = TestClient(app)
        with patch.dict(os.environ, {"CRON_SECRET": "test-secret"}), \
                patch("app.ingest._database_client", return_value=client):
            self.assertEqual(api_client.get("/stats").status_code, 403)
            resp = api_client.get("/stats", headers={"X-Cron-Token": "test-secret"})

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {
            "ingested": 2,
            "classified": 1,
            "fact_checked": 1,
            "pushes_sent": 2,
            "last_run_time": "2026-12-16T12:00:00+00:00",
            "last_run_status": "complete",
            "errors": [],
        })


if __name__ == "__main__":
    unittest.main()

import test_safety
import json
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from app import classify
from app.llm import ProviderRateLimited


VALID = {
    "category": "technology",
    "tags": ["AI", "research"],
    "summary_2_lines": "Researchers announced a new system.\nThe team plans further testing.",
    "notification_title": "A new AI system is announced",
    "notification_body": "Researchers say testing will continue.",
}


class FakeQuery:
    def __init__(self, client):
        self.client = client
        self.payload = None
        self.article_id = None
        self.cursor = None
        self.order_field = "id"
        self.order_fields = []
        self.batch_size = None
        self.pending_only = False
        self.min_created_at = None
        self.descending = False

    def select(self, _fields):
        return self

    def is_(self, field, value):
        if self.payload is None:
            self.pending_only = field == "category" and value == "null"
        return self

    def gt(self, _field, value):
        self.cursor = value
        return self

    def gte(self, field, value):
        if field == "created_at":
            self.min_created_at = value
        return self

    def order(self, field, desc=False):
        self.order_field = field
        self.descending = desc
        self.order_fields.append((field, desc))
        return self

    def limit(self, value):
        self.batch_size = value
        return self

    def update(self, payload):
        self.payload = payload
        return self

    def eq(self, _field, value):
        self.article_id = value
        return self

    def execute(self):
        if self.payload is not None:
            article = self.client.articles[self.article_id]
            if article["category"] is None:
                article.update(self.payload)
                return SimpleNamespace(data=[article])
            return SimpleNamespace(data=[])

        articles = [
            article
            for article in self.client.articles.values()
            if self.pending_only
            and article["category"] is None
            and (self.cursor is None or article["id"] > self.cursor)
            and (self.min_created_at is None or (article.get("created_at") or "") >= self.min_created_at)
        ]
        articles.sort(
            key=lambda article: tuple(article.get(field) or "" for field, _desc in self.order_fields),
            reverse=self.descending,
        )
        return SimpleNamespace(data=articles[: self.batch_size])


class FakeClient:
    def __init__(self, articles):
        now = datetime.now(timezone.utc).isoformat()
        self.articles = {
            article["id"]: {"created_at": now, **article}
            for article in articles
        }

    def table(self, _name):
        return FakeQuery(self)


class ClassificationTests(unittest.TestCase):
    def test_validate_classification_rejects_bad_schema_and_summary(self):
        invalid_outputs = [
            '{"category":"not-a-category","tags":["news"],"summary_2_lines":"One.\\nTwo.","notification_title":"News","notification_body":"A factual detail."}',
            '{"category":"world","tags":["news"],"summary_2_lines":"Only one line.","notification_title":"News","notification_body":"A factual detail."}',
            '{"category":"world","tags":[],"summary_2_lines":"One.\\nTwo.","notification_title":"News","notification_body":"A factual detail."}',
            '{"category":"world","tags":["news"],"summary_2_lines":"One.\\nTwo.","notification_title":"News","notification_body":"A factual detail.","extra":1}',
        ]
        for output in invalid_outputs:
            with self.subTest(output=output), patch.object(
                classify, "_allowed_categories", return_value={"world"}
            ), self.assertRaises(ValueError):
                classify.validate_classification(output)

    def test_validate_classification_rejects_oversized_notification_copy(self):
        for field, value in (
            ("notification_title", "x" * 61),
            ("notification_body", "x" * 101),
        ):
            with self.subTest(field=field), patch.object(
                classify, "_allowed_categories", return_value={"technology"}
            ):
                invalid = {**VALID, field: value}
                with self.assertRaises(ValueError):
                    classify.validate_classification(json.dumps(invalid))

    def test_retries_once_after_invalid_json(self):
        outputs = ["not json", json.dumps(VALID)]
        article = {
            "title": "A new AI system is announced",
            "source": "Example",
            "text": "Researchers announced a new system. The team plans further testing. Researchers say testing will continue. AI research continues.",
        }
        with patch.object(classify, "_allowed_categories", return_value={"technology"}), \
                patch.object(classify, "_rate_limited_llm_call", side_effect=outputs) as call:
            result = classify.classify_article(article)

        self.assertEqual(result, {**VALID, "classification_version": classify.CLASSIFICATION_LOGIC_VERSION})
        self.assertEqual(call.call_count, 2)

    def test_provider_429_does_not_consume_a_classification_attempt(self):
        article = {
            "title": "A new AI system is announced",
            "source": "Example",
            "text": "Researchers announced a new system. The team plans further testing. Researchers say testing will continue. AI research continues.",
        }
        with patch.object(classify, "_allowed_categories", return_value={"technology"}), \
                patch.object(classify, "_rate_limited_llm_call", side_effect=[ProviderRateLimited("Groq", 0), json.dumps(VALID)]) as call, \
                patch.object(classify.time, "sleep") as sleep:
            result = classify.classify_article(article)
        self.assertEqual(result, {**VALID, "classification_version": classify.CLASSIFICATION_LOGIC_VERSION})
        self.assertEqual(call.call_count, 2)
        sleep.assert_not_called()

    def test_value_error_log_uses_short_safe_reason(self):
        article = {"title": "Headline", "text": "Text"}
        with patch.object(classify, "_rate_limited_llm_call", return_value="not-json"), \
                self.assertLogs(classify.logger, level="WARNING") as captured:
            classify.classify_article(article)
        output = "\n".join(captured.output)
        self.assertIn("invalid JSON", output)
        self.assertNotIn("Headline", output)
        self.assertNotIn("not-json", output)

    def test_grounding_check_retries_unsupported_number_then_accepts(self):
        unsupported = {**VALID, "notification_body": "Researchers say 2026 is the testing year."}
        article = {"title": "A new AI system", "text": "Researchers announced a new system. Researchers say testing will continue. AI research continues."}
        with patch.object(classify, "_allowed_categories", return_value={"technology"}), \
                patch.object(classify, "_rate_limited_llm_call", side_effect=[json.dumps(unsupported), json.dumps(VALID)]) as call:
            result = classify.classify_article(article)
        self.assertEqual(result, {**VALID, "classification_version": classify.CLASSIFICATION_LOGIC_VERSION})
        self.assertEqual(call.call_count, 2)

    def test_grounding_check_retries_unsupported_proper_noun(self):
        unsupported = {**VALID, "notification_title": "Researchers in Paris"}
        article = {"title": "A new AI system", "text": "Researchers announced a new system. Researchers say testing will continue. AI research continues."}
        with patch.object(classify, "_allowed_categories", return_value={"technology"}), \
                patch.object(classify, "_rate_limited_llm_call", side_effect=[json.dumps(unsupported), json.dumps(VALID)]) as call:
            result = classify.classify_article(article)
        self.assertEqual(result, {**VALID, "classification_version": classify.CLASSIFICATION_LOGIC_VERSION})
        self.assertEqual(call.call_count, 2)

    def test_grounding_failure_falls_back_to_title_and_clears_summary(self):
        unsupported = {**VALID, "notification_body": "Researchers say 2026 is the testing year."}
        article = {"title": "A new AI system", "text": "Researchers announced a new system."}
        with patch.object(classify, "_allowed_categories", return_value={"world", "technology"}), \
                patch.object(classify, "_rate_limited_llm_call", return_value=json.dumps(unsupported)) as call:
            result = classify.classify_article(article)
        self.assertEqual(call.call_count, 2)
        self.assertEqual(result["category"], "technology")
        self.assertEqual(result["tags"], [])
        self.assertEqual(result["summary_2_lines"], "")
        self.assertEqual(result["notification_title"], article["title"])
        self.assertEqual(result["notification_body"], article["title"])

    def test_fallback_uses_technology_keywords_and_empty_tags(self):
        with patch.object(classify, "_allowed_categories", return_value={"world", "technology"}), \
                patch.object(classify, "_rate_limited_llm_call", return_value="invalid"):
            for keyword in ("AI", "tech", "software", "chip", "cyber"):
                result = classify.classify_article({"title": f"{keyword} update"})
                self.assertEqual(result["category"], "technology")
                self.assertEqual(result["tags"], [])
                self.assertEqual(result["summary_2_lines"], "")

            result = classify.classify_article({"title": "Local community update"})
        self.assertEqual(result["category"], "world")
        self.assertEqual(result["tags"], [])

    def test_max_age_setting_defaults_to_48_hours(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(classify._max_age_hours(), 48)
        with patch.dict("os.environ", {"CLASSIFY_MAX_AGE_HOURS": "24"}):
            self.assertEqual(classify._max_age_hours(), 24)

    def test_classifies_and_saves_pending_rows_in_batches(self):
        rows = [
            {
                "id": "article-1",
                "title": "Headline",
                "source": "Example",
                "text": "Short text",
                "category": None,
                "tags": [],
                "summary_2_lines": None,
            },
            {
                "id": "article-2",
                "title": "Another headline",
                "source": "Example",
                "text": "Another short snippet",
                "category": None,
                "tags": [],
                "summary_2_lines": None,
            },
        ]
        client = FakeClient(rows)
        with patch.object(classify, "_database_client", return_value=client), \
                patch.object(classify, "classify_article", return_value=VALID):
            result = classify.classify_pending_articles(batch_size=1)

        self.assertEqual(
            result,
            {
                "classified": 2,
                "failed": 0,
                "batches": 2,
                "article_ids": ["article-2", "article-1"],
            },
        )
        for article_id in ("article-1", "article-2"):
            self.assertEqual(client.articles[article_id]["category"], "technology")
            self.assertEqual(client.articles[article_id]["tags"], ["AI", "research"])
            self.assertEqual(
                client.articles[article_id]["summary_2_lines"],
                VALID["summary_2_lines"],
            )
            self.assertEqual(
                client.articles[article_id]["notification_title"],
                VALID["notification_title"],
            )
            self.assertEqual(
                client.articles[article_id]["notification_body"],
                VALID["notification_body"],
            )

    def test_notification_prompt_uses_headline_and_description_fields(self):
        messages = classify._messages_for({
            "title": "Headline",
            "source": "Example",
            "text": "Publisher description",
        })
        article_data = json.loads(messages[1]["content"])

        self.assertEqual(article_data, {
            "title": "Headline",
            "source": "Example",
            "description": "Publisher description",
        })
        self.assertIn("Use ONLY facts present in title and description", messages[0]["content"])
        self.assertIn("former/current", messages[0]["content"])
        self.assertIn("Preserve attribution", messages[0]["content"])
        self.assertIn("prefer world or politics", messages[0]["content"])

    def test_fast_tier_uses_json_mode(self):
        with patch.object(classify, "llm_call", return_value='{"ok":true}') as call, \
                patch.object(classify.time, "sleep"):
            classify._last_request_at = None
            classify._rate_limited_llm_call([{"role": "user", "content": "test"}])

        call.assert_called_once_with(
            [{"role": "user", "content": "test"}],
            "fast",
            json_mode=True,
        )

    def test_processes_newest_unclassified_articles_first_and_ignores_stale_rows(self):
        now = datetime.now(timezone.utc)
        rows = [
            {
                "id": "article-newer",
                "title": "Newer",
                "source": "Example",
                "text": "Text",
                "created_at": (now - timedelta(hours=3)).isoformat(),
                "category": None,
                "tags": [],
                "summary_2_lines": None,
            },
            {
                "id": "article-oldest",
                "title": "Oldest",
                "source": "Example",
                "text": "Text",
                "created_at": (now - timedelta(days=3)).isoformat(),
                "category": None,
                "tags": [],
                "summary_2_lines": None,
            },
            {
                "id": "article-middle",
                "title": "Middle",
                "source": "Example",
                "text": "Text",
                "created_at": (now - timedelta(hours=12)).isoformat(),
                "category": None,
                "tags": [],
                "summary_2_lines": None,
            },
        ]
        client = FakeClient(rows)
        with patch.object(classify, "_database_client", return_value=client), \
                patch.object(classify, "classify_article", return_value=VALID):
            result = classify.classify_pending_articles(batch_size=3, max_articles=2, max_workers=2)

        self.assertEqual(result["article_ids"], ["article-newer", "article-middle"])
        self.assertEqual(result["classified"], 2)
        self.assertIsNone(client.articles["article-oldest"]["category"])


if __name__ == "__main__":
    unittest.main()

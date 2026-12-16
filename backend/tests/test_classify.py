import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app import classify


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
        self.batch_size = None
        self.pending_only = False

    def select(self, _fields):
        return self

    def is_(self, field, value):
        if self.payload is None:
            self.pending_only = field == "category" and value == "null"
        return self

    def gt(self, _field, value):
        self.cursor = value
        return self

    def order(self, field):
        self.order_field = field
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
        ]
        articles.sort(key=lambda article: (article.get(self.order_field) or "", article["id"]))
        return SimpleNamespace(data=articles[: self.batch_size])


class FakeClient:
    def __init__(self, articles):
        self.articles = {article["id"]: article.copy() for article in articles}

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
        article = {"title": "Headline", "source": "Example", "text": "Short text"}
        with patch.object(classify, "_allowed_categories", return_value={"technology"}), \
                patch.object(classify, "_rate_limited_llm_call", side_effect=outputs) as call:
            result = classify.classify_article(article)

        self.assertEqual(result, VALID)
        self.assertEqual(call.call_count, 2)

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
                "article_ids": ["article-1", "article-2"],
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
        self.assertIn("only from the article's own headline and description", messages[0]["content"])
        self.assertIn("do not use clickbait", messages[0]["content"])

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

    def test_processes_oldest_unclassified_articles_first_with_concurrency(self):
        rows = [
            {
                "id": "article-newer",
                "title": "Newer",
                "source": "Example",
                "text": "Text",
                "created_at": "2026-12-16T12:00:00+00:00",
                "category": None,
                "tags": [],
                "summary_2_lines": None,
            },
            {
                "id": "article-oldest",
                "title": "Oldest",
                "source": "Example",
                "text": "Text",
                "created_at": "2026-12-15T06:00:00+00:00",
                "category": None,
                "tags": [],
                "summary_2_lines": None,
            },
            {
                "id": "article-middle",
                "title": "Middle",
                "source": "Example",
                "text": "Text",
                "created_at": "2026-12-16T06:00:00+00:00",
                "category": None,
                "tags": [],
                "summary_2_lines": None,
            },
        ]
        client = FakeClient(rows)
        with patch.object(classify, "_database_client", return_value=client), \
                patch.object(classify, "classify_article", return_value=VALID):
            result = classify.classify_pending_articles(batch_size=3, max_articles=2, max_workers=2)

        self.assertEqual(result["article_ids"], ["article-oldest", "article-middle"])
        self.assertEqual(result["classified"], 2)
        self.assertIsNone(client.articles["article-newer"]["category"])


if __name__ == "__main__":
    unittest.main()

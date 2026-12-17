import hashlib
import unittest
from unittest.mock import patch

import numpy as np

from app import ingest


class IngestTests(unittest.TestCase):
    def test_normalize_article_hashes_url_and_keeps_expected_shape(self):
        article = {
            "url": "https://example.com/story",
            "title": " A headline ",
            "image_url": "https://example.com/hero.jpg",
            "source": "Example",
            "published_at": "2026-12-16T10:00:00+05:30",
            "description": "Preview text",
        }
        normalized = ingest.normalize_article(article)

        self.assertEqual(
            set(normalized),
            {"id", "title", "url", "image_url", "source", "published_at", "text"},
        )
        self.assertEqual(
            normalized["id"],
            hashlib.sha256(article["url"].encode("utf-8")).hexdigest(),
        )
        self.assertEqual(normalized["title"], "A headline")
        self.assertEqual(normalized["image_url"], "https://example.com/hero.jpg")
        self.assertEqual(normalized["published_at"], "2026-12-16T04:30:00+00:00")
        self.assertEqual(normalized["text"], "Preview text")

    def test_ingest_skips_existing_and_duplicate_urls_before_embedding(self):
        url_new = "https://example.com/new"
        url_old = "https://example.com/old"
        new_id = hashlib.sha256(url_new.encode()).hexdigest()
        old_id = hashlib.sha256(url_old.encode()).hexdigest()
        sources = [
            {"url": url_new, "title": "New story", "description": "Preview", "source": "A"},
            {"url": url_new, "title": "Duplicate URL", "source": "B"},
            {"url": url_old, "title": "Old story", "source": "A"},
        ]
        client = object()
        embeddings = np.zeros((1, ingest.EMBEDDING_DIMENSION), dtype=np.float32)
        embeddings[0, 0] = 1

        with patch.object(ingest, "_database_client", return_value=client), \
                patch.object(ingest, "_category_sources", return_value=sources), \
                patch.object(ingest, "_existing_ids", return_value={old_id}), \
                patch.object(ingest, "_fetch_og_image", return_value="https://example.com/og.jpg") as og_fetch, \
                patch.object(ingest, "_encode_titles", return_value=embeddings) as encode, \
                patch.object(ingest, "_database_matches", return_value={}), \
                patch.object(ingest, "_insert_articles", return_value=1) as insert:
            result = ingest.ingest_articles(["world"])

        self.assertEqual(result, {"fetched": 3, "skipped": 2, "inserted": 1, "clusters": 1})
        og_fetch.assert_called_once()
        encode.assert_called_once_with(["New story"])
        stored = insert.call_args.args[1]
        self.assertEqual([row["id"] for row in stored], [new_id])
        self.assertEqual(stored[0]["text"], "Preview")
        self.assertEqual(stored[0]["image_url"], "https://example.com/og.jpg")

    def test_fetch_og_image_extracts_meta_tag_and_resolves_relative_url(self):
        html = b'<html><head><meta property="og:image" content="/assets/cover.png"></head></html>'
        response = unittest.mock.Mock(
            content=html,
            url="https://publisher.example/news/1",
            headers={"Content-Type": "text/html; charset=utf-8"},
        )
        with patch.object(ingest, "validate_url"), \
                patch.object(ingest.requests, "get", return_value=response):
            result = ingest._fetch_og_image("https://publisher.example/news/1")
        self.assertEqual(result, "https://publisher.example/assets/cover.png")

    def test_near_duplicate_titles_reuse_one_cluster(self):
        embeddings = np.zeros((3, ingest.EMBEDDING_DIMENSION), dtype=np.float32)
        embeddings[0, 0] = 1
        embeddings[1, 0] = 0.99
        embeddings[1, 1] = 0.1
        embeddings[1] /= np.linalg.norm(embeddings[1])
        embeddings[2, 2] = 1

        clusters = ingest._assign_clusters(embeddings, {})

        self.assertEqual(clusters[0], clusters[1])
        self.assertNotEqual(clusters[1], clusters[2])

    def test_hash_embeddings_cluster_outlet_variants_not_distinct_headlines(self):
        titles = [
            "Federal Reserve cuts interest rates by quarter point as inflation cools",
            "Fed cuts interest rates by a quarter point as inflation cools",
            "Federal Reserve holds interest rates steady as inflation cools",
        ]

        embeddings = ingest._encode_titles(titles)
        clusters = ingest._assign_clusters(embeddings, {})

        self.assertEqual(embeddings.shape, (3, 384))
        np.testing.assert_allclose(np.linalg.norm(embeddings, axis=1), 1.0, atol=1e-6)
        self.assertEqual(clusters[0], clusters[1])
        self.assertNotEqual(clusters[0], clusters[2])

    def test_hash_embeddings_are_stable_normalized_and_384_dimensional(self):
        titles = ["ＦＥＤ cuts rates", "fed cuts rates", "!!!"]

        first = ingest._encode_titles(titles)
        second = ingest._encode_titles(titles)

        self.assertEqual(first.shape, (3, ingest.EMBEDDING_DIMENSION))
        self.assertEqual(first.dtype, np.float32)
        np.testing.assert_array_equal(first, second)
        np.testing.assert_allclose(np.linalg.norm(first[:2], axis=1), 1.0, atol=1e-6)
        np.testing.assert_array_equal(first[2], np.zeros(ingest.EMBEDDING_DIMENSION))

    def test_database_matches_sends_small_batches_with_global_indices(self):
        client = unittest.mock.Mock()
        client.rpc.return_value.execute.side_effect = [
            type("Response", (), {"data": [{
                "query_index": 0, "cluster_id": "cluster-a", "similarity": 0.9,
            }]})(),
            type("Response", (), {"data": [{
                "query_index": 2, "cluster_id": "cluster-b", "similarity": 0.8,
            }]})(),
            type("Response", (), {"data": [{
                "query_index": 4, "cluster_id": "cluster-c", "similarity": 0.7,
            }]})(),
        ]
        embeddings = np.eye(5, ingest.EMBEDDING_DIMENSION, dtype=np.float32)

        with patch.object(ingest, "DB_MATCH_BATCH_SIZE", 2):
            matches = ingest._database_matches(client, embeddings)

        self.assertEqual(set(matches), {0, 2, 4})
        self.assertEqual(client.rpc.call_count, 3)
        queries = [
            call.args[1]["query_embeddings"]
            for call in client.rpc.call_args_list
        ]
        self.assertEqual([[row["index"] for row in batch] for batch in queries], [
            [0, 1],
            [2, 3],
            [4],
        ])

    def test_similarity_threshold_can_be_overridden_without_required_env_setup(self):
        with patch.dict("os.environ", {"ARTICLE_SIMILARITY_THRESHOLD": "0.61"}):
            self.assertEqual(ingest._configured_similarity_threshold(), 0.61)

        with patch.dict("os.environ", {"ARTICLE_SIMILARITY_THRESHOLD": "nan"}):
            with self.assertRaises(RuntimeError):
                ingest._configured_similarity_threshold()

    def test_cleanup_old_articles_calls_retention_rpc(self):
        client = unittest.mock.Mock()
        client.rpc.return_value.execute.return_value = unittest.mock.Mock(data=4)

        result = ingest.cleanup_old_articles(retention_days=7, client=client)

        self.assertEqual(result, {"deleted": 4, "retention_days": 7})
        client.rpc.assert_called_once_with(
            "upfeed_cleanup_old_articles",
            {"p_retention_days": 7},
        )


if __name__ == "__main__":
    unittest.main()

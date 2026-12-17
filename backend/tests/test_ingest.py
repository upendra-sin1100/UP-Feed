import test_safety
import hashlib
import unittest
from unittest.mock import patch

import numpy as np

from app import ingest
from app.publishers import parse_feed


class IngestTests(unittest.TestCase):
    def test_ingest_skips_guardian_shopping_and_affiliate_urls(self):
        for url in (
            "https://www.theguardian.com/thefilter/2026/1/best-gadgets",
            "https://www.theguardian.com/thefilter-us/2026/1/gift-guide",
        ):
            with self.subTest(url=url):
                self.assertIsNone(ingest._metadata({"url": url, "title": "Shopping guide"}))

    def test_bbc_rss_item_uses_largest_media_image(self):
        xml = b'''<rss xmlns:media="http://search.yahoo.com/mrss/"><channel><title>BBC News</title><item>
        <title>Sample BBC story</title><link>https://www.bbc.com/news/sample</link>
        <description>A BBC report</description>
        <media:thumbnail url="https://ichef.bbci.co.uk/news/240/cpsprodpb/small.jpg" width="240" />
        <media:content url="https://ichef.bbci.co.uk/news/1024/cpsprodpb/large.jpg" width="1024" />
        </item></channel></rss>'''
        raw = parse_feed(xml, "https://feeds.bbci.co.uk/news/rss.xml")[0]

        self.assertEqual(
            ingest._metadata(raw)["image_url"],
            "https://ichef.bbci.co.uk/news/1024/cpsprodpb/large.jpg",
        )

    def test_guardian_rss_item_uses_first_description_image_and_https_only(self):
        xml = b'''<rss><channel><title>The Guardian</title><item>
        <title>Sample Guardian story</title><link>https://www.theguardian.com/world/sample</link>
        <description>&lt;p&gt;Story&lt;/p&gt;&lt;img src="https://media.guim.co.uk/first.jpg"/&gt;&lt;img src="https://media.guim.co.uk/second.jpg"/&gt;</description>
        <enclosure url="https://media.guim.co.uk/audio.mp3" type="audio/mpeg" />
        </item></channel></rss>'''
        raw = parse_feed(xml, "https://www.theguardian.com/world/rss")[0]

        self.assertEqual(
            ingest._metadata(raw)["image_url"],
            "https://media.guim.co.uk/first.jpg",
        )

        raw["image_url"] = "http://media.guim.co.uk/insecure.jpg"
        self.assertIsNone(ingest._metadata(raw)["image_url"])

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

import test_safety
import unittest
from unittest.mock import Mock, patch

import requests
import backfill_images


class BackfillImagesTests(unittest.TestCase):
    def test_backfill_uses_rss_before_og_and_skips_domain_after_403(self):
        class Query:
            def __init__(self, client):
                self.client = client
                self.cursor = None
                self.payload = None
                self.row_id = None

            def select(self, *_args): return self
            def is_(self, *_args): return self
            def order(self, *_args): return self
            def limit(self, _limit): return self
            def gt(self, _field, value): self.cursor = value; return self
            def update(self, payload): self.payload = payload; return self
            def eq(self, _field, value): self.row_id = value; return self

            def execute(self):
                if self.payload is not None:
                    row = next(row for row in self.client.rows if row["id"] == self.row_id)
                    row.update(self.payload)
                    self.client.updates.append((self.row_id, self.payload))
                    return Mock(data=[row])
                rows = [row for row in self.client.rows if row["image_url"] is None]
                if self.cursor is not None:
                    rows = [row for row in rows if row["id"] > self.cursor]
                rows.sort(key=lambda row: row["id"])
                return Mock(data=rows[: backfill_images.BATCH_SIZE])

        class Client:
            def __init__(self):
                self.rows = [
                    {"id": "a", "url": "https://news.example/a", "image_url": None},
                    {"id": "b", "url": "https://news.example/b", "image_url": None},
                    {"id": "c", "url": "https://www.news.example/c", "image_url": None},
                ]
                self.updates = []
            def table(self, _name): return Query(self)

        client = Client()
        forbidden_response = Mock(status_code=403)
        forbidden_response.raise_for_status.side_effect = requests.HTTPError(
            response=forbidden_response
        )
        with patch("backfill_images._database_client", return_value=client), \
                patch("backfill_images.rss_image_map", return_value={
                    "https://news.example/a": "https://cdn.example/from-rss.jpg",
                    "https://news.example/b": "http://cdn.example/insecure.jpg",
                }) as rss_map, \
                patch("app.ingest.validate_url"), \
                patch("app.ingest.requests.get", return_value=forbidden_response) as get:
            result = backfill_images.backfill_images()

        self.assertEqual(result, {"scanned": 3, "filled": 1, "rss_filled": 1, "og_filled": 0, "missing": 0, "skipped_403": 2})
        self.assertEqual(client.updates, [("a", {"image_url": "https://cdn.example/from-rss.jpg"})])
        self.assertEqual(get.call_count, 1)
        rss_map.assert_called_once()
        self.assertTrue(all("timeout" in call.kwargs for call in get.call_args_list))
        self.assertTrue(all(not row.get("image_url") or row["image_url"].startswith("https://") for row in client.rows))


if __name__ == "__main__":
    unittest.main()

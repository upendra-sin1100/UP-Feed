import test_safety
import unittest
from unittest.mock import Mock, patch
from fastapi.testclient import TestClient
from types import SimpleNamespace
from app import main
from app.main import app
from app.feed import _editions


class ApiTests(unittest.TestCase):
    def setUp(self):
        _editions.clear()
        self.client = TestClient(app)

    def test_feed_round_trip_and_cursor_scope(self):
        articles = [dict(url=f'https://example.org/{i}', title=f'Story {i}') for i in range(23)]
        with patch('app.main._fetch_fresh', return_value=articles):
            first = self.client.get('/api/news/technology').json()
            second = self.client.get('/api/news/technology', params={'page': 2, 'after': first['next_after']})
            self.assertEqual(second.status_code, 200)
            self.assertEqual(len(second.json()['data']), 3)
            wrong = self.client.get('/api/news/world', params={'page': 2, 'after': first['next_after']})
            self.assertEqual(wrong.status_code, 410)

    def test_capacitor_local_origins_are_in_cors_allow_list(self):
        for origin in ("https://localhost", "capacitor://localhost"):
            response = self.client.options(
                "/api/news/technology",
                headers={"Origin": origin, "Access-Control-Request-Method": "GET"},
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers.get("access-control-allow-origin"), origin)

    def test_search_pagination_uses_same_results(self):
        articles = [dict(url=f'https://example.org/{i}', title=f'Result {i}') for i in range(25)]
        with patch('app.main._search_sources', return_value=articles) as fetch:
            first = self.client.get('/api/search?q=space').json()
            second = self.client.get('/api/search', params={'q': 'space', 'page': 2, 'after': first['next_after']}).json()
            self.assertEqual(len(second['data']), 5)
            self.assertFalse(second['has_more'])
            fetch.assert_called_once()

    def test_validation_and_upstream_failure(self):
        self.assertEqual(self.client.get('/api/news/missing').status_code, 404)
        self.assertEqual(self.client.get('/api/news/technology?sort=bad').status_code, 422)
        self.assertEqual(self.client.get('/api/search?q=%20').status_code, 422)
        with patch('app.main._fetch_fresh', return_value=[]):
            self.assertEqual(self.client.get('/api/news/technology').status_code, 503)

    def test_main_feed_includes_ingested_articles_without_classifier_summary(self):
        article = {
            'id': 'article-hash',
            'title': 'A pipeline headline',
            'url': 'https://example.org/pipeline-story',
            'image_url': None,
            'source': 'Example News',
            'description': 'Publisher preview text.',
            'published_at': '2026-12-16T10:00:00+00:00',
            'category': 'technology',
        }
        with patch('app.main._fetch_ingested_articles', return_value=[article]), \
                patch('app.main._fetch_newsapi', return_value=[]), \
                patch('app.main._fetch_gnews', return_value=[]), \
                patch('app.main._fetch_reddit', return_value=([], None)), \
                patch('app.main.fetch_rss', return_value=[]):
            response = self.client.get('/api/news/technology?sort=latest')

        self.assertEqual(response.status_code, 200)
        story = response.json()['data'][0]
        self.assertEqual(story['url'], article['url'])
        self.assertEqual(story['description'], 'Publisher preview text.')
        self.assertNotIn('summary', story)
        self.assertNotIn('summary_2_lines', story)

    def test_ingested_feed_adapter_uses_description_not_classifier_summary(self):
        row = {
            'id': 'article-hash',
            'title': 'A pipeline headline',
            'url': 'https://example.org/pipeline-story',
            'image_url': 'https://example.org/cover.jpg',
            'source': 'Example News',
            'published_at': '2026-12-16T10:00:00+00:00',
            'text': 'Publisher preview text.',
            'summary_2_lines': 'Classifier summary line one.\nline two.',
        }
        query = Mock()
        query.select.return_value = query
        query.eq.return_value = query
        query.order.return_value = query
        query.limit.return_value = query
        query.execute.return_value = SimpleNamespace(data=[row])
        client = Mock()
        client.table.return_value = query
        with patch('app.ingest._database_client', return_value=client):
            stories = main._fetch_ingested_articles('technology')

        self.assertEqual(stories[0]['description'], 'Publisher preview text.')
        self.assertEqual(stories[0]['image_url'], 'https://example.org/cover.jpg')
        self.assertNotIn('summary', stories[0])
        self.assertNotIn('summary_2_lines', stories[0])
        query.select.assert_called_once_with('id,title,url,image_url,source,published_at,text,cluster_id')

    def test_main_feed_puts_classified_pipeline_articles_first_and_dedupes_hash_and_cluster(self):
        pipeline_rows = [
            {
                'id': 'hash-1',
                'title': 'Pipeline story A',
                'url': 'https://example.org/story-a',
                'source': 'Source 1',
                'published_at': '2026-12-16T08:00:00+00:00',
                'text': 'Desc A',
                'cluster_id': 'cluster-1',
            },
            {
                'id': 'hash-2',
                'title': 'Pipeline story A duplicate cluster',
                'url': 'https://example.org/story-a-other-source',
                'source': 'Source 2',
                'published_at': '2026-12-16T07:00:00+00:00',
                'text': 'Desc A2',
                'cluster_id': 'cluster-1',
            },
        ]
        rss_articles = [
            {
                'id': 'https://example.org/story-a',
                'title': 'Different headline same url',
                'url': 'https://example.org/story-a',
                'source': 'RSS',
                'description': 'RSS desc',
                'published_at': '2026-12-16T12:00:00+00:00',
            },
            {
                'id': 'https://example.org/story-b',
                'title': 'Newer RSS story',
                'url': 'https://example.org/story-b',
                'source': 'RSS',
                'description': 'RSS B',
                'published_at': '2026-12-16T11:00:00+00:00',
            },
        ]
        query = Mock()
        query.select.return_value = query
        query.eq.return_value = query
        query.order.return_value = query
        query.limit.return_value = query
        query.execute.return_value = SimpleNamespace(data=pipeline_rows)
        client = Mock()
        client.table.return_value = query

        with patch('app.ingest._database_client', return_value=client), \
                patch('app.main._fetch_newsapi', return_value=[]), \
                patch('app.main._fetch_gnews', return_value=[]), \
                patch('app.main._fetch_reddit', return_value=([], None)), \
                patch('app.main.fetch_rss', return_value=rss_articles):
            response = self.client.get('/api/news/technology?sort=latest')

        self.assertEqual(response.status_code, 200)
        urls = [item['url'] for item in response.json()['data']]
        self.assertEqual(urls, [
            'https://example.org/story-a',
            'https://example.org/story-b',
        ])


if __name__ == '__main__':
    unittest.main()

import test_safety
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
from app.main import app
from app.saved import Identity, current_user
from app import push
from test_push import VERIFIED_ARTICLE, USER_ID, _client


class FcmTests(unittest.TestCase):
    def setUp(self):
        self.user = Identity(USER_ID, 'mock-jwt')
        app.dependency_overrides[current_user] = lambda: self.user
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.pop(current_user, None)

    def test_device_endpoints_scope_to_authenticated_user(self):
        with patch('app.push.database', return_value=[{'id': 1}]) as database:
            saved = self.client.post('/api/fcm-devices', json={'token': 'f' * 40, 'platform': 'android'})
            self.assertEqual(saved.status_code, 200)
            self.assertEqual(saved.json()['data']['enabled'], True)
            self.assertEqual(database.call_args.args[:3], ('POST', push.FCM_DEVICES_TABLE, self.user))
            self.assertEqual(database.call_args.kwargs['payload']['user_id'], USER_ID)

            status = self.client.get('/api/fcm-devices')
            self.assertEqual(status.status_code, 200)
            self.assertEqual(status.json()['data']['enabled'], True)

            removed = self.client.delete('/api/fcm-devices')
            self.assertEqual(removed.status_code, 200)
            self.assertEqual(database.call_args.args[:3], ('DELETE', push.FCM_DEVICES_TABLE, self.user))
            self.assertEqual(database.call_args.kwargs['params'], {'user_id': f'eq.{USER_ID}'})

    def test_device_endpoint_rejects_non_android_platform(self):
        response = self.client.post('/api/fcm-devices', json={'token': 'f' * 40, 'platform': 'web'})
        self.assertEqual(response.status_code, 422)

    def test_fcm_sender_uses_mocked_http_and_firebase_v1_payload(self):
        credentials = SimpleNamespace(valid=True, token='mock-access-token')
        response = SimpleNamespace(ok=True, raise_for_status=lambda: None)
        with patch('app.push.requests.post', return_value=response) as post:
            push._send_fcm_notification(
                'mock-project', credentials, lambda: None, 'device-token',
                {'title': 'Headline', 'body': 'Description', 'url': 'https://example.test/story'},
            )
        self.assertEqual(post.call_args.args[0], 'https://fcm.googleapis.com/v1/projects/mock-project/messages:send')
        self.assertEqual(post.call_args.kwargs['timeout'], push.FCM_TIMEOUT_SECONDS)
        message = post.call_args.kwargs['json']['message']
        self.assertEqual(message['token'], 'device-token')
        self.assertEqual(message['notification']['title'], 'Headline')
        self.assertEqual(message['data']['url'], 'https://example.test/story')

    def test_native_devices_receive_reported_article_with_mocked_sender(self):
        client = _client(
            [VERIFIED_ARTICLE],
            [{'user_id': USER_ID, 'interests': ['world'], 'allow_unverified_push': False}],
            [],
            [{'article_hash': VERIFIED_ARTICLE['id'], 'result': {'verdict': 'reported'}}],
        )
        client.data[push.FCM_DEVICES_TABLE] = [{'user_id': USER_ID, 'token': 'device-token'}]
        sends = []
        with patch('app.push._database_client', return_value=client), \
                patch('app.push._load_fcm_credentials', return_value=('mock-project', object(), lambda: None)), \
                patch('app.push._send_fcm_notification', side_effect=lambda *args: sends.append(args[3])):
            summary = push.send_new_article_notifications([VERIFIED_ARTICLE['id']])
        self.assertEqual(summary['native_sent'], 1)
        self.assertEqual(summary['sent'], 1)
        self.assertEqual(sends, ['device-token'])

    def test_native_devices_only_receive_matching_user_interests(self):
        tech_article = {**VERIFIED_ARTICLE, 'id': 'a' * 64, 'category': 'technology', 'url': 'https://example.test/tech'}
        sports_article = {**VERIFIED_ARTICLE, 'id': 'b' * 64, 'category': 'sports', 'url': 'https://example.test/sports'}
        other_user = '22222222-2222-4222-8222-222222222222'
        client = _client(
            [tech_article, sports_article],
            [
                {'user_id': USER_ID, 'interests': ['technology'], 'allow_unverified_push': False},
                {'user_id': other_user, 'interests': ['sports'], 'allow_unverified_push': False},
            ],
            [],
            [
                {'article_hash': tech_article['id'], 'result': {'verdict': 'verified'}},
                {'article_hash': sports_article['id'], 'result': {'verdict': 'verified'}},
            ],
        )
        client.data[push.FCM_DEVICES_TABLE] = [
            {'user_id': USER_ID, 'token': 'token-user-tech'},
            {'user_id': other_user, 'token': 'token-user-sports'},
        ]
        sends = []
        with patch('app.push._database_client', return_value=client), \
                patch('app.push._load_fcm_credentials', return_value=('mock-project', object(), lambda: None)), \
                patch('app.push._send_fcm_notification', side_effect=lambda *_args: sends.append((_args[3], _args[4]['url']))):
            summary = push.send_new_article_notifications([tech_article['id'], sports_article['id']])
        self.assertEqual(summary['native_sent'], 2)
        self.assertEqual(
            set(sends),
            {
                ('token-user-tech', tech_article['url']),
                ('token-user-sports', sports_article['url']),
            },
        )


if __name__ == '__main__':
    unittest.main()

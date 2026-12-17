import test_safety
import os
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from app import push
from app.saved import Identity


USER_ID = "11111111-1111-4111-8111-111111111111"
VERIFIED_ARTICLE = {
    "id": "a" * 64,
    "url": "https://example.com/verified",
    "category": "world",
    "cluster_id": None,
    "notification_title": "A verified headline",
    "notification_body": "A concise, factual article update.",
}


class FakeQuery:
    def __init__(self, client, table):
        self.client = client
        self.table_name = table
        self.filters = []
        self.limit_value = None
        self.range_value = None
        self.deleting = False

    def select(self, _fields):
        return self

    def in_(self, field, values):
        self.filters.append((field, "in", values))
        return self

    def eq(self, field, value):
        self.filters.append((field, "eq", value))
        return self

    def gte(self, field, value):
        self.filters.append((field, "gte", value))
        return self

    def limit(self, value):
        self.limit_value = value
        return self

    def range(self, start, end):
        self.range_value = (start, end)
        return self

    def delete(self):
        self.deleting = True
        return self

    def execute(self):
        rows = self.client.data.get(self.table_name, [])
        if self.deleting:
            kept = []
            for row in rows:
                matches = all(
                    (row.get(field) == value if operator == "eq" else True)
                    for field, operator, value in self.filters
                )
                if matches:
                    self.client.deleted.append(row)
                else:
                    kept.append(row)
            self.client.data[self.table_name] = kept
            return SimpleNamespace(data=[])

        selected = []
        for row in rows:
            matches = True
            for field, operator, value in self.filters:
                if operator == "in" and row.get(field) not in value:
                    matches = False
                elif operator == "eq" and row.get(field) != value:
                    matches = False
                elif operator == "gte" and (
                    not row.get(field) or row[field] < value
                ):
                    matches = False
            if matches:
                selected.append(row)
        if self.range_value is not None:
            start, end = self.range_value
            selected = selected[start:end + 1]
        if self.limit_value is not None:
            selected = selected[:self.limit_value]
        return SimpleNamespace(data=selected)


class FakeClient:
    def __init__(self, data, daily_limit=3):
        self.data = data
        self.daily_limit = daily_limit
        self.reservations = set()
        self.reservation_counts = {}
        self.deleted = []

    def table(self, name):
        return FakeQuery(self, name)

    def rpc(self, _name, params):
        user_id = params["p_user_id"]
        article_hash = params["p_article_hash"]
        key = (user_id, article_hash)
        allowed = (
            key not in self.reservations
            and self.reservation_counts.get(user_id, 0) < self.daily_limit
        )
        if allowed:
            self.reservations.add(key)
            self.reservation_counts[user_id] = self.reservation_counts.get(user_id, 0) + 1
        return SimpleNamespace(
            execute=lambda: SimpleNamespace(data=allowed)
        )


def _article(article_id, **fields):
    return {
        **VERIFIED_ARTICLE,
        "id": article_id,
        "url": f"https://example.com/{article_id[0]}",
        **fields,
    }


def _client(articles, preferences, subscriptions, factchecks):
    return FakeClient({
        "upfeed_articles": articles,
        "upfeed_user_preferences": preferences,
        "upfeed_push_subscriptions": subscriptions,
        "upfeed_factchecks": factchecks,
    })


class PushTests(unittest.TestCase):
    def setUp(self):
        self.user = Identity(USER_ID, "verified-token")
        self.request = push.PushSubscriptionRequest(
            endpoint="https://push.example.com/subscription/1",
            keys={"p256dh": "public-key", "auth": "auth-secret"},
        )

    def test_subscription_upsert_and_delete_are_scoped_to_authenticated_user(self):
        with patch.object(push, "database", return_value=[{"endpoint": str(self.request.endpoint)}]) as database:
            response = push.save_push_subscription(self.request, self.user)

        self.assertTrue(response["data"]["subscribed"])
        self.assertEqual(database.call_args.args[:3], ("POST", "upfeed_push_subscriptions", self.user))
        self.assertEqual(database.call_args.kwargs["payload"]["user_id"], USER_ID)
        self.assertEqual(
            database.call_args.kwargs["params"],
            {"on_conflict": "user_id,endpoint"},
        )

        with patch.object(push, "database", return_value=[]) as database:
            response = push.delete_push_subscription(self.request, self.user)
        self.assertFalse(response["data"]["subscribed"])
        self.assertEqual(database.call_args.args[:3], ("DELETE", "upfeed_push_subscriptions", self.user))
        self.assertEqual(
            database.call_args.kwargs["params"],
            {
                "user_id": f"eq.{USER_ID}",
                "endpoint": f"eq.{self.request.endpoint}",
            },
        )

    def test_disputed_never_sends_and_unverified_requires_user_opt_in(self):
        unverified = _article("b" * 64, url="https://example.com/unverified")
        disputed = _article("c" * 64, url="https://example.com/disputed")
        reported = _article("d" * 64, url="https://example.com/reported")
        verified_result = {"verdict": "verified"}
        client = _client(
            [VERIFIED_ARTICLE, unverified, disputed, reported],
            [
                {"user_id": USER_ID, "interests": ["world"], "allow_unverified_push": True},
                {"user_id": "22222222-2222-4222-8222-222222222222", "interests": ["world"], "allow_unverified_push": False},
            ],
            [
                {"user_id": USER_ID, "endpoint": "https://push.example/a", "p256dh": "p1", "auth": "a1"},
                {"user_id": "22222222-2222-4222-8222-222222222222", "endpoint": "https://push.example/b", "p256dh": "p2", "auth": "a2"},
            ],
            [
                {"article_hash": VERIFIED_ARTICLE["id"], "result": verified_result},
                {"article_hash": unverified["id"], "result": {"verdict": "unverified"}},
                {"article_hash": disputed["id"], "result": {"verdict": "disputed"}},
                {"article_hash": reported["id"], "result": {"verdict": "reported"}},
            ],
        )
        sends = []
        with patch.dict(os.environ, {
            "VAPID_PUBLIC_KEY": "public",
            "VAPID_PRIVATE_KEY": "private",
            "VAPID_SUBJECT": "mailto:admin@example.com",
        }), patch.object(push, "_database_client", return_value=client), patch.object(
            push, "_send_web_push", side_effect=lambda subscription, payload, *_args: sends.append(
                (subscription["endpoint"], payload["url"])
            )
        ):
            summary = push.send_new_article_notifications(
                [VERIFIED_ARTICLE["id"], unverified["id"], disputed["id"], reported["id"]]
            )

        self.assertEqual(summary["sent"], 5)
        self.assertEqual(
            sends,
            [
                ("https://push.example/a", VERIFIED_ARTICLE["url"]),
                ("https://push.example/b", VERIFIED_ARTICLE["url"]),
                ("https://push.example/a", unverified["url"]),
                ("https://push.example/a", reported["url"]),
                ("https://push.example/b", reported["url"]),
            ],
        )

    def test_daily_reservation_rpc_limits_a_user_to_three_articles(self):
        articles = [
            _article(f"{index:x}" * 64, url=f"https://example.com/{index}")
            for index in range(1, 5)
        ]
        client = _client(
            articles,
            [{"user_id": USER_ID, "interests": ["world"], "allow_unverified_push": False}],
            [{"user_id": USER_ID, "endpoint": "https://push.example/a", "p256dh": "p", "auth": "a"}],
            [{"article_hash": article["id"], "result": {"verdict": "verified"}} for article in articles],
        )
        sends = []
        with patch.dict(os.environ, {
            "VAPID_PUBLIC_KEY": "public",
            "VAPID_PRIVATE_KEY": "private",
            "VAPID_SUBJECT": "mailto:admin@example.com",
        }), patch.object(push, "_database_client", return_value=client), patch.object(
            push, "_send_web_push", side_effect=lambda _subscription, payload, *_args: sends.append(payload["url"])
        ):
            summary = push.send_new_article_notifications([article["id"] for article in articles])

        self.assertEqual(summary["sent"], 3)
        self.assertEqual(summary["rate_limited"], 1)
        self.assertEqual(client.reservation_counts[USER_ID], 3)

    def test_expired_subscription_is_removed_on_404_or_410(self):
        client = _client(
            [VERIFIED_ARTICLE],
            [{"user_id": USER_ID, "interests": ["world"], "allow_unverified_push": False}],
            [{"user_id": USER_ID, "endpoint": "https://push.example/a", "p256dh": "p", "auth": "a"}],
            [{"article_hash": VERIFIED_ARTICLE["id"], "result": {"verdict": "verified"}}],
        )
        error = RuntimeError("gone")
        error.response = SimpleNamespace(status_code=410)
        with patch.dict(os.environ, {
            "VAPID_PUBLIC_KEY": "public",
            "VAPID_PRIVATE_KEY": "private",
            "VAPID_SUBJECT": "mailto:admin@example.com",
        }), patch.object(push, "_database_client", return_value=client), patch.object(
            push, "_send_web_push", side_effect=error
        ):
            summary = push.send_new_article_notifications([VERIFIED_ARTICLE["id"]])

        self.assertEqual(summary["removed"], 1)
        self.assertEqual(client.data["upfeed_push_subscriptions"], [])

    def test_trending_interest_matches_recent_multi_article_clusters(self):
        cluster_id = "cluster-1"
        published = datetime.now(timezone.utc).isoformat()
        first = _article("d" * 64, cluster_id=cluster_id, published_at=published)
        second = _article("e" * 64, cluster_id=cluster_id, published_at=published)
        client = _client(
            [first, second],
            [{"user_id": USER_ID, "interests": ["trending"], "allow_unverified_push": False}],
            [{"user_id": USER_ID, "endpoint": "https://push.example/a", "p256dh": "p", "auth": "a"}],
            [{"article_hash": article["id"], "result": {"verdict": "verified"}} for article in (first, second)],
        )
        sends = []
        with patch.dict(os.environ, {
            "VAPID_PUBLIC_KEY": "public",
            "VAPID_PRIVATE_KEY": "private",
            "VAPID_SUBJECT": "mailto:admin@example.com",
        }), patch.object(push, "_database_client", return_value=client), patch.object(
            push, "_send_web_push", side_effect=lambda _subscription, payload, *_args: sends.append(payload["url"])
        ):
            summary = push.send_new_article_notifications([first["id"], second["id"]])

        self.assertEqual(summary["sent"], 2)
        self.assertEqual(len(sends), 2)

    def test_require_trending_pushes_highest_trending_first_and_skips_low_trending(self):
        published = datetime.now(timezone.utc).isoformat()
        non_trending = _article("1" * 64, source="BBC", cluster_id="single-c", published_at=published)
        c2_a = _article("2" * 64, source="BBC", cluster_id="c2", published_at=published)
        c2_b = _article("3" * 64, source="Reuters", cluster_id="c2", published_at=published)
        c3_a = _article("4" * 64, source="BBC", cluster_id="c3", published_at=published)
        c3_b = _article("5" * 64, source="Reuters", cluster_id="c3", published_at=published)
        c3_c = _article("6" * 64, source="AP", cluster_id="c3", published_at=published)

        client = _client(
            [non_trending, c2_a, c2_b, c3_a, c3_b, c3_c],
            [{"user_id": USER_ID, "interests": ["world"], "allow_unverified_push": False}],
            [{"user_id": USER_ID, "endpoint": "https://push.example/a", "p256dh": "p", "auth": "a"}],
            [{"article_hash": a["id"], "result": {"verdict": "verified"}} for a in (non_trending, c2_a, c3_a)],
        )
        sends = []
        with patch.dict(os.environ, {
            "VAPID_PUBLIC_KEY": "public",
            "VAPID_PRIVATE_KEY": "private",
            "VAPID_SUBJECT": "mailto:admin@example.com",
        }), patch.object(push, "_database_client", return_value=client), patch.object(
            push, "_send_web_push", side_effect=lambda _sub, payload, *_args: sends.append(payload["url"])
        ):
            summary = push.send_new_article_notifications(
                [non_trending["id"], c2_a["id"], c3_a["id"]],
                require_trending=True,
            )

        self.assertEqual(summary["sent"], 2)
        self.assertEqual(sends, [c3_a["url"], c2_a["url"]])


if __name__ == "__main__":
    unittest.main()

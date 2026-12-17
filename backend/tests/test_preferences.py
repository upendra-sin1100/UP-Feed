import test_safety
import unittest
from unittest.mock import patch

from pydantic import ValidationError

from app import preferences
from app.saved import Identity


USER_ID = "11111111-1111-4111-8111-111111111111"


class PreferenceTests(unittest.TestCase):
    def setUp(self):
        self.user = Identity(USER_ID, "verified-token")

    def test_empty_preferences_return_safe_defaults(self):
        with patch.object(preferences, "database", return_value=[]) as database:
            response = preferences.get_preferences(self.user)

        self.assertEqual(response["data"]["interests"], [])
        self.assertFalse(response["data"]["allow_unverified_push"])
        self.assertFalse(response["data"]["onboarding_complete"])
        self.assertEqual(database.call_args.kwargs["params"]["user_id"], f"eq.{USER_ID}")

    def test_preference_upsert_uses_authenticated_owner(self):
        request = preferences.PreferencesRequest(
            interests=["technology", "trending"],
            allow_unverified_push=True,
        )
        saved = {
            "user_id": USER_ID,
            "interests": ["technology", "trending"],
            "allow_unverified_push": True,
            "onboarding_complete": True,
        }
        with patch.object(preferences, "database", return_value=[saved]) as database:
            response = preferences.update_preferences(request, self.user)

        self.assertEqual(response["data"], saved)
        self.assertEqual(database.call_args.args[:2], ("POST", "upfeed_user_preferences"))
        self.assertEqual(database.call_args.kwargs["payload"]["user_id"], USER_ID)
        self.assertEqual(database.call_args.kwargs["params"], {"on_conflict": "user_id"})

    def test_unknown_or_duplicate_interests_are_rejected(self):
        for interests in (["not-a-category"], ["technology", "technology"]):
            with self.subTest(interests=interests), self.assertRaises(ValidationError):
                preferences.PreferencesRequest(interests=interests)


if __name__ == "__main__":
    unittest.main()

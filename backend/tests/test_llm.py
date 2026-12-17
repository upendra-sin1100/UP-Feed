import test_safety
import os
import unittest
from unittest.mock import Mock, patch

import requests

from app import llm


class LlmTests(unittest.TestCase):
    def test_falls_back_to_gemini_when_groq_fails(self):
        messages = [{"role": "user", "content": "Hello"}]
        with patch.object(llm, "_call_groq", side_effect=requests.Timeout), \
                patch.object(llm, "_call_gemini", return_value="Gemini answer") as gemini, \
                patch.object(llm, "_call_openrouter") as openrouter:
            result = llm.llm_call(messages, "fast")

        self.assertEqual(result, "Gemini answer")
        gemini.assert_called_once_with(messages, False)
        openrouter.assert_not_called()

    def test_429_on_groq_falls_through_to_gemini(self):
        messages = [{"role": "user", "content": "Hello"}]
        with patch.object(llm, "_call_groq", side_effect=llm.ProviderRateLimited("Groq", 9)), \
                patch.object(llm, "_call_gemini", return_value="Gemini answer") as gemini:
            result = llm.llm_call(messages, "fast")
        self.assertEqual(result, "Gemini answer")
        gemini.assert_called_once_with(messages, False)

    def test_429_defers_provider_without_immediate_retry(self):
        rate_limited = Mock(status_code=429, headers={"Retry-After": "12"})
        with patch.object(llm, "_reserve_provider_slot"), \
                patch.object(llm.requests, "post", return_value=rate_limited) as post:
            with self.assertRaises(llm.ProviderRateLimited) as error:
                llm._post_json("Groq", "https://example.test", {}, {})

        self.assertEqual(error.exception.retry_after, 12)
        self.assertEqual(post.call_count, 1)

    def test_groq_minimum_interval_is_shared_by_provider_slots(self):
        llm._provider_next_call.clear()
        llm._provider_cooldown_until.clear()
        with patch.dict(os.environ, {"LLM_MIN_INTERVAL_SECONDS_GROQ": "7"}), \
                patch.object(llm.time, "monotonic", return_value=100), \
                patch.object(llm.time, "sleep") as sleep:
            llm._reserve_provider_slot("Groq", None)
            llm._reserve_provider_slot("Groq", None)
        sleep.assert_called_once_with(7)

    def test_http_error_logs_status_and_redacted_truncated_body(self):
        api_key = "test-api-key"
        response_body = f"error {api_key} " + ("x" * 250)
        failed_response = Mock(status_code=400, text=response_body)
        failed_response.raise_for_status.side_effect = requests.HTTPError(
            response=failed_response
        )

        with patch.dict(os.environ, {"GROQ_API_KEY": api_key}), \
                patch.object(llm, "_reserve_provider_slot"), \
                patch.object(llm.requests, "post", return_value=failed_response), \
                self.assertLogs(llm.logger, level="WARNING") as captured:
            with self.assertRaises(requests.HTTPError):
                llm._post_json(
                    "Groq",
                    "https://example.test",
                    {"Authorization": f"Bearer {api_key}"},
                    {},
                )

        log_output = "\n".join(captured.output)
        self.assertIn("status=400", log_output)
        self.assertIn("error [REDACTED]", log_output)
        self.assertNotIn(api_key, log_output)
        self.assertNotIn("Authorization", log_output)
        self.assertIn("x" * 183, log_output)
        self.assertNotIn("x" * 184, log_output)

    def test_gemini_request_timeout_is_at_least_30_seconds(self):
        api_key = "test-gemini-key"
        response = Mock(status_code=200)
        response.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": "answer"}]}}]
        }

        with patch.dict(os.environ, {"GEMINI_API_KEY": api_key}), \
                patch.object(llm.time, "monotonic", return_value=10), \
                patch.object(llm.requests, "post", return_value=response) as post:
            result = llm._call_gemini([], deadline=15)

        self.assertEqual(result, "answer")
        self.assertEqual(post.call_args.kwargs["timeout"], 30)

    def test_groq_models_use_env_values_or_gpt_oss_defaults(self):
        with patch.dict(os.environ, {
            "GROQ_FAST_MODEL": "",
            "GROQ_SMART_MODEL": "",
        }):
            self.assertEqual(
                llm._configured_groq_models(),
                {
                    "fast": "openai/gpt-oss-20b",
                    "smart": "openai/gpt-oss-120b",
                },
            )

        with patch.dict(os.environ, {
            "GROQ_FAST_MODEL": "custom/fast",
            "GROQ_SMART_MODEL": "custom/smart",
        }):
            self.assertEqual(
                llm._configured_groq_models(),
                {"fast": "custom/fast", "smart": "custom/smart"},
            )

    def test_groq_request_sets_completion_budget_and_fast_reasoning(self):
        api_key = "test-groq-key"
        response_data = {"choices": [{"message": {"content": "{}"}}]}
        with patch.dict(os.environ, {"GROQ_API_KEY": api_key}), \
                patch.object(llm, "GROQ_MODELS", {
                    "fast": "openai/gpt-oss-20b",
                    "smart": "openai/gpt-oss-120b",
                }), \
                patch.object(llm, "_post_json", return_value=response_data) as post_json:
            self.assertEqual(llm._call_groq([], "fast", json_mode=True), "{}")
            fast_payload = post_json.call_args.args[3]
            self.assertEqual(
                fast_payload["response_format"], {"type": "json_object"}
            )
            self.assertEqual(
                fast_payload["max_completion_tokens"],
                llm.GROQ_MAX_COMPLETION_TOKENS,
            )
            self.assertGreaterEqual(fast_payload["max_completion_tokens"], 2000)
            self.assertEqual(fast_payload["reasoning_effort"], "low")

            self.assertEqual(llm._call_groq([], "smart"), "{}")
            smart_payload = post_json.call_args.args[3]
            self.assertEqual(smart_payload["model"], "openai/gpt-oss-120b")
            self.assertEqual(
                smart_payload["max_completion_tokens"],
                llm.GROQ_MAX_COMPLETION_TOKENS,
            )
            self.assertNotIn("reasoning_effort", smart_payload)

    def test_returns_none_when_all_providers_fail(self):
        with patch.object(llm, "_call_groq", side_effect=RuntimeError), \
                patch.object(llm, "_call_gemini", side_effect=RuntimeError), \
                patch.object(llm, "_call_openrouter", side_effect=RuntimeError):
            self.assertIsNone(llm.llm_call([], "smart"))

    def test_rejects_unknown_model_tier_without_calling_providers(self):
        with patch.object(llm, "_call_groq") as groq, \
                patch.object(llm, "_call_gemini") as gemini, \
                patch.object(llm, "_call_openrouter") as openrouter:
            self.assertIsNone(llm.llm_call([], "unknown"))

        groq.assert_not_called()
        gemini.assert_not_called()
        openrouter.assert_not_called()


if __name__ == "__main__":
    unittest.main()

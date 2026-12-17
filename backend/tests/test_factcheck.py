import test_safety
import hashlib
import json
import unittest
from unittest.mock import Mock, patch

from app import factcheck


class FactcheckTests(unittest.TestCase):
    def test_domain_scores_match_subdomains_and_unknowns(self):
        config = {
            "trusted_domains": {"reuters.com": "reuters"},
            "untrusted_domains": ["example.bad"],
            "scores": {"trusted": 1, "untrusted": 0, "unknown": 0.5},
        }
        with patch.object(factcheck, "_load_domain_config", return_value=config):
            self.assertEqual(factcheck.score_source_domain("https://news.reuters.com/x"), 1.0)
            self.assertEqual(factcheck.score_source_domain("example.bad"), 0.0)
            self.assertEqual(factcheck.score_source_domain("unknown.test"), 0.5)

    def test_thin_evidence_cannot_become_verified_or_disputed(self):
        output = json.dumps({
            "verdict": "verified",
            "confidence": 0.99,
            "reasons": ["One source supports the claim."],
            "sources": ["https://example.com/article"],
        })

        result = factcheck._validate_assessment(
            output,
            {"https://example.com/article"},
            evidence_thin=True,
        )

        self.assertEqual(result["verdict"], "unverified")
        self.assertEqual(result["confidence"], 0.49)

    def test_trusted_publisher_without_second_source_is_reported_with_confidence_floor(self):
        output = json.dumps({
            "verdict": "unverified",
            "confidence": 0.2,
            "reasons": ["No second source was found."],
            "sources": [],
        })
        result = factcheck._validate_assessment(
            output, set(), evidence_thin=True, trusted_publisher="Reuters"
        )
        self.assertEqual(result["verdict"], "reported")
        self.assertEqual(result["confidence"], 0.5)
        self.assertEqual(
            result["reasons"][0],
            "Reported by Reuters; not yet confirmed by a second source",
        )

    def test_contradicting_source_keeps_disputed_verdict_for_trusted_publisher(self):
        output = json.dumps({
            "verdict": "reported",
            "confidence": 0.7,
            "reasons": ["A source reports the claim."],
            "sources": [],
        })
        result = factcheck._validate_assessment(
            output, set(), evidence_thin=True, trusted_publisher="Reuters",
            source_contradicts=True,
        )
        self.assertEqual(result["verdict"], "disputed")

    def test_two_independent_trusted_sources_can_be_verified(self):
        output = json.dumps({
            "verdict": "verified", "confidence": 0.8,
            "reasons": ["Two trusted sources report the claim."], "sources": [],
        })
        result = factcheck._validate_assessment(
            output, set(), evidence_thin=False, trusted_publisher=None
        )
        self.assertEqual(result["verdict"], "verified")

    def test_validation_rejects_sources_not_in_evidence(self):
        output = json.dumps({
            "verdict": "disputed",
            "confidence": 0.8,
            "reasons": ["A review disagrees."],
            "sources": ["https://made-up.example/fact-check"],
        })
        with self.assertRaises(ValueError):
            factcheck._validate_assessment(output, set(), evidence_thin=False)

    def test_reported_is_an_allowed_assessment_verdict(self):
        output = json.dumps({
            "verdict": "reported", "confidence": 0.5,
            "reasons": ["Reported by Reuters; not yet confirmed by a second source"],
            "sources": [],
        })
        result = factcheck._validate_assessment(output, set(), evidence_thin=False)
        self.assertEqual(result["verdict"], "reported")

    def test_only_top_or_trending_clusters_trigger_a_check(self):
        article = {"title": "Headline", "url": "https://example.com/story", "sort": "latest"}
        with patch.object(factcheck, "_database_client") as database, \
                patch.object(factcheck, "_web_results") as search, \
                patch.object(factcheck, "llm_call") as llm:
            result = factcheck.check_claim(article)

        self.assertEqual(result["status"], "skipped")
        database.assert_not_called()
        search.assert_not_called()
        llm.assert_not_called()

    def test_check_claim_caches_result_by_article_hash(self):
        article_url = "https://reuters.com/example"
        article = {
            "id": hashlib.sha256(article_url.encode()).hexdigest(),
            "url": article_url,
            "title": "Claim headline",
            "cluster_id": "cluster-1",
            "sort": "top",
        }
        cached = {"verdict": "unverified", "confidence": 0.2}
        client = object()
        with patch.object(factcheck, "_database_client", return_value=client), \
                patch.object(factcheck, "_cached_result", return_value=cached) as lookup, \
                patch.object(factcheck, "_google_fact_checks") as google, \
                patch.object(factcheck, "_web_results") as search, \
                patch.object(factcheck, "llm_call") as llm:
            result = factcheck.check_claim(article)

        self.assertEqual(result, cached)
        lookup.assert_called_once_with(client, article["id"])
        google.assert_not_called()
        search.assert_not_called()
        llm.assert_not_called()

    def test_check_claim_sends_evidence_to_smart_json_call_and_saves(self):
        article_url = "https://reuters.com/example"
        article_hash = hashlib.sha256(article_url.encode()).hexdigest()
        article = {
            "id": article_hash,
            "url": article_url,
            "title": "Claim headline",
            "cluster_id": "cluster-1",
            "sort": "trending",
        }
        config = {
            "trusted_domains": {
                "reuters.com": "reuters",
                "apnews.com": "ap",
            },
            "untrusted_domains": [],
            "scores": {"trusted": 1, "untrusted": 0, "unknown": 0.5},
        }
        web_result = {
            "domain": "apnews.com",
            "title": "Claim report",
            "snippet": "The report covers the claim.",
            "url": "https://apnews.com/article",
        }
        llm_result = {
            "verdict": "verified",
            "confidence": 0.9,
            "reasons": ["Two independent trusted domains report the claim."],
            "sources": [web_result["url"]],
        }
        client = object()
        with patch.object(factcheck, "_database_client", return_value=client), \
                patch.object(factcheck, "_cached_result", return_value=None), \
                patch.object(factcheck, "_load_domain_config", return_value=config), \
                patch.object(factcheck, "_google_fact_checks", return_value=[]), \
                patch.object(factcheck, "_web_results", return_value=[web_result]), \
                patch.object(factcheck, "llm_call", return_value=json.dumps(llm_result)) as llm, \
                patch.object(factcheck, "_save_result") as save:
            result = factcheck.check_claim(article)

        self.assertEqual(result["verdict"], "verified")
        self.assertEqual(result["trusted_source_count"], 2)
        self.assertEqual(result["source_domain_score"], 1.0)
        self.assertEqual(result["article_hash"], article_hash)
        llm_args = llm.call_args.args
        self.assertEqual(llm_args[1:], ("smart",))
        self.assertTrue(llm.call_args.kwargs["json_mode"])
        self.assertIn("ONLY", llm_args[0][0]["content"])
        save.assert_called_once_with(client, article_hash, result)

    def test_counts_distinct_trusted_domains_only(self):
        config = {"reuters.com": "reuters", "apnews.com": "ap"}
        count = factcheck._trusted_source_count(
            "reuters.com",
            [{"domain": "www.reuters.com"}],
            [
                {"domain": "apnews.com"},
                {"domain": "apnews.com"},
                {"domain": "unknown.test"},
            ],
            config,
        )
        self.assertEqual(count, 2)

    def test_untrusted_domain_is_not_counted_even_if_also_allowlisted(self):
        count = factcheck._trusted_source_count(
            "reuters.com",
            [],
            [],
            {"reuters.com": "reuters"},
            ["reuters.com"],
        )
        self.assertEqual(count, 0)

    def test_tavily_search_returns_at_most_five_results(self):
        response = Mock()
        response.json.return_value = {
            "results": [
                {
                    "url": f"https://source-{index}.example/story",
                    "title": f"Result {index}",
                    "content": f"Snippet {index}",
                }
                for index in range(6)
            ]
        }
        with patch.object(factcheck.requests, "post", return_value=response) as post:
            results = factcheck._tavily_results("A headline", "test-key")

        self.assertEqual(len(results), 5)
        self.assertEqual(results[0]["domain"], "source-0.example")
        self.assertEqual(post.call_args.kwargs["json"]["max_results"], 5)

    def test_google_fact_check_search_uses_headline_and_extracts_reviews(self):
        response = Mock()
        response.json.return_value = {
            "claims": [{
                "text": "Claim text",
                "claimReview": [{
                    "publisher": {"name": "FactCheck", "site": "factcheck.org"},
                    "url": "https://factcheck.org/review",
                    "title": "Review title",
                    "textualRating": "False",
                }],
            }]
        }
        with patch.dict("os.environ", {"GOOGLE_FACTCHECK_API_KEY": "test-key"}), \
                patch.object(factcheck.requests, "get", return_value=response) as get:
            reviews = factcheck._google_fact_checks("Headline claim")

        self.assertEqual(reviews[0]["domain"], "factcheck.org")
        self.assertEqual(reviews[0]["rating"], "False")
        self.assertEqual(get.call_args.kwargs["params"]["query"], "Headline claim")

    def test_trusted_alias_domains_count_as_one_independent_source(self):
        count = factcheck._trusted_source_count(
            None,
            [],
            [{"domain": "bbc.com"}, {"domain": "bbc.co.uk"}],
            {"bbc.com": "bbc", "bbc.co.uk": "bbc"},
        )
        self.assertEqual(count, 1)

    def test_trusted_source_count_filters_unrelated_search_results(self):
        count = factcheck._trusted_source_count(
            None,
            [],
            [
                {
                    "domain": "apnews.com",
                    "title": "City water plan approved by the local mayor",
                    "snippet": "The council approved the plan.",
                },
                {
                    "domain": "reuters.com",
                    "title": "New housing study released",
                    "snippet": "The report covers local city housing.",
                },
            ],
            {"apnews.com": "ap", "reuters.com": "reuters"},
            headline="Local mayor approves city water plan",
        )
        self.assertEqual(count, 1)


if __name__ == "__main__":
    unittest.main()

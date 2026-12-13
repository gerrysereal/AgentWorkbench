"""Unit test Phase 11: billing pure helpers (quota, plan, BYOK matching)."""

import unittest

import billing


class QuotaTests(unittest.TestCase):
    def test_unlimited_when_zero(self):
        status = billing.quota_status(10_000_000, 999.0, 0, 0.0)
        self.assertTrue(status["ok"])

    def test_within_quota(self):
        status = billing.quota_status(100, 1.5, 1000, 10.0)
        self.assertTrue(status["ok"])

    def test_over_tokens(self):
        status = billing.quota_status(1000, 0.0, 1000, 10.0)
        self.assertFalse(status["ok"])

    def test_over_cost(self):
        status = billing.quota_status(10, 10.0, 1000, 10.0)
        self.assertFalse(status["ok"])


class PlanTests(unittest.TestCase):
    def test_admin_unlimited(self):
        self.assertEqual(billing.default_plan("admin"), "unlimited")

    def test_non_admin_free(self):
        self.assertEqual(billing.default_plan("user"), "free")
        self.assertEqual(billing.default_plan("viewer"), "free")

    def test_plan_limits_known(self):
        for plan in ("free", "pro", "team", "unlimited"):
            self.assertIn(plan, billing.PLAN_LIMITS)


class ByokMatchTests(unittest.TestCase):
    def test_prefix_match(self):
        entries = [{"model_prefix": "gpt-", "provider": "openai"}, {"model_prefix": "claude-", "provider": "anthropic"}]
        hit = billing.match_byok(entries, "GPT-4o-mini")
        self.assertIsNotNone(hit)
        self.assertEqual(hit["provider"], "openai")

    def test_no_match(self):
        entries = [{"model_prefix": "claude-", "provider": "anthropic"}]
        self.assertIsNone(billing.match_byok(entries, "gpt-4o"))

    def test_empty_prefix_ignored(self):
        entries = [{"model_prefix": "", "provider": "openai"}]
        self.assertIsNone(billing.match_byok(entries, "gpt-4o"))

    def test_empty_model(self):
        self.assertIsNone(billing.match_byok([{"model_prefix": "gpt-"}], ""))


if __name__ == "__main__":
    unittest.main()
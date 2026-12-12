"""Unit test Phase 3: routing heuristik, kompresi, pruning, cost, cache eligibility."""

import unittest

import optimization as opt


class CompressContextTests(unittest.TestCase):
    def test_removes_ansi_and_extra_whitespace(self):
        out = opt.compress_context("line\x1b[31m one  with   spaces\x1b[0m\n\n\nline two")
        self.assertNotIn("\x1b", out)
        self.assertIn("line one with spaces", out)
        self.assertIn("line two", out)

    def test_dedupes_consecutive_lines(self):
        out = opt.compress_context("dup\ndup\ndup\nother")
        self.assertEqual(out.count("dup"), 1)
        self.assertIn("other", out)

    def test_truncates_with_marker(self):
        text = "x" * 2000 + "\nend"
        out = opt.compress_context(text, max_chars=100)
        self.assertLessEqual(len(out), 130)
        self.assertIn("[...konteks dipangkas...]", out)
        self.assertIn("end", out)


class PruneHistoryTests(unittest.TestCase):
    def test_keeps_recent_turns_within_budget(self):
        turns = [("user", "a" * 100), ("assistant", "b" * 100), ("user", "c" * 100)]
        pruned = opt.prune_history(turns, 250)
        self.assertEqual([t[0] for t in pruned], ["assistant", "user"])

    def test_zero_budget_returns_empty(self):
        self.assertEqual(opt.prune_history([("user", "x")], 0), [])


class IntelligentRouteTests(unittest.TestCase):
    def test_offensive_mode(self):
        d = opt.intelligent_route("code", "offensive", "tugas biasa")
        self.assertEqual(d.tier, "offensive")

    def test_devsecops_domain(self):
        d = opt.intelligent_route("devsecops", "auto", "tugas biasa")
        self.assertEqual(d.tier, "code")

    def test_office_domain(self):
        d = opt.intelligent_route("office", "auto", "cari dokumen")
        self.assertEqual(d.tier, "fast")

    def test_code_signal(self):
        d = opt.intelligent_route("infra", "auto", "tolong refactor function ini ```def foo():```")
        self.assertEqual(d.tier, "code")

    def test_lightweight_task_uses_fast(self):
        d = opt.intelligent_route("infra", "auto", "halo")
        self.assertEqual(d.tier, "fast")

    def test_complex_task_uses_worker(self):
        task = "Jelaskan dan analisis arsitektur sistem ini secara menyeluruh " * 5
        d = opt.intelligent_route("infra", "deep", task, context_len=5000)
        self.assertEqual(d.tier, "worker")


class CacheEligibilityTests(unittest.TestCase):
    def test_offensive_not_cached(self):
        self.assertFalse(opt.cache_eligible("code", "offensive", False, False))

    def test_tools_and_auth_not_cached(self):
        self.assertFalse(opt.cache_eligible("code", "auto", True, False))
        self.assertFalse(opt.cache_eligible("code", "auto", False, True))

    def test_plain_advisory_cached(self):
        self.assertTrue(opt.cache_eligible("code", "auto", False, False))


class CostTests(unittest.TestCase):
    def test_estimate_cost(self):
        pricing = {"model-a": (2.0, 8.0)}
        cost = opt.estimate_cost("model-a", 1_000_000, 500_000, pricing)
        self.assertAlmostEqual(cost, 2.0 + 4.0)

    def test_estimate_cost_substring_match(self):
        pricing = {"model-a": (1.0, 1.0)}
        cost = opt.estimate_cost("Model-A-2025", 1_000_000, 0, pricing)
        self.assertAlmostEqual(cost, 1.0)

    def test_unknown_model_costs_zero(self):
        self.assertEqual(opt.estimate_cost("unknown", 100, 100, {"x": (1, 1)}), 0.0)

    def test_load_pricing_dict_and_list(self):
        p = opt.load_pricing('{"a": {"input": 1, "output": 2}, "b": [3, 4]}')
        self.assertEqual(p["a"], (1.0, 2.0))
        self.assertEqual(p["b"], (3.0, 4.0))


class FallbackInfoTests(unittest.TestCase):
    def test_first_model_no_fallback(self):
        attempt, used = opt.fallback_info("m1", ["m1", "m2"])
        self.assertEqual((attempt, used), (1, False))

    def test_later_model_means_fallback(self):
        attempt, used = opt.fallback_info("m2", ["m1", "provider:m2"])
        self.assertEqual((attempt, used), (2, True))

    def test_unknown_model(self):
        self.assertEqual(opt.fallback_info("zzz", ["m1"]), (1, False))


if __name__ == "__main__":
    unittest.main()
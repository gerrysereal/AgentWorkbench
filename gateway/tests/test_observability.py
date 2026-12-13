"""Unit test Phase 9: observability rendering & eval matching."""

import unittest

import observability as obs


class PrometheusTests(unittest.TestCase):
    def test_render_with_and_without_labels(self):
        text = obs.render_prometheus([
            ("agentworkbench_requests_total", {}, 3.0),
            ("agentworkbench_tokens_total", {"type": "input"}, 120.0),
        ])
        self.assertIn("# TYPE agentworkbench_requests_total gauge", text)
        self.assertIn("agentworkbench_requests_total 3.0", text)
        self.assertIn('agentworkbench_tokens_total{type="input"} 120.0', text)

    def test_label_quotes_escaped(self):
        text = obs.render_prometheus([("m", {"a": 'x"y'}, 1.0)])
        self.assertIn('a="x\'y"', text)


class MatchExpectedTests(unittest.TestCase):
    def test_all_present_case_insensitive(self):
        ok, missing = obs.match_expected("Hasilnya 42 OK", ["42", "ok"])
        self.assertTrue(ok)
        self.assertEqual(missing, [])

    def test_missing(self):
        ok, missing = obs.match_expected("tidak ada", ["42"])
        self.assertFalse(ok)
        self.assertEqual(missing, ["42"])


if __name__ == "__main__":
    unittest.main()
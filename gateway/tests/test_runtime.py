"""Unit test Phase 4: dekomposisi tugas, quality gate, memory, tool permission."""

import unittest

import runtime


class DecomposeTests(unittest.TestCase):
    def test_short_simple_task_not_decomposed(self):
        self.assertFalse(runtime.should_decompose("auto", "halo"))

    def test_deep_mode_always_decompose(self):
        self.assertTrue(runtime.should_decompose("deep", "apa saja"))

    def test_offensive_never_decompose(self):
        self.assertFalse(runtime.should_decompose("offensive", "audit target"))

    def test_numbered_list_decomposes(self):
        self.assertTrue(runtime.should_decompose("auto", "1. foo\n2. bar\n3. baz"))

    def test_heuristic_splits_numbered(self):
        steps = runtime.decompose_heuristic("1. foo\n2. bar\n3. baz", 5)
        self.assertEqual(len(steps), 3)
        self.assertEqual(steps[0].index, 0)

    def test_heuristic_single(self):
        steps = runtime.decompose_heuristic("satu kalimat", 5)
        self.assertEqual(len(steps), 1)
        self.assertIn("satu kalimat", steps[0].prompt)


class QualityTests(unittest.TestCase):
    def test_empty_scores_zero(self):
        score, issues = runtime.assess_output_quality("")
        self.assertEqual(score, 0)
        self.assertIn("kosong", issues)

    def test_good_answer_scores_high(self):
        score, issues = runtime.assess_output_quality("Hasil analisis menunjukkan kesimpulan A dengan bukti B.")
        self.assertGreaterEqual(score, 60)

    def test_refusal_penalized(self):
        score, issues = runtime.assess_output_quality("Maaf, saya tidak dapat melakukannya.")
        self.assertLess(score, 50)
        self.assertTrue(any("refusal" in i or "ketidakmampuan" in i for i in issues))


class MemoryTests(unittest.TestCase):
    def test_empty_notes(self):
        self.assertEqual(runtime.build_memory_block([]), "")

    def test_builds_block(self):
        out = runtime.build_memory_block([("k1", "content1"), ("k2", "content2")])
        self.assertIn("<memory>", out)
        self.assertIn("</memory>", out)
        self.assertIn("[k1]: content1", out)


if __name__ == "__main__":
    unittest.main()
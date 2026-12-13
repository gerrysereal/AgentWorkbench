"""Unit test Phase 12: workflow topo sort, scoring, chunking."""

import unittest

import workbench


class TopoSortTests(unittest.TestCase):
    def test_orders_dependencies_first(self):
        steps = [
            {"id": "review", "depends_on": ["code"]},
            {"id": "code", "depends_on": ["plan"]},
            {"id": "plan"},
        ]
        ordered = workbench.topo_sort(steps)
        self.assertEqual([s["id"] for s in ordered], ["plan", "code", "review"])

    def test_detects_cycle(self):
        with self.assertRaises(ValueError):
            workbench.topo_sort([{"id": "a", "depends_on": ["b"]}, {"id": "b", "depends_on": ["a"]}])

    def test_missing_dependency(self):
        with self.assertRaises(ValueError):
            workbench.topo_sort([{"id": "a", "depends_on": ["ghost"]}])

    def test_duplicate_id(self):
        with self.assertRaises(ValueError):
            workbench.topo_sort([{"id": "a"}, {"id": "a"}])

    def test_missing_id(self):
        with self.assertRaises(ValueError):
            workbench.topo_sort([{"prompt": "x"}])


class ValidateWorkflowTests(unittest.TestCase):
    def test_accepts_definition_wrapper(self):
        steps = workbench.validate_workflow({"steps": [{"id": "a", "prompt": "hello"}]})
        self.assertEqual(len(steps), 1)

    def test_rejects_empty(self):
        with self.assertRaises(ValueError):
            workbench.validate_workflow({"steps": []})

    def test_rejects_missing_prompt(self):
        with self.assertRaises(ValueError):
            workbench.validate_workflow({"steps": [{"id": "a"}]})


class ScoreTests(unittest.TestCase):
    def test_mixed_results(self):
        summary = workbench.score_results([{"ok": True}, {"ok": False}, {"ok": True}])
        self.assertEqual(summary["passed"], 2)
        self.assertEqual(summary["total"], 3)
        self.assertAlmostEqual(summary["score"], 0.6667, places=4)

    def test_empty(self):
        self.assertEqual(workbench.score_results([])["score"], 0.0)


class ChunkTests(unittest.TestCase):
    def test_short_text_single_chunk(self):
        self.assertEqual(workbench.chunk_text("hello"), ["hello"])

    def test_overlap_produces_multiple_chunks(self):
        text = "a" * 2500
        chunks = workbench.chunk_text(text, size=1000, overlap=100)
        self.assertGreaterEqual(len(chunks), 3)
        self.assertTrue(all(len(c) <= 1000 for c in chunks))

    def test_empty(self):
        self.assertEqual(workbench.chunk_text("   "), [])


if __name__ == "__main__":
    unittest.main()
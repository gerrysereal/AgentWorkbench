"""Unit test kompresi output tool (Phase 3)."""

import unittest

from tool_output import compress_tool_output


class CompressToolOutputTests(unittest.TestCase):
    def test_strips_ansi_and_control_chars(self):
        out = compress_tool_output("\x1b[32mok\x1b[0m\x07\x08done")
        self.assertEqual(out, "okdone")

    def test_dedupes_consecutive_lines(self):
        self.assertEqual(compress_tool_output("x\nx\nx\ny"), "x\ny")

    def test_truncates_with_marker(self):
        out = compress_tool_output("a" * 3000, max_chars=500)
        self.assertLessEqual(len(out), 550)
        self.assertIn("[...output tool dipangkas...]", out)

    def test_empty(self):
        self.assertEqual(compress_tool_output(""), "")


if __name__ == "__main__":
    unittest.main()
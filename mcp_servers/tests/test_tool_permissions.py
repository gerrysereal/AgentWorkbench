"""Unit test tool permission mcp-hub (Phase 4)."""

import unittest

import tool_permissions as tp


class ToolPermissionMCPTests(unittest.TestCase):
    def test_admin_all(self):
        for tool in ("run_nuclei_scan", "audit_github_repo", "db_health_overview"):
            self.assertTrue(tp.tool_allowed("admin", tool))

    def test_secops_can_scan(self):
        self.assertTrue(tp.tool_allowed("secops", "audit_web_target"))
        self.assertFalse(tp.tool_allowed("secops", "validate_sql_schema"))

    def test_qa_can_validate_sql(self):
        self.assertTrue(tp.tool_allowed("qa", "validate_sql_schema"))

    def test_empty_role_denied(self):
        self.assertFalse(tp.tool_allowed("", "audit_github_repo"))


if __name__ == "__main__":
    unittest.main()
"""Unit test Phase 8: MCP registry helpers (permission, kredensial, filter)."""

import unittest

import mcp_registry as reg


class SecretTests(unittest.TestCase):
    def test_mask_secret(self):
        self.assertEqual(reg.mask_secret(""), "")
        self.assertEqual(reg.mask_secret("abc"), "***")
        self.assertEqual(reg.mask_secret("sk-1234567890"), "sk-...890")

    def test_encrypt_decrypt_roundtrip(self):
        data = {"Authorization": "Bearer secret-token", "X-Custom": "value"}
        token = reg.encrypt_secrets(data)
        self.assertIsInstance(token, str)
        self.assertNotIn("secret-token", token)
        self.assertEqual(reg.decrypt_secrets(token), data)

    def test_decrypt_empty(self):
        self.assertEqual(reg.decrypt_secrets(None), {})
        self.assertEqual(reg.decrypt_secrets("not-a-token"), {})


class PermissionTests(unittest.TestCase):
    def test_admin_always_allowed(self):
        self.assertTrue(reg.role_allowed({"allowed_roles": ["qa"]}, "admin"))

    def test_empty_roles_means_all(self):
        self.assertTrue(reg.role_allowed({"allowed_roles": []}, "viewer"))

    def test_role_must_match(self):
        self.assertTrue(reg.role_allowed({"allowed_roles": ["qa", "secops"]}, "qa"))
        self.assertFalse(reg.role_allowed({"allowed_roles": ["qa"]}, "viewer"))


class FilterToolsTests(unittest.TestCase):
    def test_empty_allowlist_keeps_all(self):
        tools = [{"name": "a"}, {"name": "b"}]
        self.assertEqual(len(reg.filter_tools(tools, [])), 2)

    def test_filters_by_name(self):
        tools = [{"name": "audit"}, {"name": "probe"}, {"name": "nuclei"}]
        out = reg.filter_tools(tools, ["AUDIT", "nuclei"])
        self.assertEqual([t["name"] for t in out], ["audit", "nuclei"])


class PublicServerTests(unittest.TestCase):
    def test_hides_secret_values(self):
        server = {
            "server_id": "s1", "name": "n", "transport": "http", "endpoint": "http://x",
            "args": [], "builtin": False, "enabled": True,
            "allowed_roles": ["qa"], "allowed_tools": [],
            "headers_enc": "enc", "env_enc": None,
            "_headers": {"Authorization": "Bearer secret"},
            "_env": {},
        }
        pub = reg.public_server(server)
        self.assertIn("Authorization", pub["header_names"])
        self.assertTrue(pub["has_credentials"])
        self.assertNotIn("Bearer secret", str(pub))


if __name__ == "__main__":
    unittest.main()
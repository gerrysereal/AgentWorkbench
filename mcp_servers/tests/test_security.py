"""Unit test keamanan Phase 1: Auth Guard ownership binding, enkripsi at-rest,
SSRF hardening, dan local execution permission model."""

import unittest
from unittest import mock

import auth_vault
import exec_policy


class ValidatePublicUrlTests(unittest.TestCase):
    def test_rejects_userinfo_credentials(self):
        with self.assertRaises(ValueError):
            auth_vault.validate_public_url("http://user:pass@example.com/")

    def test_rejects_private_ip_literal(self):
        with self.assertRaises(ValueError):
            auth_vault.validate_public_url("http://127.0.0.1/")

    def test_rejects_blocked_port(self):
        with self.assertRaises(ValueError):
            auth_vault.validate_public_url("http://example.com:22/")


@mock.patch(
    "auth_vault.validate_public_url",
    return_value=("https://example.com/", "example.com", 443),
)
class VaultOwnershipTests(unittest.TestCase):
    def setUp(self):
        auth_vault._VAULT.clear()

    def tearDown(self):
        auth_vault._VAULT.clear()

    def test_store_encrypts_credentials_at_rest(self, _mock_validate):
        info = auth_vault.store_ephemeral_auth(
            "alice", "https://example.com/", "Authorization: Bearer secret-token-123456"
        )
        entry = auth_vault._VAULT[info["auth_ref"]]
        self.assertNotIn("secret-token-123456", entry.headers_enc)
        self.assertNotIn("secret-token-123456", entry.secrets_enc)

    def test_resolve_requires_matching_owner(self, _mock_validate):
        info = auth_vault.store_ephemeral_auth(
            "alice", "https://example.com/", "Authorization: Bearer secret-token-123456"
        )
        headers, secrets_list = auth_vault.resolve_ephemeral_auth(
            info["auth_ref"], "https://example.com/api", owner_id="alice"
        )
        self.assertEqual(headers["Authorization"], "Bearer secret-token-123456")
        self.assertIn("secret-token-123456", secrets_list)

    def test_resolve_rejects_wrong_owner(self, _mock_validate):
        info = auth_vault.store_ephemeral_auth(
            "alice", "https://example.com/", "Authorization: Bearer secret-token-123456"
        )
        with self.assertRaises(ValueError):
            auth_vault.resolve_ephemeral_auth(
                info["auth_ref"], "https://example.com/api", owner_id="bob"
            )

    def test_resolve_rejects_missing_actor(self, _mock_validate):
        info = auth_vault.store_ephemeral_auth(
            "alice", "https://example.com/", "Authorization: Bearer secret-token-123456"
        )
        with self.assertRaises(ValueError):
            auth_vault.resolve_ephemeral_auth(info["auth_ref"], "https://example.com/api")

    def test_revoke_only_by_owner(self, _mock_validate):
        info = auth_vault.store_ephemeral_auth(
            "alice", "https://example.com/", "Authorization: Bearer secret-token-123456"
        )
        self.assertFalse(auth_vault.revoke_ephemeral_auth(info["auth_ref"], owner_id="bob"))
        self.assertTrue(auth_vault.revoke_ephemeral_auth(info["auth_ref"], owner_id="alice"))


class ExecPolicyTests(unittest.TestCase):
    def test_denies_unlisted_binary(self):
        with self.assertRaises(exec_policy.ExecutionDenied):
            exec_policy.assert_allowed(["bash", "-c", "id"])

    def test_allows_scanner_binaries(self):
        exec_policy.assert_allowed(["nuclei", "-version"])
        exec_policy.assert_allowed(["gitleaks", "version"])
        exec_policy.assert_allowed(["trivy", "--version"])

    def test_sanitized_env_drops_secrets(self):
        with mock.patch.dict(
            "os.environ", {"PATH": "/usr/bin", "MCP_AUTH_TOKEN": "super-secret"}, clear=True
        ):
            env = exec_policy.sanitized_env()
        self.assertEqual(env["PATH"], "/usr/bin")
        self.assertNotIn("MCP_AUTH_TOKEN", env)


if __name__ == "__main__":
    unittest.main()
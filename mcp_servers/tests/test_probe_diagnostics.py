"""Offline regression coverage for MCP probe diagnostics."""

import socket
import unittest
from unittest import mock

import httpx
import web_scanner


class ProbeDiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    async def run_probe(self, handler, checks="headers"):
        original_client = httpx.AsyncClient
        request_count = 0

        def wrapped_handler(request):
            nonlocal request_count
            request_count += 1
            return handler(request)

        def client_factory(**kwargs):
            return original_client(transport=httpx.MockTransport(wrapped_handler), **kwargs)

        with (
            mock.patch.object(
                web_scanner, "validate_public_url",
                return_value=("https://example.com/healthz", "example.com", 443),
            ),
            mock.patch.object(
                web_scanner, "resolve_ephemeral_auth", return_value=({}, []),
            ),
            mock.patch.object(web_scanner.httpx, "AsyncClient", side_effect=client_factory),
        ):
            result = await web_scanner.probe_web_endpoint_async(
                "https://example.com/healthz", checks=checks
            )
        return result, request_count

    async def test_empty_timeout_is_reported_by_type(self):
        def handler(request):
            raise httpx.ConnectTimeout("", request=request)

        with self.assertLogs(web_scanner.logger, "WARNING") as logs:
            result, count = await self.run_probe(handler)

        self.assertEqual(count, 1)
        self.assertIn("ConnectTimeout", result)
        self.assertIn("HTTP status unavailable", result)
        self.assertIn("check=headers error_type=ConnectTimeout", logs.output[0])
        self.assertNotIn("error ()", result)

    async def test_exception_details_are_not_leaked(self):
        confidential = "authorization=secret-fixture"

        def handler(request):
            try:
                raise socket.gaierror(confidential)
            except socket.gaierror as cause:
                raise httpx.ConnectError(confidential, request=request) from cause

        with self.assertLogs(web_scanner.logger, "WARNING") as logs:
            result, count = await self.run_probe(handler)

        self.assertEqual(count, 1)
        self.assertIn("ConnectError <- gaierror", result)
        self.assertIn("ConnectError <- gaierror", logs.output[0])
        self.assertNotIn(confidential, result)
        self.assertNotIn(confidential, "\n".join(logs.output))
        self.assertNotIn("example.com", "\n".join(logs.output))

    async def test_success_reports_observed_http_status(self):
        def handler(request):
            return httpx.Response(200, headers={"cache-control": "no-store"}, text="ok")

        result, count = await self.run_probe(handler)

        self.assertEqual(count, 1)
        self.assertIn("HTTP status=200", result)
        self.assertIn("Cache-Control=`no-store`", result)
        self.assertNotIn("error (", result)

    async def test_cors_failure_is_not_a_negative_finding(self):
        def handler(request):
            raise httpx.ReadTimeout("", request=request)

        with self.assertLogs(web_scanner.logger, "WARNING"):
            result, count = await self.run_probe(handler, checks="cors")

        self.assertEqual(count, 2)
        self.assertIn("incomplete (2 request gagal)", result)
        self.assertIn("ReadTimeout", result)
        self.assertNotIn("tidak ada header ACAO", result)


if __name__ == "__main__":
    unittest.main()

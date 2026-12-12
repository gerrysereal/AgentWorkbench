"""Unit test Phase 5: VS Code / OpenAI compatibility helpers."""

import unittest

import compat


class ExtractApiKeyTests(unittest.TestCase):
    def test_prefers_x_api_key(self):
        self.assertEqual(compat.extract_api_key("Bearer abc", "agk_xyz"), "agk_xyz")

    def test_bearer(self):
        self.assertEqual(compat.extract_api_key("Bearer sk-123", None), "sk-123")

    def test_raw_authorization(self):
        self.assertEqual(compat.extract_api_key("agk_123", None), "agk_123")

    def test_empty(self):
        self.assertEqual(compat.extract_api_key(None, None), None)
        self.assertEqual(compat.extract_api_key("", ""), None)


class ModelCatalogTests(unittest.TestCase):
    def test_payload_shape(self):
        p = compat.model_catalog_payload([("m1", "default"), ("m2", "anthropic")])
        self.assertEqual(p["object"], "list")
        self.assertEqual(len(p["data"]), 2)
        self.assertEqual(p["data"][0]["id"], "m1")
        self.assertEqual(p["data"][0]["owned_by"], "default")
        self.assertEqual(p["data"][0]["object"], "model")


class BuildTaskTests(unittest.TestCase):
    def test_system_user_only(self):
        s, t, h = compat.build_task(
            [{"role": "system", "content": "kaku"}, {"role": "user", "content": "halo"}]
        )
        self.assertEqual(s, "kaku")
        self.assertEqual(t, "halo")
        self.assertEqual(h, [])

    def test_history_preserved(self):
        s, t, h = compat.build_task(
            [
                {"role": "system", "content": "s"},
                {"role": "user", "content": "q1"},
                {"role": "assistant", "content": "a1"},
                {"role": "user", "content": "q2"},
            ]
        )
        self.assertEqual(t, "q2")
        self.assertEqual(h, [("user", "q1"), ("assistant", "a1")])

    def test_multimodal_content(self):
        s, t, h = compat.build_task(
            [{"role": "user", "content": [{"type": "text", "text": "lihat"}, {"type": "image_url"}]}]
        )
        self.assertEqual(t, "lihat")

    def test_no_user_message_falls_back_to_last(self):
        s, t, h = compat.build_task([{"role": "assistant", "content": "hai"}])
        self.assertEqual(t, "hai")


class ResponsesInputTests(unittest.TestCase):
    def test_string(self):
        self.assertEqual(compat.responses_input_to_text("halo"), "halo")

    def test_message_items(self):
        out = compat.responses_input_to_text(
            [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "p"}]}]
        )
        self.assertEqual(out, "p")


class PayloadTests(unittest.TestCase):
    def test_chat_completion_payload(self):
        p = compat.chat_completion_payload("c1", "m", "teks", 10, 5, 15)
        self.assertEqual(p["object"], "chat.completion")
        self.assertEqual(p["choices"][0]["message"]["content"], "teks")
        self.assertEqual(p["usage"]["total_tokens"], 15)

    def test_chat_stream_chunk(self):
        c = compat.chat_stream_chunk("c1", "m", "ab")
        self.assertEqual(c["choices"][0]["delta"]["content"], "ab")
        f = compat.chat_stream_chunk("c1", "m", "", "stop")
        self.assertEqual(f["choices"][0]["finish_reason"], "stop")

    def test_responses_payload(self):
        p = compat.responses_payload("r1", "m", "teks", {"input_tokens": 1, "output_tokens": 2, "total_tokens": 3})
        self.assertEqual(p["object"], "response")
        self.assertEqual(p["output"][0]["content"][0]["text"], "teks")

    def test_responses_events(self):
        d = compat.responses_delta_event("r1", "xy")
        self.assertEqual(d["type"], "response.output_text.delta")
        self.assertEqual(d["delta"], "xy")
        c = compat.responses_completed_event("r1", "m", "teks")
        self.assertEqual(c["type"], "response.completed")


class UsagePayloadTests(unittest.TestCase):
    def test_usage_payload(self):
        p = compat.usage_payload(input_tokens=1, output_tokens=2, total_tokens=3, requests=4, cache_hits=5, cost_usd=0.5)
        self.assertEqual(p["total_tokens"], 3)
        self.assertEqual(p["cache_hits"], 5)
        self.assertEqual(p["cost_usd"], 0.5)


if __name__ == "__main__":
    unittest.main()
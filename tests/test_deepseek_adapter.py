"""DeepSeek adapter contract tests against a local stub server.

No real API key or network is required: the adapter's base URL is redirected to
a loopback HTTP server, so request shaping, token accounting and failure mapping
are verified deterministically.
"""

import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from cryptoguard.errors import SourceUnavailable, ValidationError
from cryptoguard.model import DeepSeekModel, estimate_cost_cny, model_from_env, resolve_model_name


class StubState:
    def __init__(self):
        self.requests = []
        self.responses = []
        self.status = 200
        self.statuses = []


def make_handler(state: StubState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # silence
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            state.requests.append({"path": self.path, "body": body, "auth": self.headers.get("Authorization")})
            status = state.statuses.pop(0) if state.statuses else state.status
            payload = state.responses.pop(0) if state.responses else {"choices": [{"message": {"content": "{}"}}], "usage": {}}
            data = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler


class DeepSeekAdapterTests(unittest.TestCase):
    def setUp(self):
        self.stub = StubState()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.stub))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def model(self, **kwargs):
        return DeepSeekModel(api_key="test-key", base_url=self.base, max_retries=0, **kwargs)

    def respond(self, content, usage=None):
        self.stub.responses.append({
            "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
            "usage": usage or {"prompt_tokens": 0, "completion_tokens": 0},
        })

    # --------------------------------------------------------------- request
    def test_request_shape_disables_thinking_and_demands_json(self):
        self.respond('{"summary": "ok"}', {"prompt_tokens": 1200, "completion_tokens": 300, "prompt_cache_hit_tokens": 200})
        reply = self.model().complete_json("due_diligence", "inspect", {"symbol": "AUR"})
        req = self.stub.requests[0]
        self.assertEqual(req["path"], "/chat/completions")
        self.assertEqual(req["auth"], "Bearer test-key")
        self.assertEqual(req["body"]["model"], "deepseek-flash")
        self.assertEqual(req["body"]["response_format"], {"type": "json_object"})
        self.assertEqual(req["body"]["thinking"], {"type": "disabled"})
        self.assertIn("不可信", req["body"]["messages"][0]["content"])
        self.assertEqual(reply.data["summary"], "ok")

    def test_token_accounting_and_cost(self):
        self.respond('{"a": 1}', {"prompt_tokens": 1000, "completion_tokens": 500, "prompt_cache_hit_tokens": 100})
        reply = self.model().complete_json("strategy", "x", {})
        self.assertEqual(reply.prompt_tokens, 1000)
        self.assertEqual(reply.completion_tokens, 500)
        self.assertEqual(reply.cached_tokens, 100)
        # flash peak: miss 2.0 / hit 0.04 / output 8.0 CNY per 1M tokens
        expected = (900 * 2.0 + 100 * 0.04 + 500 * 8.0) / 1_000_000
        self.assertAlmostEqual(reply.cost_cny, round(expected, 6), places=6)
        self.assertEqual(reply.provider, "deepseek")
        self.assertFalse(reply.degraded)

    def test_cost_formula_uses_peak_prices(self):
        self.assertEqual(estimate_cost_cny("deepseek-flash", 1_000_000, 1_000_000), 10.0)
        self.assertEqual(estimate_cost_cny("deepseek-v4-pro", 1_000_000, 0), 9.0)

    def test_model_aliases_resolve(self):
        for alias in ("ds-4.1-flash", "deepseek-v4.1-flash", "deepseek-flash", "v4.1-flash"):
            self.assertEqual(resolve_model_name(alias), "deepseek-flash")
        with self.assertRaises(ValidationError):
            resolve_model_name("gpt-4o")

    # --------------------------------------------------------------- repair
    def test_invalid_json_is_repaired_once_and_tokens_are_summed(self):
        self.respond("not json at all", {"prompt_tokens": 100, "completion_tokens": 20})
        self.respond('{"summary": "fixed"}', {"prompt_tokens": 150, "completion_tokens": 30})
        reply = self.model().complete_json("due_diligence", "x", {})
        self.assertEqual(reply.data["summary"], "fixed")
        self.assertEqual(reply.prompt_tokens, 250)
        self.assertEqual(len(self.stub.requests), 2)
        self.assertIn("不是合法 JSON", self.stub.requests[1]["body"]["messages"][-1]["content"])

    def test_non_object_json_is_rejected(self):
        self.respond("[1, 2, 3]")
        with self.assertRaises(ValidationError):
            self.model().complete_json("x", "y", {})

    # ------------------------------------------------------------- failures
    def test_unauthorized_maps_to_validation_error(self):
        self.stub.status = 401
        self.respond("{}")
        with self.assertRaises(ValidationError):
            self.model().complete_json("x", "y", {})

    def test_server_error_maps_to_source_unavailable(self):
        self.stub.status = 503
        self.respond("{}")
        with self.assertRaises(SourceUnavailable):
            self.model().complete_json("x", "y", {})

    def test_retry_then_success(self):
        model = DeepSeekModel(api_key="k", base_url=self.base, max_retries=1)
        self.stub.statuses = [502, 200]
        self.respond("{}")
        self.respond('{"ok": true}', {"prompt_tokens": 10, "completion_tokens": 5})
        reply = model.complete_json("x", "y", {})
        self.assertTrue(reply.data["ok"])
        self.assertEqual(len(self.stub.requests), 2)

    # ---------------------------------------------------------------- config
    def test_provider_requires_key(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ValidationError):
                model_from_env("deepseek")


if __name__ == "__main__":
    unittest.main()

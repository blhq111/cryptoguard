"""Local console API tests. Runs a real HTTP server on a loopback ephemeral port."""

import json
import shutil
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from cryptoguard.storage import Repository
from cryptoguard.webapp import make_server

ROOT = Path(__file__).resolve().parents[1]
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cg-web-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.db = str(self.tmp / "state.db")
        Repository(self.db).close()
        self.server = make_server(self.db, "127.0.0.1", 0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def get(self, path):
        try:
            with OPENER.open(self.url(path), timeout=10) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def post(self, path, payload, headers=None):
        body = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.url(path), data=body,
            headers={"Content-Type": "application/json", **(headers or {})},
            method="POST",
        )
        try:
            with OPENER.open(request, timeout=10) as response:
                return response.status, json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    # ------------------------------------------------------------------ static
    def test_console_assets_are_served(self):
        status, body = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn(b"CryptoGuard", body)
        for asset in ("/styles.css", "/app.js"):
            self.assertEqual(self.get(asset)[0], 200, asset)

    def test_path_traversal_is_blocked(self):
        for path in ("/../server.py", "/..%2f..%2fetc%2fpasswd", "/%2e%2e/%2e%2e/etc/passwd"):
            status, _ = self.get(path)
            self.assertEqual(status, 404, path)

    def test_health(self):
        status, body = self.get("/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ok"])

    # --------------------------------------------------------------------- api
    def test_bootstrap_shape(self):
        status, body = self.get("/api/bootstrap")
        payload = json.loads(body)
        self.assertEqual(status, 200)
        for key in ("summary", "runs", "tools", "system", "tool_stats"):
            self.assertIn(key, payload)
        self.assertFalse(payload["system"]["real_trading"])
        self.assertEqual(len(payload["tools"]), 9)

    def test_create_approve_and_complete(self):
        status, created = self.post("/api/runs", {"goal": "评估虚构 AuroraDAO 的治理风险", "fixture": "aurora", "provider": "mock"})
        self.assertEqual(status, 201, created)
        run_id = created["run_id"]
        self.assertEqual(created["state"], "AWAITING_APPROVAL")

        payload = json.loads(self.get(f"/api/runs/{run_id}")[1])
        self.assertEqual(payload["state"], "AWAITING_APPROVAL")
        self.assertEqual(payload["decision"], None)

        status, approved = self.post(f"/api/runs/{run_id}/approve", {"actor": "unit-test", "resume": True})
        self.assertEqual(status, 200, approved)

        for _ in range(60):
            payload = json.loads(self.get(f"/api/runs/{run_id}")[1])
            if payload["state"] in ("COMPLETED", "FAILED"):
                break
            time.sleep(0.25)
        self.assertEqual(payload["state"], "COMPLETED", payload["run"].get("error"))
        self.assertEqual(payload["decision"], "BLOCKED_PENDING_HUMAN_RISK_REVIEW")
        self.assertTrue(payload["evaluation"]["passed"])
        self.assertEqual(payload["approvals"][0]["actor"], "unit-test")
        self.assertEqual(len(payload["stages"]), 11)
        self.assertTrue(payload["artifacts"]["final_report"]["markdown"])

    def test_write_guards(self):
        body = json.dumps({"goal": "x"}).encode()
        request = urllib.request.Request(self.url("/api/runs"), data=body, headers={"Content-Type": "text/plain"}, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            OPENER.open(request, timeout=10)
        self.assertEqual(ctx.exception.code, 415)

        status, _ = self.post("/api/runs", {"goal": "x"}, headers={"Origin": "https://evil.example"})
        self.assertEqual(status, 403)

        status, payload = self.post("/api/runs", {"goal": "   "})
        self.assertEqual(status, 400)
        self.assertIn("目标", payload["error"])

    def test_unknown_run_returns_404(self):
        status, _ = self.get("/api/runs/run_doesnotexist")
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()

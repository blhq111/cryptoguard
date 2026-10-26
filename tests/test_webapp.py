"""Local console API tests. Runs a real HTTP server on a loopback ephemeral port."""

import json
import shutil
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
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

    # ------------------------------------------------------- chat / RAG / RSI
    def test_library_ingest_search_and_delete(self):
        status, created = self.post("/api/library/text", {
            "title": "AUR 风险备忘",
            "text": "AUR 前十大持有人合计 68%，下一次解锁占流通量 12%，年度激励高于协议收入。",
            "tags": ["AUR"],
        })
        self.assertEqual(status, 201, created)
        doc_id = created["document"]["doc_id"]

        payload = json.loads(self.get("/api/library")[1])
        self.assertEqual(payload["stats"]["documents"], 1)
        self.assertEqual(payload["documents"][0]["doc_id"], doc_id)

        status, search = self.get("/api/library/search?q=" + urllib.parse.quote("前十大持有人") + "&k=3")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(search)["results"])

        status, empty = self.get("/api/library/search?q=" + urllib.parse.quote("创始人学历"))
        self.assertEqual(json.loads(empty)["results"], [], "unrelated query must not fabricate a hit")

        request = urllib.request.Request(self.url("/api/library/" + doc_id), method="DELETE")
        with OPENER.open(request, timeout=10) as response:
            self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(self.get("/api/library")[1])["stats"]["documents"], 0)

    def test_seed_endpoint_loads_examples(self):
        status, body = self.post("/api/library/seed", {})
        self.assertEqual(status, 200, body)
        self.assertGreaterEqual(body["documents"], 4)

    def test_chat_session_roundtrip(self):
        self.post("/api/library/seed", {})
        status, created = self.post("/api/chat/sessions", {"title": "测试会话"})
        self.assertEqual(status, 201)
        session_id = created["session"]["session_id"]

        status, answer = self.post(f"/api/chat/sessions/{session_id}/messages", {"text": "AUR 下一次解锁占流通量多少"})
        self.assertEqual(status, 200, answer)
        self.assertIn(answer["mode"], ("extractive", "llm", "refusal"))
        self.assertTrue(answer["message"]["citations"] or answer["mode"] == "refusal")

        history = json.loads(self.get(f"/api/chat/sessions/{session_id}")[1])
        self.assertEqual(len(history["messages"]), 2)

        message_id = answer["message"]["message_id"]
        status, feedback = self.post(f"/api/chat/messages/{message_id}/feedback", {"signal": "up"})
        self.assertEqual(status, 200)
        self.assertTrue(feedback["ok"])

        sessions = json.loads(self.get("/api/chat/sessions")[1])
        self.assertEqual(sessions["sessions"][0]["session_id"], session_id)
        self.assertEqual(sessions["mode"], "extractive")

        request = urllib.request.Request(self.url(f"/api/chat/sessions/{session_id}"), method="DELETE")
        with OPENER.open(request, timeout=10) as response:
            self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(self.get("/api/chat/sessions")[1])["sessions"], [])

    def test_chat_rejects_empty_question(self):
        _, created = self.post("/api/chat/sessions", {})
        session_id = created["session"]["session_id"]
        status, payload = self.post(f"/api/chat/sessions/{session_id}/messages", {"text": "  "})
        self.assertEqual(status, 400)
        self.assertIn("不能为空", payload["error"])

    def test_memory_endpoints(self):
        status, created = self.post("/api/memory", {"text": "我更关注解锁风险", "kind": "preference"})
        self.assertEqual(status, 201)
        memory_id = created["item"]["memory_id"]
        self.assertEqual(created["item"]["status"], "confirmed")

        listing = json.loads(self.get("/api/memory")[1])
        self.assertEqual(listing["stats"]["total"], 1)

        status, _ = self.post(f"/api/memory/{memory_id}/archive", {})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(self.get("/api/memory")[1])["items"][0]["status"], "archived")

        request = urllib.request.Request(self.url("/api/memory/" + memory_id), method="DELETE")
        with OPENER.open(request, timeout=10) as response:
            self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(self.get("/api/memory")[1])["stats"]["total"], 0)

    def test_rsi_status_generation_and_revert(self):
        self.post("/api/library/seed", {})
        status, status_body = self.get("/api/rsi")
        self.assertEqual(status, 200)
        initial = json.loads(status_body)
        self.assertEqual(initial["meta"]["generation"], 0)
        self.assertTrue(initial["can_run"])
        baseline = initial["current_metrics"]["composite"]

        status, result = self.post("/api/rsi/generation", {"candidates": 6})
        self.assertEqual(status, 200, result)
        self.assertIn(result["decision"], ("promoted", "rejected"))
        after = json.loads(self.get("/api/rsi")[1])
        self.assertEqual(after["meta"]["generation"], 1)
        if result["decision"] == "promoted":
            self.assertGreaterEqual(after["current_metrics"]["composite"], baseline)
            status, reverted = self.post("/api/rsi/revert", {"experiment_id": result["experiment_id"]})
            self.assertEqual(status, 200, reverted)
            self.assertEqual(json.loads(self.get("/api/rsi")[1])["meta"]["generation"], 0)


if __name__ == "__main__":
    unittest.main()

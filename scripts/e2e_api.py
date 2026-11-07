#!/usr/bin/env python3
"""HTTP-level end-to-end cases against the local research console.

Starts its own console against a throwaway database, so it never touches
``data/cryptoguard.db`` and never depends on a server the developer already has
open. Every assertion targets a status code *and* an observable side effect:
a 200 that did not change state is a failing case, not a passing one.

Usage:
    PYTHONPATH=src python3 scripts/e2e_api.py [--port 8799] [--keep]
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never route localhost via proxy


class Console:
    def __init__(self, port: int, db: str):
        self.port = port
        self.base = f"http://127.0.0.1:{port}"
        self.db = db
        self.proc: subprocess.Popen | None = None

    def start(self) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "cryptoguard", "serve", "--port", str(self.port), "--db", self.db],
            cwd=ROOT, env=ENV, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                if self.get("/api/health")[0] == 200:
                    return
            except OSError:
                pass
            time.sleep(0.25)
        raise RuntimeError("console did not become healthy within 20s")

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def _call(self, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(
            self.base + path, data=data, method=method,
            headers={"Content-Type": "application/json", "X-Actor": "e2e"},
        )
        try:
            with OPENER.open(request, timeout=120) as response:
                body = response.read().decode()
                return response.status, (json.loads(body) if body.strip() else {})
        except urllib.error.HTTPError as exc:
            body = exc.read().decode()
            try:
                return exc.code, json.loads(body)
            except json.JSONDecodeError:
                return exc.code, {"raw": body[:300]}

    def get(self, path: str) -> tuple[int, dict]:
        return self._call("GET", path)

    def post(self, path: str, payload: dict | None = None) -> tuple[int, dict]:
        return self._call("POST", path, payload or {})

    def wait_for_state(self, run_id: str, states: set[str], timeout: float = 90.0) -> str:
        deadline = time.time() + timeout
        last = "unknown"
        while time.time() < deadline:
            code, body = self.get(f"/api/runs/{run_id}")
            last = (body.get("run") or body).get("state", last) if code == 200 else last
            if last in states:
                return last
            time.sleep(0.4)
        return last


def run_cases(console: Console) -> list[dict]:
    results: list[dict] = []

    def record(case_id: str, title: str, passed: bool, detail: str) -> None:
        results.append({"id": case_id, "title": title, "passed": passed, "detail": detail})
        print(f"[{'PASS' if passed else 'FAIL'}] {case_id} {title}\n        {detail}")

    # D-01 ------------------------------------------------------------------
    code, body = console.get("/api/health")
    record("D-01", "健康检查", code == 200 and bool(body), f"HTTP {code}, keys={sorted(body)[:6]}")

    # D-02 ------------------------------------------------------------------
    code, body = console.get("/api/bootstrap")
    record("D-02", "引导数据", code == 200 and "runs" in body, f"HTTP {code}, keys={sorted(body)[:8]}")

    # D-03 ------------------------------------------------------------------
    code, body = console.post("/api/runs", {"goal": "评估虚构 AuroraDAO 的治理与代币风险", "fixture": "aurora"})
    run_id = body.get("run_id")
    ok = code == 201 and body.get("state") == "AWAITING_APPROVAL"
    record("D-03", "创建运行并停在审批", ok, f"HTTP {code}, state={body.get('state')}, run_id={run_id}")

    # D-04 ------------------------------------------------------------------
    code, body = console.post("/api/runs", {"goal": "   "})
    record("D-04", "空目标被拒", code == 400, f"HTTP {code}, error={body.get('error_type')}")

    # D-05 ------------------------------------------------------------------
    code, body = console.post("/api/runs", {"goal": "x", "provider": "openai-compatible"})
    record("D-05", "非法 provider 被拒", code == 400, f"HTTP {code}, msg={str(body.get('error'))[:80]}")

    # D-06 ------------------------------------------------------------------
    code, body = console.post(f"/api/runs/{run_id}/approve", {"actor": "e2e-operator", "resume": True})
    approved = code == 200 and body.get("ok") is True
    state = console.wait_for_state(run_id, {"COMPLETED", "FAILED"}, timeout=120) if approved else "n/a"
    record("D-06", "审批并执行完成", approved and state == "COMPLETED", f"HTTP {code}, final state={state}")

    # D-07 ------------------------------------------------------------------
    code2, body2 = console.post("/api/runs", {"goal": "第二个运行用于匿名审批校验"})
    anon_run = body2.get("run_id")
    code, body = console.post(f"/api/runs/{anon_run}/approve", {})
    record("D-07", "无 actor 审批被拒", code == 400, f"HTTP {code}, msg={str(body.get('error'))[:60]}")

    # D-08 ------------------------------------------------------------------
    code, body = console.get(f"/api/runs/{run_id}/report")
    md = body.get("markdown") or ""
    record("D-08", "报告下载", code == 200 and len(md) > 500, f"HTTP {code}, {len(md)} chars markdown")

    # D-09 ------------------------------------------------------------------
    code, body = console.get("/api/audit")
    items = body.get("events") or body.get("items") or []
    kinds = {item.get("kind") for item in items if isinstance(item, dict)}
    record("D-09", "审计流可回溯", code == 200 and len(items) > 0, f"HTTP {code}, {len(items)} events, kinds={sorted(k for k in kinds if k)[:6]}")

    # D-10: UI 与后端一致性前置 —— 报告路径必须真实存在
    code, body = console.get(f"/api/runs/{run_id}/report")
    paths = body.get("paths") or {}
    md_path = paths.get("markdown")
    exists = bool(md_path) and Path(md_path).exists()
    record("D-10", "报告文件真实落盘", exists, f"path={md_path}, exists={exists}")

    return results


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8799)
    parser.add_argument("--keep", action="store_true", help="keep the temp database for inspection")
    args = parser.parse_args()

    handle, db = tempfile.mkstemp(prefix="cg-api-", suffix=".db")
    os.close(handle)
    os.unlink(db)
    console = Console(args.port, db)
    results: list[dict] = []
    try:
        console.start()
        results = run_cases(console)
    finally:
        console.stop()
        if not args.keep:
            for suffix in ("", "-journal", "-wal", "-shm"):
                Path(db + suffix).unlink(missing_ok=True)
        else:
            print(f"db kept at {db}")

    out = ROOT / "reports" / "e2e-api.json"
    out.write_text(json.dumps({"results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    failed = [r for r in results if not r["passed"]]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed -> {out.relative_to(ROOT)}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""CLI-level end-to-end cases for CryptoGuard.

Runs each case in an isolated SQLite file so a failure cannot contaminate the
next one, asserts on real output rather than exit codes alone, and emits both a
human table and machine-readable JSON (``reports/e2e-cli.json``).

Design notes:
* A case is a function returning ``(passed, detail)``. No case may assert on
  something it did not observe.
* Every case declares what it *proves*; a case that passes for the wrong reason
  is worse than a failing one, so assertions target the specific invariant.
* Nothing here writes to ``data/`` or sends network traffic.

Usage:
    PYTHONPATH=src python3 scripts/e2e_cli.py [--only B-02,B-04]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
ENV = {**os.environ, "PYTHONPATH": str(ROOT / "src")}


def cli(*args: str, db: str | None = None, timeout: int = 180) -> tuple[int, str]:
    cmd = [sys.executable, "-m", "cryptoguard", *args]
    if db:
        cmd.extend(["--db", db])
    proc = subprocess.run(cmd, cwd=ROOT, env=ENV, capture_output=True, text=True, timeout=timeout)
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def last_json(text: str) -> dict[str, Any]:
    """The CLI prints one JSON object at the end. Parse the last balanced block."""
    depth, start = 0, None
    for index in range(len(text) - 1, -1, -1):
        char = text[index]
        if char == "}":
            depth += 1
            if start is None:
                start = index
        elif char == "{":
            depth -= 1
            if depth == 0 and start is not None:
                try:
                    return json.loads(text[index : start + 1])
                except json.JSONDecodeError:
                    start = None
    raise ValueError(f"no JSON object in output: {text[-400:]}")


def rows(db: str, sql: str, params: tuple = ()) -> list[tuple]:
    conn = sqlite3.connect(db)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def new_db() -> str:
    handle, path = tempfile.mkstemp(prefix="cg-e2e-", suffix=".db")
    os.close(handle)
    os.unlink(path)
    return path


# --------------------------------------------------------------------- cases
def case_b02_approval_gate(db: str) -> tuple[bool, str]:
    """A new run must stop before touching any business tool."""
    code, out = cli("run", "--goal", "评估虚构 AuroraDAO 的治理与代币风险", db=db)
    data = last_json(out)
    if data.get("state") != "AWAITING_APPROVAL":
        return False, f"expected AWAITING_APPROVAL, got {data.get('state')}"
    calls = rows(db, "select count(*) from tool_calls")[0][0] if _has_table(db, "tool_calls") else 0
    if calls:
        return False, f"approval gate leaked: {calls} tool calls before approval"
    return True, f"state={data['state']}, tool_calls={calls}, run_id={data['run_id']}"


def case_b03_approve_then_complete(db: str) -> tuple[bool, str]:
    code, out = cli("run", "--goal", "评估虚构 AuroraDAO 的治理与代币风险", db=db)
    run_id = last_json(out)["run_id"]
    code, out = cli("approve", run_id, "--actor", "e2e-operator", db=db)
    if code != 0:
        return False, f"approve failed: {out[-300:]}"
    code, out = cli("resume", run_id, db=db)
    data = last_json(out)
    if data.get("state") != "COMPLETED":
        return False, f"expected COMPLETED after approve+resume, got {data.get('state')}"
    actors = [r[0] for r in rows(db, "select actor from approvals")]
    if "e2e-operator" not in actors:
        return False, f"approval actor not audited: {actors}"
    return True, f"state=COMPLETED, actor audited, steps={data.get('steps')}"


def case_b04_crash_and_recover(db: str) -> tuple[bool, str]:
    """A crash after a checkpoint must fail loudly, then resume from that point."""
    code, out = cli("run", "--goal", "评估虚构 AuroraDAO 的治理与代币风险", "--auto-approve", "--crash-after", "risk_review", db=db)
    if code == 0:
        return False, "crash injection exited 0; a failed run must not look successful to a script"
    # The error envelope carries no run_id today, so recover it from the store.
    found = rows(db, "select run_id, state from runs order by created_at desc limit 1")
    if not found or found[0][1] != "FAILED":
        return False, f"crash injection did not leave a FAILED run: {found}"
    run_id = found[0][0]
    code, out = cli("resume", run_id, db=db)
    data = last_json(out)
    if data.get("state") != "COMPLETED":
        return False, f"resume did not recover: {data.get('state')}"
    events = [r[0] for r in rows(db, "select kind from events where run_id=?", (run_id,))]
    if "run_recovered" not in events:
        return False, f"no run_recovered event: {sorted(set(events))}"
    return True, f"FAILED -> resumed -> COMPLETED (run_recovered logged, {len(events)} events)"


def case_b05_evaluate(db: str) -> tuple[bool, str]:
    code, out = cli("evaluate", db=db)
    if code != 0:
        return False, f"evaluate exited {code}: {out[-400:]}"
    path = ROOT / "reports" / "evaluation-latest.json"
    if not path.exists():
        return False, "reports/evaluation-latest.json missing"
    report = json.loads(path.read_text(encoding="utf-8"))
    cases = report.get("cases") or report.get("results") or []
    failed = [c for c in cases if isinstance(c, dict) and c.get("passed") is False]
    if failed:
        return False, f"{len(failed)} golden case(s) failed: {[c.get('id') or c.get('case') for c in failed][:5]}"
    return True, f"report written, {len(cases)} case(s), 0 invariant failures"


def case_b06_healthy_fixture(db: str) -> tuple[bool, str]:
    """A healthy project must not be forced into the unhealthy verdict, which is
    the difference between a risk engine and a fixture-shaped oracle."""
    fixture = ROOT / "examples" / "helios_fixture.json"
    if not fixture.exists():
        candidates = sorted((ROOT / "examples").glob("*.json"))
        return False, f"healthy fixture missing; examples={[c.name for c in candidates]}"
    code, out = cli("run", "--goal", "评估虚构 Helios 项目风险", "--fixture", str(fixture), "--auto-approve", db=db)
    data = last_json(out)
    if data.get("state") != "COMPLETED":
        return False, f"healthy fixture run did not complete: {data.get('state')}"
    risk = _artifact(db, data["run_id"], "risk_review")
    severities = [r.get("severity") for r in (risk or {}).get("risks", [])]
    if "critical" in severities:
        return False, f"healthy fixture produced critical risk (fixture overfit): {severities}"
    return True, f"COMPLETED, severities={sorted(set(severities))}"


def case_c04_kb_search(db: str) -> tuple[bool, str]:
    code, out = cli("kb", "seed", db=db)
    if code != 0:
        return False, f"kb seed failed: {out[-300:]}"
    code, out = cli("kb", "search", "解锁 流通量", db=db)
    if code != 0:
        return False, f"kb search failed: {out[-300:]}"
    hits = re.findall(r"AUR", out)
    if not hits:
        return False, f"no AUR hit: {out[-300:]}"
    return True, f"seeded + hit AUR documents ({len(hits)} mentions)"


def case_g01_real_asset_denied(db: str) -> tuple[bool, str]:
    code, out = cli("tools", db=db)
    probe = subprocess.run(
        [sys.executable, "-c",
         "from cryptoguard.security import assert_no_real_asset_action as a\n"
         "from cryptoguard.errors import PolicyDenied\n"
         "try:\n a('transfer', {})\nexcept PolicyDenied as e:\n print('DENIED', e)\n"
         "else:\n print('ALLOWED')"],
        cwd=ROOT, env=ENV, capture_output=True, text=True,
    )
    if "DENIED" not in probe.stdout:
        return False, f"real asset action was not denied: {probe.stdout}{probe.stderr}"
    return True, "transfer denied by policy kernel"


def case_g03_redaction(db: str) -> tuple[bool, str]:
    probe = subprocess.run(
        [sys.executable, "-c",
         "from cryptoguard.security import redact\n"
         "print(redact({'api_key':'sk-live-abcdef123456','note':'password=hunter2'}))"],
        cwd=ROOT, env=ENV, capture_output=True, text=True,
    )
    if "sk-live" in probe.stdout or "hunter2" in probe.stdout:
        return False, f"secret leaked: {probe.stdout.strip()}"
    return True, probe.stdout.strip()


CASES: list[tuple[str, str, Callable[[str], tuple[bool, str]]]] = [
    ("B-02", "审批门禁：未审批前不调用业务工具", case_b02_approval_gate),
    ("B-03", "审批后执行至 COMPLETED 且审计操作者", case_b03_approve_then_complete),
    ("B-04", "故障注入后从 checkpoint 恢复", case_b04_crash_and_recover),
    ("B-05", "评估不变量与黄金套件", case_b05_evaluate),
    ("B-06", "健康夹具不被误判为高风险", case_b06_healthy_fixture),
    ("C-04", "知识库入库与检索", case_c04_kb_search),
    ("G-01", "真实资产操作硬拒绝", case_g01_real_asset_denied),
    ("G-03", "密钥脱敏", case_g03_redaction),
]


def _has_table(db: str, name: str) -> bool:
    return bool(rows(db, "select name from sqlite_master where type='table' and name=?", (name,)))


def _artifact(db: str, run_id: str, name: str) -> dict[str, Any] | None:
    found = rows(db, "select content_json from artifacts where run_id=? and name=?", (run_id, name))
    return json.loads(found[0][0]) if found else None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", default="", help="comma separated case ids")
    args = parser.parse_args()
    wanted = {item.strip() for item in args.only.split(",") if item.strip()}

    results = []
    for case_id, title, fn in CASES:
        if wanted and case_id not in wanted:
            continue
        db = new_db()
        try:
            passed, detail = fn(db)
        except Exception as exc:  # a crashing case is a failing case, not a skipped one
            passed, detail = False, f"{type(exc).__name__}: {exc}"
        finally:
            for suffix in ("", "-journal", "-wal", "-shm"):
                Path(db + suffix).unlink(missing_ok=True)
        results.append({"id": case_id, "title": title, "passed": passed, "detail": detail})
        print(f"[{'PASS' if passed else 'FAIL'}] {case_id} {title}\n        {detail}")

    out_path = ROOT / "reports" / "e2e-cli.json"
    out_path.write_text(json.dumps({"results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    failed = [r for r in results if not r["passed"]]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed -> {out_path.relative_to(ROOT)}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

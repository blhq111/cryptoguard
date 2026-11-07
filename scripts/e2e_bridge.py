#!/usr/bin/env python3
"""Bridge-provider cases: replay determinism, degradation, and replay-miss honesty.

These run without a model, so they belong in CI. The live bridge session (operator
answering each request) is *not* automated here: it needs a human or an agent in
the loop, and pretending otherwise would be the fake-green this suite exists to
prevent. F-01 (live) is recorded in the test report with its transcript fixture.

Usage:
    PYTHONPATH=src python3 scripts/e2e_bridge.py
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TRANSCRIPT = ROOT / "examples" / "bridge_transcript.json"
GOAL = "评估虚构 AuroraDAO 的治理、代币经济学与合约权限风险"
PROVENANCE = {"provider", "model"}


def run(db: str, env_extra: dict[str, str], timeout: str = "120") -> tuple[int, dict]:
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), **env_extra}
    proc = subprocess.run(
        [sys.executable, "-m", "cryptoguard", "run", "--db", db,
         "--model-provider", "bridge", "--model", "workbuddy", "--goal", GOAL,
         "--auto-approve", "--timeout-seconds", timeout, "--max-model-calls", "12"],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=300,
    )
    text = (proc.stdout or "") + (proc.stderr or "")
    start = text.find("{")
    try:
        return proc.returncode, json.loads(text[start:])
    except (ValueError, json.JSONDecodeError):
        return proc.returncode, {"raw": text[-400:]}


def artifacts(db: str, run_id: str) -> dict:
    conn = sqlite3.connect(db)
    try:
        return {name: json.loads(content) for name, content in
                conn.execute("select name, content_json from artifacts where run_id=?", (run_id,))}
    finally:
        conn.close()


def events(db: str, run_id: str) -> list[str]:
    conn = sqlite3.connect(db)
    try:
        return [k for (k,) in conn.execute("select kind from events where run_id=?", (run_id,))]
    finally:
        conn.close()


def strip_provenance(art: dict, run_id: str) -> dict:
    """A replay must reproduce substance, not run identity.

    Two runs legitimately differ in ``run_id``, the report path that embeds it,
    and the hash of that report. Excluding those is not laxity: the point of the
    case is that the *analysis* is identical, and an assertion that also demands
    identical identifiers would only ever pass for a single run.
    """
    def scrub(value):
        if isinstance(value, dict):
            return {k: scrub(v) for k, v in value.items() if k not in PROVENANCE}
        if isinstance(value, list):
            return [scrub(v) for v in value]
        if isinstance(value, str):
            return value.replace(run_id, "<run>")
        return value

    return {name: scrub(payload) for name, payload in art.items() if name != "final_report"}


def main() -> int:
    results = []

    def record(case_id: str, title: str, passed: bool, detail: str) -> None:
        results.append({"id": case_id, "title": title, "passed": passed, "detail": detail})
        print(f"[{'PASS' if passed else 'FAIL'}] {case_id} {title}\n        {detail}")

    if not TRANSCRIPT.exists():
        print(f"fixture missing: {TRANSCRIPT}; run the live session and freeze it first")
        return 1

    # F-02 replay determinism -------------------------------------------------
    tmpdir = Path(tempfile.mkdtemp(prefix="cg-bridge-"))
    try:
        db_a, db_b = str(tmpdir / "a.db"), str(tmpdir / "b.db")
        env = {"CRYPTOGUARD_BRIDGE_REPLAY": str(TRANSCRIPT)}
        code_a, out_a = run(db_a, env)
        code_b, out_b = run(db_b, env)
        if code_a != 0 or code_b != 0:
            record("F-02", "回放确定性", False, f"exit codes {code_a}/{code_b}: {str(out_a)[:200]}")
        else:
            art_a = strip_provenance(artifacts(db_a, out_a["run_id"]), out_a["run_id"])
            art_b = strip_provenance(artifacts(db_b, out_b["run_id"]), out_b["run_id"])
            same = json.dumps(art_a, sort_keys=True, ensure_ascii=False) == json.dumps(art_b, sort_keys=True, ensure_ascii=False)
            claims = len(art_a.get("due_diligence", {}).get("claims", []))
            record("F-02", "回放确定性", same,
                   f"两次回放产物一致={same}, claims={claims}, model_calls={out_a.get('model_calls')}")

        # F-05 content quality, not just structure ----------------------------
        # A run can be "COMPLETED" while the model contributed nothing usable.
        # These assertions look at what the model actually produced.
        art_q = artifacts(db_a, out_a.get("run_id", ""))
        dd = art_q.get("due_diligence", {})
        rr = art_q.get("risk_review", {})
        rt = art_q.get("red_team", {})
        ev = art_q.get("evaluation", {})
        model_claims = [c for c in dd.get("claims", []) if str(c.get("claim_id", "")).startswith("C-M-")]
        kinds = {c.get("kind") for c in model_claims}
        evidence_ids = {item["evidence_id"] for item in art_q.get("market_data", {}).get("evidence", [])}
        risks_cited = all(
            set(r.get("evidence_ids", [])) <= evidence_ids
            for r in rr.get("risks", []) if r.get("origin") == "model"
        )
        problems = []
        if len(model_claims) < 3:
            problems.append(f"模型主张仅 {len(model_claims)} 条")
        if len(kinds) < 2:
            problems.append(f"主张类型单一：{sorted(kinds)}")
        if not risks_cited:
            problems.append("模型风险项存在无效引用")
        if not rt.get("counterarguments"):
            problems.append("红队没有反面论据")
        citation_validity = (ev.get("metrics") or {}).get("citation_validity")
        if citation_validity is not None and citation_validity < 1.0:
            problems.append(f"引用有效率 {citation_validity} < 1.0")
        record("F-05", "模型产出内容质量", not problems,
               f"模型主张 {len(model_claims)} 条 / 类型 {sorted(kinds)} / 引用有效率 {citation_validity}"
               + (f" / 问题：{problems}" if problems else ""))

        # F-03 replay miss must degrade, never invent -------------------------
        empty = tmpdir / "empty"
        empty.mkdir()
        bad = tmpdir / "partial.json"
        bad.write_text(json.dumps({"model": "x", "exchanges": []}), encoding="utf-8")
        db_c = str(tmpdir / "c.db")
        code_c, out_c = run(db_c, {"CRYPTOGUARD_BRIDGE_REPLAY": str(bad)}, timeout="120")
        ok_state = out_c.get("state") == "COMPLETED"
        art_c = artifacts(db_c, out_c.get("run_id", "")) if out_c.get("run_id") else {}
        degraded = bool(art_c.get("due_diligence", {}).get("degraded"))
        model_claims = [c for c in art_c.get("due_diligence", {}).get("claims", []) if c.get("claim_id", "").startswith("C-M-")]
        record("F-03", "回放未命中时显式降级", ok_state and degraded and not model_claims,
               f"state={out_c.get('state')}, degraded={degraded}, 模型主张={len(model_claims)}（应为 0）")

        # F-04 timeout degradation must also be auditable ----------------------
        db_d = str(tmpdir / "d.db")
        code_d, out_d = run(db_d, {"CRYPTOGUARD_BRIDGE_DIR": str(empty), "CRYPTOGUARD_BRIDGE_TIMEOUT": "1"}, timeout="180")
        art_d = artifacts(db_d, out_d.get("run_id", "")) if out_d.get("run_id") else {}
        ev = events(db_d, out_d.get("run_id", "")) if out_d.get("run_id") else []
        degraded_d = bool(art_d.get("risk_review", {}).get("degraded"))
        audited = ev.count("model_degraded")
        record("F-04", "桥超时降级且写入审计事件", degraded_d and audited > 0,
               f"state={out_d.get('state')}, degraded={degraded_d}, model_degraded 事件={audited}（应 >0）")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    out_path = ROOT / "reports" / "e2e-bridge.json"
    out_path.write_text(json.dumps({"results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    failed = [r for r in results if not r["passed"]]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed -> {out_path.relative_to(ROOT)}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

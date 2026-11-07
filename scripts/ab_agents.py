#!/usr/bin/env python3
"""I1-5: a reproducible, falsifiable comparison of agent configurations.

The architecture question is not "do we have many roles?" but "does the extra
machinery buy anything measurable?". This script runs three arms on the *same*
fixture and goal and emits a four-way table (quality / tool calls / latency /
cost):

    single        collect + evaluation + reporting, deterministic tools
    multi_fixed   full seven-stage workflow, deterministic tool sequence
    multi_loop    full seven-stage workflow, bounded model tool selection

HONESTY CONTRACT — read before quoting the result:

* With the deterministic MockModel, "quality" here is **structural coverage**
  (evidence, typed claims, risks, resolvable citations, invariant checks), not
  factual correctness or usefulness of the answer. Mock output cannot measure
  model quality by construction.
* A narrow plan legitimately passes fewer checks because it promises fewer
  artifacts; those are recorded as ``not_applicable`` and never counted as
  passed. Comparing raw pass counts between arms would be misleading.
* The comparison therefore reports a **negative result** when there is no gain,
  and states what would be required (a real model + a gold answer set) to turn
  "multi-agent is better" into an evidence-backed claim.

    PYTHONPATH=src python3 scripts/ab_agents.py
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from cryptoguard.model import MockModel  # noqa: E402
from cryptoguard.models import RunConfig  # noqa: E402
from cryptoguard.orchestrator import Orchestrator  # noqa: E402
from cryptoguard.storage import Repository  # noqa: E402

AURORA = str(ROOT / "examples" / "aurora_fixture.json")
GOAL = "评估虚构 AuroraDAO 的治理、代币经济学与合约权限风险"

ARMS = (
    ("single", {"plan_steps": ("collect", "evaluation", "reporting"), "agent_loop": False}),
    ("multi_fixed", {"plan_steps": (), "agent_loop": False}),
    ("multi_loop", {"plan_steps": (), "agent_loop": True}),
)


def run_arm(name: str, overrides: dict, tmp: Path) -> dict:
    db_path = str(tmp / f"{name}.db")
    report_dir = str(tmp / f"{name}-reports")
    Path(report_dir).mkdir(parents=True, exist_ok=True)
    repo = Repository(db_path)
    try:
        config = RunConfig(
            goal=GOAL,
            fixture_path=AURORA,
            report_dir=report_dir,
            auto_approve=True,
            **overrides,
        )
        orchestrator = Orchestrator(repo, model=MockModel())
        started = time.perf_counter()
        run_id = orchestrator.create(config)
        result = orchestrator.resume(run_id)
        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)

        artifacts = repo.artifacts(run_id)
        evaluation = artifacts.get("evaluation") or {}
        checks = evaluation.get("checks") or {}
        applicable = {key: value for key, value in checks.items() if isinstance(value, bool)}
        metrics = evaluation.get("metrics") or {}
        tool_selection = (artifacts.get("market_data") or {}).get("tool_selection") or {}
        tool_calls = repo.tool_calls_detailed(run_id)
        degraded = any(
            bool((artifacts.get(key) or {}).get("degraded"))
            for key in ("due_diligence", "risk_review", "strategy", "red_team")
        )

        return {
            "arm": name,
            "run_id": run_id,
            "state": result["state"],
            "plan_source": (artifacts.get("plan") or {}).get("plan_meta", {}).get("source"),
            "stages": (artifacts.get("plan") or {}).get("steps", []),
            "quality": {
                "evidence_count": len((artifacts.get("market_data") or {}).get("evidence", [])),
                "claims_count": len((artifacts.get("due_diligence") or {}).get("claims", [])),
                "risks_count": len((artifacts.get("risk_review") or {}).get("risks", [])),
                "citation_validity": metrics.get("citation_validity"),
                "invariants_passed": sum(1 for value in applicable.values() if value),
                "invariants_applicable": len(applicable),
                "not_applicable": len(evaluation.get("not_applicable") or []),
                "evaluation_passed": evaluation.get("passed"),
                "decision": ((artifacts.get("strategy") or {}).get("paper_decision") or {}).get("status"),
            },
            "cost": {
                "tool_calls": len(tool_calls),
                "collection_tool_calls": sum(
                    1 for call in tool_calls
                    if call["tool_name"] in {"market_data", "onchain_data", "project_facts",
                                            "tokenomics", "risk_events", "knowledge_search"}
                ),
                "model_calls": result.get("model_calls", 0),
                "cost_cny": round(result.get("cost_cny", 0.0), 6),
                "prompt_tokens": result.get("prompt_tokens", 0),
                "completion_tokens": result.get("completion_tokens", 0),
                "duration_ms": elapsed_ms,
            },
            "loop": {
                "enabled": bool(tool_selection),
                "tool_order": tool_selection.get("tool_order", []),
                "fallback": tool_selection.get("completed_by_fallback", []),
                "degraded": tool_selection.get("degraded", False),
            },
            "any_model_degradation": degraded,
        }
    finally:
        repo.close()


def compare(arms: dict[str, dict]) -> dict:
    fixed, loop, single = arms["multi_fixed"], arms["multi_loop"], arms["single"]
    q_fixed, q_loop = fixed["quality"], loop["quality"]
    structural_keys = ("evidence_count", "claims_count", "risks_count", "citation_validity",
                       "invariants_passed", "invariants_applicable")
    quality_identical = all(q_fixed[key] == q_loop[key] for key in structural_keys)
    extra_model_calls = loop["cost"]["model_calls"] - fixed["cost"]["model_calls"]
    extra_ms = round(loop["cost"]["duration_ms"] - fixed["cost"]["duration_ms"], 2)
    extra_cost = round(loop["cost"]["cost_cny"] - fixed["cost"]["cost_cny"], 6)

    findings = []
    if quality_identical and extra_model_calls > 0:
        findings.append(
            "负结果：在确定性 Mock 下，工具选择循环未带来任何可测的结构性质量增益，"
            f"但多消耗 {extra_model_calls} 次模型调用、{extra_cost} CNY 与 {extra_ms} ms。"
            "这证明的是「开销」,不是「无用」——真实模型下需金标准答案集才能判定质量。"
        )
    elif quality_identical:
        findings.append("工具选择循环在 Mock 下与固定序列的结构性质量相同，且无可测额外开销。")
    else:
        findings.append("两臂出现结构性质量差异，需逐项核查是否为产物契约不一致所致，不得直接归因为智能程度。")

    findings.append(
        f"single 臂缺少独立风险审查与策略阶段（not_applicable={single['quality']['not_applicable']}），"
        "其不变量通过数不可与完整臂直接比较；窄计划「通过」只意味着它承诺的检查通过了。"
    )
    findings.append(
        "本实验不能回答「多 Agent 是否优于单 Agent」：Mock 不产出真实判断，"
        "且三臂都复用同一套确定性规则底线。需要真实模型 + 金标准答案集 + 盲评才能给出结论。"
    )
    return {
        "comparison": "multi_loop vs multi_fixed",
        "quality_identical_under_mock": quality_identical,
        "delta": {
            "model_calls": extra_model_calls,
            "cost_cny": extra_cost,
            "duration_ms": extra_ms,
            "tool_calls": loop["cost"]["tool_calls"] - fixed["cost"]["tool_calls"],
        },
        "findings": findings,
        "verdict": "NO_MEASURABLE_QUALITY_GAIN_UNDER_MOCK" if quality_identical else "QUALITY_DIFFERENCE_NEEDS_INVESTIGATION",
        "limitations": [
            "MockModel is deterministic and cannot measure answer factuality or usefulness.",
            "Structural coverage (evidence/claims/risks/citations) is a proxy, not research quality.",
            "The rule-based floor is identical in every arm, so model contributions are bounded.",
            "A narrow plan passes fewer checks by design; those are not_applicable, not failures.",
            "One run per arm, one fixture: no variance estimate, no statistical significance.",
        ],
    }


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="cryptoguard-ab-") as tmp:
        arms = {name: run_arm(name, overrides, Path(tmp)) for name, overrides in ARMS}
    summary = compare(arms)

    print("=" * 96)
    print("I1-5 多 Agent / 工具选择对照实验（确定性 Mock，同一夹具与目标）")
    print("=" * 96)
    header = f"{'arm':<13}{'state':<12}{'evidence':>9}{'claims':>8}{'risks':>7}{'inv':>9}{'n/a':>6}{'tools':>7}{'model':>7}{'cost¥':>9}{'ms':>9}"
    print(header)
    print("-" * 96)
    for name, _ in ARMS:
        arm = arms[name]
        q, c = arm["quality"], arm["cost"]
        print(f"{name:<13}{arm['state']:<12}{q['evidence_count']:>9}{q['claims_count']:>8}"
              f"{q['risks_count']:>7}{q['invariants_passed']:>4}/{q['invariants_applicable']:<4}"
              f"{q['not_applicable']:>6}{c['tool_calls']:>7}{c['model_calls']:>7}"
              f"{c['cost_cny']:>9.4f}{c['duration_ms']:>9.1f}")
    print("-" * 96)
    print(f"multi_loop 工具顺序：{' -> '.join(arms['multi_loop']['loop']['tool_order']) or 'n/a'}")
    print(f"确定性补齐：{arms['multi_loop']['loop']['fallback'] or '无'}")
    print()
    print("结论：")
    for line in summary["findings"]:
        print(f"  · {line}")
    print(f"  · verdict = {summary['verdict']}")

    out = ROOT / "reports" / "ab-agents.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"arms": arms, "summary": summary, "fixture": AURORA, "goal": GOAL},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已写入 {out.relative_to(ROOT)}")
    return 0 if all(arm["state"] == "COMPLETED" for arm in arms.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())

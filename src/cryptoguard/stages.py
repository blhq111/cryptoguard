"""Declarative stage table: the plan decides what runs, and the gate checks it.

Before this module the workflow order was a hardcoded ``if/elif`` chain in
``orchestrator.resume``. The model was asked to produce ``plan["steps"]``, the
plan was stored, shown in the report and **approved by a human**, and then never
read again. Two consequences, both worse than wasted tokens:

* The approved document and the executed process were different things. A human
  approving "collect → risk review → report" got the full seven-stage pipeline.
  An approval gate that approves a document nobody executes manufactures false
  assurance.
* Every goal paid for every stage, so a narrow question ("is the unlock
  schedule a risk?") still ran due diligence, strategy and a backtest.

The fix is not "let the model choose freely". It is: **the plan is validated as
a declarative program, then executed as written**. Stage names map to states,
dependencies must close, mandatory stages cannot be dropped, and the evaluation
gate checks exactly the artifacts the plan promised — no more (which would fail
a legitimate narrow plan) and no less (which would let a plan skip the checks
that keep it honest).
"""

from __future__ import annotations

from dataclasses import dataclass

from .errors import ValidationError
from .models import RunState


@dataclass(frozen=True)
class StageSpec:
    name: str
    state: RunState
    produces: tuple[str, ...]
    requires: tuple[str, ...]
    # Operator-facing one-liner, used in error messages and the report.
    purpose: str


STAGE_TABLE: dict[str, StageSpec] = {
    "collect": StageSpec(
        "collect", RunState.COLLECTING, ("market_data",), (),
        "采集行情、链上、项目事实、代币经济学与风险事件",
    ),
    "due_diligence": StageSpec(
        "due_diligence", RunState.DUE_DILIGENCE, ("due_diligence",), ("collect",),
        "产出带证据引用的项目尽调主张",
    ),
    "risk_review": StageSpec(
        "risk_review", RunState.RISK_REVIEW, ("risk_review",), ("collect",),
        "规则底线 + 模型增量的独立风险审查",
    ),
    "strategy": StageSpec(
        "strategy", RunState.STRATEGY, ("strategy",), ("risk_review",),
        "可证伪假设、情景与纸面决策",
    ),
    "red_team": StageSpec(
        "red_team", RunState.RED_TEAM, ("red_team",), ("due_diligence", "strategy"),
        "独立红队：引用校验、未来函数检查与反面论据",
    ),
    # ``evaluation`` deliberately does not require every analysis stage: it gates
    # what the plan promised. A risk-only memo is a legitimate plan.
    "evaluation": StageSpec(
        "evaluation", RunState.EVALUATION, ("evaluation",), ("collect",),
        "按计划声明的不变量验收",
    ),
    "reporting": StageSpec(
        "reporting", RunState.REPORTING, ("final_report",), ("evaluation",),
        "渲染并原子写入最终报告",
    ),
}

CANONICAL_ORDER: tuple[str, ...] = tuple(STAGE_TABLE)
DEFAULT_PLAN: tuple[str, ...] = CANONICAL_ORDER

# Stages whose absence would let a run "complete" without any acceptance check
# or deliverable. These are not preferences; they are the floor.
MANDATORY: tuple[str, ...] = ("collect", "evaluation", "reporting")


def normalise(steps: list[str] | tuple[str, ...] | None) -> list[str]:
    """Canonical order, duplicates collapsed. Unknown names raise."""
    if not steps:
        return list(DEFAULT_PLAN)
    unknown = [step for step in steps if step not in STAGE_TABLE]
    if unknown:
        raise ValidationError(
            f"计划包含未知阶段 {unknown}；可用阶段为 {list(CANONICAL_ORDER)}"
        )
    wanted = set(steps)
    return [stage for stage in CANONICAL_ORDER if stage in wanted]


def validate(steps: list[str] | tuple[str, ...] | None) -> tuple[list[str], list[str]]:
    """Return ``(normalised_plan, problems)``. **Never raises.**

    Problems are collected rather than thrown one at a time: a planner that got
    two things wrong should see both, not fix one and rediscover the other. The
    raising variant (``normalise``) is for trusted internal callers such as
    loading a plan that was already validated at approval time.
    """
    if not steps:
        return list(DEFAULT_PLAN), []
    unknown = [step for step in steps if step not in STAGE_TABLE]
    problems: list[str] = []
    if unknown:
        problems.append(f"计划包含未知阶段 {unknown}；可用阶段为 {list(CANONICAL_ORDER)}")
    known = {step for step in steps if step in STAGE_TABLE}
    plan = [stage for stage in CANONICAL_ORDER if stage in known]
    for stage in plan:
        missing = [dep for dep in STAGE_TABLE[stage].requires if dep not in plan]
        if missing:
            problems.append(f"阶段 {stage} 依赖 {missing}，但计划中没有")
    absent = [stage for stage in MANDATORY if stage not in plan]
    if absent:
        problems.append(f"缺少强制阶段 {absent}；{MANDATORY} 不可省略")
    return plan, problems


def planned_states(plan: list[str]) -> list[RunState]:
    return [STAGE_TABLE[stage].state for stage in plan]


def produced_artifacts(plan: list[str]) -> tuple[str, ...]:
    names: list[str] = []
    for stage in plan:
        for artifact in STAGE_TABLE[stage].produces:
            if artifact not in names:
                names.append(artifact)
    return tuple(names)


# ``evaluation`` produces the verdict and ``reporting`` produces the deliverable.
# Neither is an *input* to the gate, so requiring them would make the gate depend
# on its own output. They are checked after completion by ``evaluate_delivery``.
GATE_OWN_ARTIFACTS: frozenset[str] = frozenset({"evaluation", "final_report"})


def gated_artifacts(plan: list[str]) -> tuple[str, ...]:
    """Artifacts the in-workflow gate treats as required inputs."""
    return tuple(name for name in produced_artifacts(plan) if name not in GATE_OWN_ARTIFACTS)


def state_to_stage(state: RunState) -> str | None:
    for name, spec in STAGE_TABLE.items():
        if spec.state is state:
            return name
    return None


def crash_label(state: RunState) -> str:
    """The ``--crash-after`` label for a stage state, matching the CLI choices."""
    name = state_to_stage(state)
    return "collection" if name == "collect" else (name or "")

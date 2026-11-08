from __future__ import annotations

import json
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .agents import DataAgent, DueDiligenceAgent, RedTeamAgent, RiskSecurityAgent, StrategyAgent
from .errors import BudgetExceeded, InvalidTransition, ValidationError
from .evaluation import evaluate_workflow
from .context import estimate_tokens
from .model import ModelProvider, ModelReply, actual_cost, model_from_env, worst_case_cost_cny
from .models import Budget, RunConfig, RunState, STAGE_ORDER
from .reporting import render_report, write_reports
from .security import contains_injection
from .stages import DEFAULT_PLAN, crash_label, normalise, planned_states, state_to_stage, validate
from .storage import Repository
from .tools import ToolGateway, build_tools, fixture_symbol, live_search_available

ROOT = Path(__file__).resolve().parents[2]
EVAL_CASES = ROOT / "examples" / "eval_cases.json"

TERMINAL_STATES = {RunState.COMPLETED, RunState.CANCELLED, RunState.FAILED}
_ORDER = list(STAGE_ORDER)


def can_transition(current: RunState, target: RunState) -> bool:
    """Forward-only movement through the stage order, plus failure exits.

    Skips are allowed on purpose: the approved plan decides which stages run, so
    ``COLLECTING -> RISK_REVIEW`` is legal when due diligence was never planned.
    Moving backwards is never legal, because that would re-run a stage whose
    artifacts later stages already consumed.
    """
    if current in TERMINAL_STATES:
        return False
    if target in (RunState.FAILED, RunState.CANCELLED):
        return True
    if current not in _ORDER or target not in _ORDER:
        return False
    return _ORDER.index(target) > _ORDER.index(current)


class InjectedStageCrash(RuntimeError):
    def __init__(self, label: str, recovery_state: RunState):
        super().__init__(f"Injected crash after checkpoint: {label}")
        self.recovery_state = recovery_state


def load_expectation(case_id: str) -> dict[str, Any] | None:
    """Scenario expectations live in data, not in code. An empty id means "no
    declared outcome", which is the normal case for ad-hoc research."""
    if not case_id:
        return None
    if not EVAL_CASES.exists():
        return None
    for case in json.loads(EVAL_CASES.read_text(encoding="utf-8")):
        if case.get("id") == case_id:
            return case
    raise ValidationError(f"Unknown evaluation case: {case_id}")


class Orchestrator:
    def __init__(self, repository: Repository, model: ModelProvider | None = None):
        self.repo = repository
        self.model = model
        self.started_at = 0.0
        self.timeout_seconds = 120

    def _gateway(self, config: RunConfig) -> ToolGateway:
        gateway = ToolGateway(self.repo, config.budget.max_tool_calls, config.fail_tool_once)
        # Paid DeepSeek search needs a key; the public structured adapters do
        # not. Both are gated by the same explicit --enable-live-data switch,
        # so a run can use real market/chain/news data with zero credentials.
        # Replay must be fully offline: even a configured DeepSeek key must not
        # trigger a paid search call while replaying a recorded transcript.
        live = bool(config.enable_live_data and config.live_mode == "live" and live_search_available())
        sources = tuple(config.live_sources) if config.enable_live_data else ()
        mode = config.live_mode if sources else "live"
        for tool in build_tools(config.fixture_path, live_search=live, live_sources=sources, live_mode=mode):
            gateway.register(tool)
        return gateway

    def create(self, config: RunConfig) -> str:
        if not config.goal.strip():
            raise ValidationError("Research goal cannot be empty")
        run_id = "run_" + uuid.uuid4().hex[:12]
        model = self.model or model_from_env(config.model_provider, config.model_name)
        self.model = model
        self.timeout_seconds = config.budget.timeout_seconds
        self.repo.create_run(run_id, config.goal, asdict(config), run_id)
        gateway = self._gateway(config)
        try:
            self._check_model_budget(
                run_id, model,
                json.dumps({"goal": config.goal, "tools": gateway.manifest()}, ensure_ascii=False),
            )
            if config.plan_steps:
                # An operator-declared plan outranks the planner. It skips the
                # planning call entirely (a narrow question should not pay for a
                # full planning round), but is still validated by the same table
                # for dependencies, mandatory stages and unknown names.
                steps, problems = validate(list(config.plan_steps))
                if problems:
                    raise ValidationError(f"Invalid operator plan: {problems}")
                plan_meta = {"source": "operator_declared", "problems": [], "degraded": False}
                planned = {"objective": config.goal, "plan_source": "operator_declared"}
            else:
                planned, reply = self._plan(run_id, config, model, gateway)
                self.repo.record_model(run_id, run_id, "orchestrator", reply.provider, actual_cost(reply, model), reply.prompt_tokens, reply.completion_tokens, reply.model, reply.degraded, reply.latency_ms, cached_tokens=reply.cached_tokens)
                steps, plan_meta = self._resolve_plan_steps(run_id, planned, config, model)
            symbol = config.symbol or fixture_symbol(config.fixture_path)
            self.repo.save_context(run_id, RunState.CREATED, {"symbol": symbol}, increment_step=False)
            plan = {
                **planned,
                "steps": steps,
                "plan_meta": plan_meta,
                "symbol": symbol,
                "security_policy": {
                    "real_trading": False,
                    "untrusted_inputs": True,
                    "injection_in_user_goal_detected": contains_injection(config.goal),
                },
                "sources": {
                    "model_provider": getattr(model, "name", "unknown"),
                    "model": getattr(model, "model_name", ""),
                    "live_search": bool(config.enable_live_data and live_search_available()),
                    "live_sources": list(config.live_sources) if config.enable_live_data else [],
                    "live_mode": config.live_mode if config.enable_live_data else "off",
                    "tool_selection": "bounded_loop" if config.agent_loop else "fixed_sequence",
                },
            }
            self.repo.save_artifact(run_id, "plan", plan, run_id)
            self.repo.event(run_id, run_id, "plan_validated", "orchestrator", {"steps": steps, **plan_meta})
            self._transition(run_id, RunState.CREATED, RunState.PLANNED, {"plan": "created", "steps": steps})
            self._transition(run_id, RunState.PLANNED, RunState.AWAITING_APPROVAL, {"approval": "research_plan", "steps": steps})
        except Exception as exc:
            self.repo.set_error(run_id, RunState.FAILED, str(exc))
            self.repo.event(run_id, run_id, "run_failed", "orchestrator", {"state": RunState.CREATED, "error": str(exc)})
            raise
        if config.auto_approve:
            self.approve(run_id, actor="explicit_cli_auto_approve")
        return run_id

    def _plan(self, run_id: str, config: RunConfig, model: ModelProvider, gateway: ToolGateway) -> tuple[dict[str, Any], Any]:
        """Planning must survive a model outage.

        Budget violations still fail closed (that is a policy decision), but a
        provider error degrades to a deterministic plan that is explicitly marked
        as degraded, so the research can continue on rule-based conclusions.
        """
        try:
            reply = model.complete_json("orchestrator", "Plan a bounded research workflow", {"goal": config.goal, "tools": gateway.manifest()})
            return dict(reply.data or {}), reply
        except BudgetExceeded:
            raise
        except Exception as exc:
            self.repo.event(run_id, run_id, "model_degraded", "orchestrator", {"error_type": type(exc).__name__, "error": str(exc)[:400]})
            fallback = {
                "objective": config.goal,
                # Must be a real stage name. The previous fallback said "report",
                # which no stage table ever contained — harmless only because the
                # steps were never read.
                "steps": list(DEFAULT_PLAN),
                "plan_source": "fallback",
                "requires_human_approval": True,
                "degraded": True,
                "degrade_reason": str(exc)[:300],
            }
            return fallback, ModelReply(data=fallback, provider=getattr(model, "name", "unknown"), model=getattr(model, "model_name", ""), degraded=True, note=str(exc)[:300])

    def _resolve_plan_steps(
        self, run_id: str, planned: dict[str, Any], config: RunConfig, model: ModelProvider
    ) -> tuple[list[str], dict[str, Any]]:
        """Turn the model's proposed steps into an executable, validated plan.

        Three outcomes, all recorded: the plan is valid; one repair attempt fixes
        it; or it is replaced by the default plan and explicitly labelled. Silent
        substitution is what made the old approval gate meaningless, so the
        fallback carries a reason into the artifact and the event stream.
        """
        if planned.get("plan_source") == "fallback":
            return list(DEFAULT_PLAN), {"source": "fallback", "problems": [], "degraded": True}

        raw = planned.get("steps")
        if not raw:
            return list(DEFAULT_PLAN), {"source": "default_no_steps", "problems": [], "degraded": False}

        steps, problems = validate(raw)
        if not problems:
            return steps, {"source": "model", "problems": [], "degraded": False}

        # One repair attempt, with the exact validation errors. A planner that is
        # told "red_team needs strategy" can usually fix itself; one that is left
        # guessing will produce the same mistake in a different order.
        try:
            self._check_model_budget(run_id, model)
            reply = model.complete_json(
                "orchestrator",
                "上一个研究计划未通过校验。请只修正 steps 字段并重新输出完整计划 JSON。",
                {
                    "goal": config.goal,
                    "previous_steps": raw,
                    "problems": problems,
                    "available_stages": list(DEFAULT_PLAN),
                },
            )
            self.repo.record_model(
                run_id, run_id, "orchestrator", reply.provider, actual_cost(reply, model),
                reply.prompt_tokens, reply.completion_tokens, reply.model, reply.degraded, reply.latency_ms,
                cached_tokens=reply.cached_tokens,
            )
            repaired, remaining = validate(dict(reply.data or {}).get("steps"))
            if not remaining:
                return repaired, {"source": "model_repaired", "problems": problems, "degraded": False}
            problems = remaining
        except BudgetExceeded:
            raise
        except Exception as exc:  # noqa: BLE001 - repair is best-effort
            self.repo.event(run_id, run_id, "model_degraded", "orchestrator",
                            {"error_type": type(exc).__name__, "error": str(exc)[:400], "during": "plan_repair"})

        return list(DEFAULT_PLAN), {"source": "default_after_invalid_plan", "problems": problems, "degraded": True}

    def approve(self, run_id: str, actor: str = "human_cli", reason: str = "已批准研究计划；未授权任何真实资产操作") -> None:
        run = self.repo.get_run(run_id)
        if run["state"] != RunState.AWAITING_APPROVAL.value:
            raise InvalidTransition(f"Cannot approve run in {run['state']}")
        if not actor:
            raise ValidationError("Approval actor is required")
        self.repo.approval(run_id, "research_plan", "approved", actor, reason)
        self.repo.event(run_id, run_id, "approval", actor, {"kind": "research_plan", "approved": True})
        self._transition(run_id, RunState.AWAITING_APPROVAL, RunState.COLLECTING, {"actor": actor})

    def cancel(self, run_id: str, actor: str = "human_cli") -> None:
        run = self.repo.get_run(run_id)
        state = RunState(run["state"])
        if not can_transition(state, RunState.CANCELLED):
            raise InvalidTransition(f"Cannot cancel terminal run in {state}")
        self.repo.approval(run_id, "cancellation", "approved", actor)
        self._transition(run_id, state, RunState.CANCELLED, {"actor": actor})

    def resume(self, run_id: str, expectation: dict[str, Any] | None = None) -> dict[str, Any]:
        run = self.repo.get_run(run_id)
        config = self._config(run["config"])
        model = self.model or model_from_env(config.model_provider, config.model_name)
        self.model = model
        gateway = self._gateway(config)
        agents = {
            "data": DataAgent(gateway, model, self.repo, config),
            "dd": DueDiligenceAgent(gateway, model, self.repo, config),
            "risk": RiskSecurityAgent(gateway, model, self.repo, config),
            "strategy": StrategyAgent(gateway, model, self.repo, config),
            "red": RedTeamAgent(gateway, model, self.repo, config),
        }
        state = RunState(run["state"])
        context = run["context"]
        symbol = context.get("symbol") or config.symbol or fixture_symbol(config.fixture_path)
        if state == RunState.FAILED:
            state = RunState(context.get("checkpoint_state", RunState.COLLECTING.value))
            self.repo.save_context(run_id, state, context, increment_step=False)
            self.repo.event(run_id, run_id, "run_recovered", "orchestrator", {"from": "FAILED", "to": state})
        self.started_at = time.monotonic()
        self.timeout_seconds = config.budget.timeout_seconds
        plan = self._load_plan_steps(run_id)
        sequence = planned_states(plan)
        executed: list[str] = list(context.get("executed_stages") or [])
        while state not in {RunState.COMPLETED, RunState.CANCELLED, RunState.AWAITING_APPROVAL}:
            current = self.repo.get_run(run_id)
            try:
                if time.monotonic() - self.started_at > self.timeout_seconds:
                    raise BudgetExceeded("Wall-clock timeout exceeded（超过墙钟预算）")
                if current["steps"] >= config.budget.max_steps:
                    raise BudgetExceeded("Maximum workflow steps exceeded（超过最大步数）")
                next_state = self._next_state(state, sequence)
                label = crash_label(state) or str(state)
                stage_name = state_to_stage(state) or str(state)
                if stage_name not in executed:
                    executed.append(stage_name)
                context["executed_stages"] = executed

                if state == RunState.COLLECTING:
                    context["symbol"] = symbol
                    data = (
                        agents["data"].run_with_loop(run_id, symbol, config.goal)
                        if config.agent_loop
                        else agents["data"].run(run_id, symbol, config.goal)
                    )
                    self.repo.save_artifact(run_id, "market_data", data, run_id)
                    self.repo.save_artifact(run_id, "onchain_data", data["onchain_data"], run_id)
                    self.repo.save_artifact(run_id, "project_facts", data["project_facts"], run_id)
                    self.repo.save_artifact(run_id, "tokenomics", data["tokenomics"], run_id)
                    self.repo.save_artifact(run_id, "risk_events", data["risk_events"], run_id)
                    self.repo.save_artifact(run_id, "documents", data["documents"], run_id)
                    self.repo.save_artifact(run_id, "web_search", data["web_search"], run_id)
                elif state == RunState.DUE_DILIGENCE:
                    data = self.repo.artifact(run_id, "market_data")
                    result = agents["dd"].run(run_id, data, symbol)
                    self.repo.save_artifact(run_id, "due_diligence", result, run_id)
                elif state == RunState.RISK_REVIEW:
                    result = agents["risk"].run(run_id, self.repo.artifact(run_id, "market_data"))
                    self.repo.save_artifact(run_id, "risk_review", result, run_id)
                elif state == RunState.STRATEGY:
                    result = agents["strategy"].run(run_id, symbol, self.repo.artifact(run_id, "market_data"), self.repo.artifact(run_id, "risk_review"))
                    self.repo.save_artifact(run_id, "strategy", result, run_id)
                elif state == RunState.RED_TEAM:
                    result = agents["red"].run(
                        run_id,
                        self.repo.artifact(run_id, "market_data"),
                        self.repo.artifact(run_id, "due_diligence"),
                        self.repo.artifact(run_id, "strategy"),
                        self.repo.artifact(run_id, "risk_review"),
                    )
                    self.repo.save_artifact(run_id, "red_team", result, run_id)
                elif state == RunState.EVALUATION:
                    artifacts = self.repo.artifacts(run_id)
                    repeat = agents["data"].try_tool(run_id, "backtest", {"window": 3, "initial_cash": 10000, "fee_bps": 10, "slippage_bps": 20})[1]
                    result = evaluate_workflow(
                        artifacts, repeat or {}, expectation,
                        planned_stages=plan, executed_stages=executed,
                    )
                    self.repo.save_artifact(run_id, "evaluation", result, run_id)
                    if not result["passed"]:
                        raise ValidationError(f"Deterministic invariants failed: {result['failed_checks']}")
                elif state == RunState.REPORTING:
                    # Persist metered usage so the report's cost and cache numbers
                    # come from the audit stream rather than a second accounting.
                    self.repo.save_artifact(run_id, "model_usage", self.repo.model_usage(run_id), run_id)
                    artifacts = self.repo.artifacts(run_id)
                    markdown = render_report(run_id, config.goal, artifacts)
                    paths = write_reports(config.report_dir, run_id, markdown, {"run_id": run_id, "goal": config.goal, "artifacts": artifacts})
                    self.repo.save_artifact(run_id, "final_report", {"markdown": markdown, "paths": paths, "simulation_only": True}, run_id)
                else:
                    raise InvalidTransition(f"No executor for state {state}")
                state = self._stage(run_id, state, next_state, context, config, label)
            except Exception as exc:
                if isinstance(exc, InjectedStageCrash):
                    state = exc.recovery_state
                context["checkpoint_state"] = state.value
                self.repo.save_context(run_id, state, context, increment_step=False)
                self.repo.set_error(run_id, RunState.FAILED, str(exc))
                self.repo.event(run_id, run_id, "run_failed", "orchestrator", {"state": state, "error": str(exc)})
                raise
        return self.repo.get_run(run_id)

    def _load_plan_steps(self, run_id: str) -> list[str]:
        """Read the approved plan back. A run stored before plan validation existed
        may hold an unknown stage name; that must not brick resumption, so it is
        logged and replaced by the default plan rather than raised."""
        plan = self.repo.artifact(run_id, "plan") or {}
        raw = plan.get("steps")
        try:
            return normalise(raw)
        except ValidationError as exc:
            self.repo.event(run_id, run_id, "plan_invalid_on_resume", "orchestrator",
                            {"steps": raw, "error": str(exc), "fallback": list(DEFAULT_PLAN)})
            return list(DEFAULT_PLAN)

    @staticmethod
    def _next_state(current: RunState, sequence: list[RunState]) -> RunState:
        """The next planned stage, or COMPLETED after the last one."""
        if current not in sequence:
            raise InvalidTransition(
                f"State {current} is not part of the approved plan {[s.value for s in sequence]}"
            )
        index = sequence.index(current)
        return sequence[index + 1] if index + 1 < len(sequence) else RunState.COMPLETED

    def _stage(self, run_id: str, current: RunState, next_state: RunState, context: dict[str, Any], config: RunConfig, label: str) -> RunState:
        self._transition(run_id, current, next_state, {"checkpoint": label})
        context["checkpoint_state"] = next_state.value
        self.repo.save_context(run_id, next_state, context, increment_step=False)
        if config.crash_after == label:
            raise InjectedStageCrash(label, next_state)
        return next_state

    def _transition(self, run_id: str, expected: RunState, target: RunState, payload: dict[str, Any]) -> RunState:
        if not can_transition(expected, target):
            raise InvalidTransition(f"{expected} -> {target} is not allowed")
        actual = RunState(self.repo.get_run(run_id)["state"])
        if actual != expected:
            raise InvalidTransition(f"Expected state {expected}, found {actual}")
        run = self.repo.get_run(run_id)
        self.repo.save_context(run_id, target, run["context"])
        self.repo.event(run_id, run_id, "state_transition", "orchestrator", {"from": expected, "to": target, **payload})
        return target

    def _check_model_budget(self, run_id: str, model: ModelProvider, prompt_text: str = "") -> None:
        """Admission control on an upper bound, never on a per-call average.

        ``prompt_text`` lets the planner's own request be priced before it is sent;
        a flat estimate would let one long planning call blow the budget that the
        flat estimate claimed to protect.
        """
        run = self.repo.get_run(run_id)
        budget = run["config"]["budget"]
        if run["model_calls"] + 1 > budget["max_model_calls"]:
            raise BudgetExceeded(f"Model call budget exceeded（模型调用预算已用尽）: {budget['max_model_calls']}")
        upper = worst_case_cost_cny(
            getattr(model, "model_name", ""),
            estimate_tokens(prompt_text),
            int(getattr(model, "max_tokens", 2048) or 2048),
        )
        if upper is None:
            upper = float(getattr(model, "estimated_cost_cny", 0.0) or 0.0)
        if run["cost_cny"] + upper > budget["max_cost_cny"]:
            raise BudgetExceeded(
                f"Estimated model cost budget exceeded（成本预算已用尽）: 本次最坏 {upper:.4f} CNY + 已用 "
                f"{run['cost_cny']:.4f} > 上限 {budget['max_cost_cny']} CNY"
            )

    @staticmethod
    def _config(raw: dict[str, Any]) -> RunConfig:
        budget = raw.get("budget", {})
        allowed = Budget.__dataclass_fields__.keys()
        clean_budget = {key: value for key, value in budget.items() if key in allowed}
        if "max_cost_usd" in budget and "max_cost_cny" not in budget:
            clean_budget["max_cost_cny"] = float(budget["max_cost_usd"])
        config_fields = RunConfig.__dataclass_fields__.keys()
        clean = {key: value for key, value in raw.items() if key in config_fields and key != "budget"}
        return RunConfig(**{**clean, "budget": Budget(**clean_budget)})

    def replay(self, run_id: str) -> dict[str, Any]:
        return {
            "run": self.repo.get_run(run_id),
            "events": self.repo.events(run_id),
            "tool_calls": self.repo.tool_calls_detailed(run_id),
            "approvals": self.repo.approvals(run_id),
        }

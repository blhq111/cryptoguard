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
from .model import ModelProvider, ModelReply, actual_cost, model_from_env
from .models import Budget, RunConfig, RunState
from .reporting import render_report, write_reports
from .security import contains_injection
from .storage import Repository
from .tools import ToolGateway, build_tools, fixture_symbol, live_search_available

ROOT = Path(__file__).resolve().parents[2]
EVAL_CASES = ROOT / "examples" / "eval_cases.json"


class InjectedStageCrash(RuntimeError):
    def __init__(self, label: str, recovery_state: RunState):
        super().__init__(f"Injected crash after checkpoint: {label}")
        self.recovery_state = recovery_state


TRANSITIONS: dict[RunState, set[RunState]] = {
    RunState.CREATED: {RunState.PLANNED, RunState.FAILED, RunState.CANCELLED},
    RunState.PLANNED: {RunState.AWAITING_APPROVAL, RunState.FAILED, RunState.CANCELLED},
    RunState.AWAITING_APPROVAL: {RunState.COLLECTING, RunState.CANCELLED, RunState.FAILED},
    RunState.COLLECTING: {RunState.DUE_DILIGENCE, RunState.FAILED, RunState.CANCELLED},
    RunState.DUE_DILIGENCE: {RunState.RISK_REVIEW, RunState.FAILED, RunState.CANCELLED},
    RunState.RISK_REVIEW: {RunState.STRATEGY, RunState.FAILED, RunState.CANCELLED},
    RunState.STRATEGY: {RunState.RED_TEAM, RunState.FAILED, RunState.CANCELLED},
    RunState.RED_TEAM: {RunState.EVALUATION, RunState.FAILED, RunState.CANCELLED},
    RunState.EVALUATION: {RunState.REPORTING, RunState.FAILED, RunState.CANCELLED},
    RunState.REPORTING: {RunState.COMPLETED, RunState.FAILED, RunState.CANCELLED},
    RunState.COMPLETED: set(),
    RunState.CANCELLED: set(),
    RunState.FAILED: set(),
}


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
        live = bool(config.enable_live_data and live_search_available())
        for tool in build_tools(config.fixture_path, live_search=live):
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
            self._check_model_budget(run_id, model)
            planned, reply = self._plan(run_id, config, model, gateway)
            self.repo.record_model(run_id, run_id, "orchestrator", reply.provider, actual_cost(reply, model), reply.prompt_tokens, reply.completion_tokens, reply.model, reply.degraded, reply.latency_ms)
            symbol = config.symbol or fixture_symbol(config.fixture_path)
            self.repo.save_context(run_id, RunState.CREATED, {"symbol": symbol}, increment_step=False)
            plan = {
                **planned,
                "symbol": symbol,
                "security_policy": {
                    "real_trading": False,
                    "untrusted_inputs": True,
                    "injection_in_user_goal_detected": contains_injection(config.goal),
                },
                "sources": {"model_provider": getattr(model, "name", "unknown"), "model": getattr(model, "model_name", ""), "live_search": bool(config.enable_live_data and live_search_available())},
            }
            self.repo.save_artifact(run_id, "plan", plan, run_id)
            self._transition(run_id, RunState.CREATED, RunState.PLANNED, {"plan": "created"})
            self._transition(run_id, RunState.PLANNED, RunState.AWAITING_APPROVAL, {"approval": "research_plan"})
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
                "steps": ["collect", "due_diligence", "risk_review", "strategy", "red_team", "evaluation", "report"],
                "requires_human_approval": True,
                "degraded": True,
                "degrade_reason": str(exc)[:300],
            }
            return fallback, ModelReply(data=fallback, provider=getattr(model, "name", "unknown"), model=getattr(model, "model_name", ""), degraded=True, note=str(exc)[:300])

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
        if RunState.CANCELLED not in TRANSITIONS[state]:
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
        while state not in {RunState.COMPLETED, RunState.CANCELLED, RunState.AWAITING_APPROVAL}:
            current = self.repo.get_run(run_id)
            try:
                if time.monotonic() - self.started_at > self.timeout_seconds:
                    raise BudgetExceeded("Wall-clock timeout exceeded（超过墙钟预算）")
                if current["steps"] >= config.budget.max_steps:
                    raise BudgetExceeded("Maximum workflow steps exceeded（超过最大步数）")
                if state == RunState.COLLECTING:
                    context["symbol"] = symbol
                    data = agents["data"].run(run_id, symbol, config.goal)
                    self.repo.save_artifact(run_id, "market_data", data, run_id)
                    self.repo.save_artifact(run_id, "onchain_data", data["onchain_data"], run_id)
                    self.repo.save_artifact(run_id, "project_facts", data["project_facts"], run_id)
                    self.repo.save_artifact(run_id, "tokenomics", data["tokenomics"], run_id)
                    self.repo.save_artifact(run_id, "risk_events", data["risk_events"], run_id)
                    self.repo.save_artifact(run_id, "documents", data["documents"], run_id)
                    self.repo.save_artifact(run_id, "web_search", data["web_search"], run_id)
                    state = self._stage(run_id, state, RunState.DUE_DILIGENCE, context, config, "collection")
                elif state == RunState.DUE_DILIGENCE:
                    data = self.repo.artifact(run_id, "market_data")
                    result = agents["dd"].run(run_id, data, symbol)
                    self.repo.save_artifact(run_id, "due_diligence", result, run_id)
                    state = self._stage(run_id, state, RunState.RISK_REVIEW, context, config, "due_diligence")
                elif state == RunState.RISK_REVIEW:
                    result = agents["risk"].run(run_id, self.repo.artifact(run_id, "market_data"))
                    self.repo.save_artifact(run_id, "risk_review", result, run_id)
                    state = self._stage(run_id, state, RunState.STRATEGY, context, config, "risk_review")
                elif state == RunState.STRATEGY:
                    result = agents["strategy"].run(run_id, symbol, self.repo.artifact(run_id, "market_data"), self.repo.artifact(run_id, "risk_review"))
                    self.repo.save_artifact(run_id, "strategy", result, run_id)
                    state = self._stage(run_id, state, RunState.RED_TEAM, context, config, "strategy")
                elif state == RunState.RED_TEAM:
                    result = agents["red"].run(
                        run_id,
                        self.repo.artifact(run_id, "market_data"),
                        self.repo.artifact(run_id, "due_diligence"),
                        self.repo.artifact(run_id, "strategy"),
                        self.repo.artifact(run_id, "risk_review"),
                    )
                    self.repo.save_artifact(run_id, "red_team", result, run_id)
                    state = self._stage(run_id, state, RunState.EVALUATION, context, config, "red_team")
                elif state == RunState.EVALUATION:
                    artifacts = self.repo.artifacts(run_id)
                    repeat = agents["data"].try_tool(run_id, "backtest", {"window": 3, "initial_cash": 10000, "fee_bps": 10, "slippage_bps": 20})[1]
                    result = evaluate_workflow(artifacts, repeat or {}, expectation)
                    self.repo.save_artifact(run_id, "evaluation", result, run_id)
                    if not result["passed"]:
                        raise ValidationError(f"Deterministic invariants failed: {result['failed_checks']}")
                    state = self._stage(run_id, state, RunState.REPORTING, context, config, "evaluation")
                elif state == RunState.REPORTING:
                    artifacts = self.repo.artifacts(run_id)
                    markdown = render_report(run_id, config.goal, artifacts)
                    paths = write_reports(config.report_dir, run_id, markdown, {"run_id": run_id, "goal": config.goal, "artifacts": artifacts})
                    self.repo.save_artifact(run_id, "final_report", {"markdown": markdown, "paths": paths, "simulation_only": True}, run_id)
                    state = self._stage(run_id, state, RunState.COMPLETED, context, config, "reporting")
                else:
                    raise InvalidTransition(f"No executor for state {state}")
            except Exception as exc:
                if isinstance(exc, InjectedStageCrash):
                    state = exc.recovery_state
                context["checkpoint_state"] = state.value
                self.repo.save_context(run_id, state, context, increment_step=False)
                self.repo.set_error(run_id, RunState.FAILED, str(exc))
                self.repo.event(run_id, run_id, "run_failed", "orchestrator", {"state": state, "error": str(exc)})
                raise
        return self.repo.get_run(run_id)

    def _stage(self, run_id: str, current: RunState, next_state: RunState, context: dict[str, Any], config: RunConfig, label: str) -> RunState:
        self._transition(run_id, current, next_state, {"checkpoint": label})
        context["checkpoint_state"] = next_state.value
        self.repo.save_context(run_id, next_state, context, increment_step=False)
        if config.crash_after == label:
            raise InjectedStageCrash(label, next_state)
        return next_state

    def _transition(self, run_id: str, expected: RunState, target: RunState, payload: dict[str, Any]) -> RunState:
        if target not in TRANSITIONS[expected]:
            raise InvalidTransition(f"{expected} -> {target} is not allowed")
        actual = RunState(self.repo.get_run(run_id)["state"])
        if actual != expected:
            raise InvalidTransition(f"Expected state {expected}, found {actual}")
        run = self.repo.get_run(run_id)
        self.repo.save_context(run_id, target, run["context"])
        self.repo.event(run_id, run_id, "state_transition", "orchestrator", {"from": expected, "to": target, **payload})
        return target

    def _check_model_budget(self, run_id: str, model: ModelProvider) -> None:
        run = self.repo.get_run(run_id)
        budget = run["config"]["budget"]
        if run["model_calls"] + 1 > budget["max_model_calls"]:
            raise BudgetExceeded(f"Model call budget exceeded（模型调用预算已用尽）: {budget['max_model_calls']}")
        estimate = getattr(model, "estimated_cost_cny", 0.0)
        if run["cost_cny"] + estimate > budget["max_cost_cny"]:
            raise BudgetExceeded(f"Estimated model cost budget exceeded（成本预算已用尽）: {budget['max_cost_cny']} CNY")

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

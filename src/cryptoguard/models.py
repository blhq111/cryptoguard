from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class RunState(StrEnum):
    CREATED = "CREATED"
    PLANNED = "PLANNED"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    COLLECTING = "COLLECTING"
    DUE_DILIGENCE = "DUE_DILIGENCE"
    RISK_REVIEW = "RISK_REVIEW"
    STRATEGY = "STRATEGY"
    RED_TEAM = "RED_TEAM"
    EVALUATION = "EVALUATION"
    REPORTING = "REPORTING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


STAGE_ORDER: tuple[RunState, ...] = (
    RunState.CREATED,
    RunState.PLANNED,
    RunState.AWAITING_APPROVAL,
    RunState.COLLECTING,
    RunState.DUE_DILIGENCE,
    RunState.RISK_REVIEW,
    RunState.STRATEGY,
    RunState.RED_TEAM,
    RunState.EVALUATION,
    RunState.REPORTING,
    RunState.COMPLETED,
)


@dataclass(frozen=True)
class Evidence:
    evidence_id: str
    source: str
    observed_at: str
    content: dict[str, Any]
    mode: str = "mock"
    scope: str = "fixture"


@dataclass(frozen=True)
class Claim:
    claim_id: str
    kind: str
    text: str
    evidence_ids: list[str]
    confidence: str
    information_gaps: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ToolResult:
    ok: bool
    data: Any = None
    error_code: str | None = None
    error_message: str | None = None
    retryable: bool = False
    duration_ms: float = 0.0
    call_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Budget:
    max_steps: int = 20
    max_tool_calls: int = 40
    timeout_seconds: int = 120
    max_model_calls: int = 20
    # All monetary values are CNY. Estimated cost is a budget guard, not an invoice.
    max_cost_cny: float = 8.0
    max_total_tokens: int = 400_000


@dataclass(frozen=True)
class RunConfig:
    goal: str
    fixture_path: str
    report_dir: str = "reports"
    model_provider: str = "mock"
    model_name: str = ""
    symbol: str = ""
    auto_approve: bool = False
    enable_live_data: bool = False
    # Public, credential-free structured sources. Empty means "no live data at
    # all"; the orchestrator only fills this when enable_live_data is True.
    live_sources: tuple[str, ...] = ()
    # "live" = real HTTP, "replay" = recorded transcript (always labelled replay).
    live_mode: str = "live"
    # Opt-in: let the model choose tools inside the bounded, whitelisted loop.
    # Default False keeps the deterministic pipeline as the regression baseline.
    agent_loop: bool = False
    # Operator-declared plan. Empty means "let the planner decide". An explicit
    # plan is validated by the same stage table, so a narrow workflow is a real,
    # auditable program rather than a hidden flag.
    plan_steps: tuple[str, ...] = ()
    fail_tool_once: str | None = None
    crash_after: str | None = None
    budget: Budget = field(default_factory=Budget)

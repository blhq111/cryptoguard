from __future__ import annotations

import concurrent.futures
import hashlib
import json
import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from ..errors import BudgetExceeded, NoDataError, PolicyDenied, RecoverableToolError, SourceUnavailable, ValidationError
from ..models import ToolResult
from ..security import assert_no_real_asset_action, redact


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    read_only: bool = True
    simulation: bool = False
    timeout_seconds: float = 5.0
    cacheable: bool = True
    network: bool = False
    mode: str = "mock"


class Tool(ABC):
    spec: ToolSpec

    @abstractmethod
    def execute(self, params: dict[str, Any]) -> Any: ...


def validate_schema(schema: dict[str, Any], params: dict[str, Any]) -> None:
    if not isinstance(params, dict):
        raise ValidationError("Tool parameters must be an object")
    required = schema.get("required", [])
    missing = [key for key in required if key not in params]
    if missing:
        raise ValidationError(f"Missing required parameters: {missing}")
    allowed = set(schema.get("properties", {}))
    unknown = set(params) - allowed
    if unknown:
        raise ValidationError(f"Unknown parameters: {sorted(unknown)}")
    expected_types = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "object": dict, "array": list}
    for key, value in params.items():
        definition = schema["properties"][key]
        expected = expected_types.get(definition.get("type"))
        if expected and not isinstance(value, expected):
            raise ValidationError(f"Parameter {key} has incorrect type")
        if "enum" in definition and value not in definition["enum"]:
            raise ValidationError(f"Parameter {key} is outside allowed values")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if "minimum" in definition and value < definition["minimum"]:
                raise ValidationError(f"Parameter {key} is below minimum")
            if "maximum" in definition and value > definition["maximum"]:
                raise ValidationError(f"Parameter {key} is above maximum")


class ToolGateway:
    """Sole permission, validation, retry, timeout, cache and audit boundary."""

    def __init__(self, repository: Any, max_calls_per_run: int = 40, fail_tool_once: str | None = None):
        self.repository = repository
        self.max_calls_per_run = max_calls_per_run
        self.fail_tool_once = fail_tool_once
        self.tools: dict[str, Tool] = {}
        self.run_calls: dict[str, int] = {}
        self.failures_injected: set[str] = set()
        self.cache: dict[str, Any] = {}

    def register(self, tool: Tool) -> None:
        if tool.spec.name in self.tools:
            raise ValueError(f"Duplicate tool: {tool.spec.name}")
        self.tools[tool.spec.name] = tool

    def manifest(self) -> list[dict[str, Any]]:
        return [
            {
                "name": t.spec.name,
                "description": t.spec.description,
                "schema": t.spec.parameters,
                "read_only": t.spec.read_only,
                "simulation": t.spec.simulation,
                "network": t.spec.network,
                "mode": t.spec.mode,
            }
            for t in self.tools.values()
        ]

    def allowed_for(self, role: str, allowed: set[str] | None) -> list[str]:
        names = list(self.tools)
        return [name for name in names if allowed is None or name in allowed]

    def _next_call_number(self, run_id: str) -> int:
        """Budget counters are derived from persisted rows so resume cannot reset them."""
        current = self.run_calls.get(run_id)
        if current is None:
            current = self.repository.count_tool_calls(run_id)
        current += 1
        self.run_calls[run_id] = current
        return current

    def invoke(self, run_id: str, agent: str, name: str, params: dict[str, Any]) -> ToolResult:
        call_id = str(uuid.uuid4())
        started = time.perf_counter()
        count = self._next_call_number(run_id)
        if count > self.max_calls_per_run:
            raise BudgetExceeded(f"Tool call budget exceeded（工具调用预算已用尽）: {self.max_calls_per_run}")
        try:
            assert_no_real_asset_action(name, params)
            if name not in self.tools:
                raise PolicyDenied(f"Tool is not registered: {name}")
            tool = self.tools[name]
            if not tool.spec.read_only and not tool.spec.simulation:
                raise PolicyDenied("Non-read tools must be explicitly simulated")
            validate_schema(tool.spec.parameters, params)
            if name == self.fail_tool_once and name not in self.failures_injected:
                self.failures_injected.add(name)
                raise RecoverableToolError(f"Injected transient failure: {name}")
            cache_key = hashlib.sha256(json.dumps({"tool": name, "params": params}, sort_keys=True).encode()).hexdigest()
            if tool.spec.cacheable and cache_key in self.cache:
                data = self.cache[cache_key]
            else:
                data = self._execute_with_timeout(tool, params)
                if tool.spec.cacheable:
                    self.cache[cache_key] = data
            result = ToolResult(ok=True, data=data, duration_ms=(time.perf_counter() - started) * 1000, call_id=call_id)
            self.repository.record_tool({"call_id": call_id, "run_id": run_id, "agent": agent, "tool_name": name, "params": params, "status": "success", "result": data, "duration_ms": result.duration_ms})
            return result
        except (PolicyDenied, ValidationError, BudgetExceeded, NoDataError) as exc:
            code = "NO_DATA" if isinstance(exc, NoDataError) else exc.__class__.__name__
            status = "denied" if isinstance(exc, PolicyDenied) else "invalid"
            result = ToolResult(ok=False, error_code=code, error_message=str(exc), duration_ms=(time.perf_counter() - started) * 1000, call_id=call_id)
            self.repository.record_tool({"call_id": call_id, "run_id": run_id, "agent": agent, "tool_name": name, "params": redact(params), "status": status, "error": f"{code}: {exc}", "duration_ms": result.duration_ms})
            if isinstance(exc, BudgetExceeded):
                raise
            return result
        except RecoverableToolError as exc:
            result = ToolResult(ok=False, error_code="TRANSIENT_TOOL_ERROR", error_message=str(exc), retryable=True, duration_ms=(time.perf_counter() - started) * 1000, call_id=call_id)
            self.repository.record_tool({"call_id": call_id, "run_id": run_id, "agent": agent, "tool_name": name, "params": params, "status": "retryable_error", "error": str(exc), "duration_ms": result.duration_ms})
            return result
        except SourceUnavailable as exc:
            result = ToolResult(ok=False, error_code="SOURCE_UNAVAILABLE", error_message=str(exc), retryable=True, duration_ms=(time.perf_counter() - started) * 1000, call_id=call_id)
            self.repository.record_tool({"call_id": call_id, "run_id": run_id, "agent": agent, "tool_name": name, "params": params, "status": "source_unavailable", "error": str(exc), "duration_ms": result.duration_ms})
            return result
        except TimeoutError as exc:
            result = ToolResult(ok=False, error_code="TOOL_TIMEOUT", error_message="Tool exceeded deadline", retryable=True, duration_ms=(time.perf_counter() - started) * 1000, call_id=call_id)
            self.repository.record_tool({"call_id": call_id, "run_id": run_id, "agent": agent, "tool_name": name, "params": params, "status": "timeout", "error": str(exc), "duration_ms": result.duration_ms})
            return result

    def invoke_with_retry(self, run_id: str, agent: str, name: str, params: dict[str, Any], max_attempts: int = 2) -> ToolResult:
        result = None
        for attempt in range(max_attempts):
            result = self.invoke(run_id, agent, name, params)
            if result.ok or not result.retryable:
                return result
            self.repository.event(run_id, run_id, "tool_retry", agent, {"tool": name, "next_attempt": attempt + 2})
        assert result is not None
        return result

    @staticmethod
    def _execute_with_timeout(tool: Tool, params: dict[str, Any]) -> Any:
        executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        future = executor.submit(tool.execute, params)
        try:
            return future.result(timeout=tool.spec.timeout_seconds)
        except concurrent.futures.TimeoutError:
            future.cancel()
            raise TimeoutError(tool.spec.name)
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

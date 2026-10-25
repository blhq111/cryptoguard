from __future__ import annotations

import json
import mimetypes
import os
import threading
import traceback
import urllib.parse
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .errors import BudgetExceeded, InvalidTransition, ValidationError
from .models import STAGE_ORDER, Budget, RunConfig, RunState
from .orchestrator import Orchestrator, load_expectation
from .storage import Repository
from .tools import live_search_available

WEB_ROOT = Path(__file__).resolve().parent / "web"
ROOT = Path(__file__).resolve().parents[2]
DEFAULT_FIXTURE = str(ROOT / "examples" / "aurora_fixture.json")
HEALTHY_FIXTURE = str(ROOT / "examples" / "helios_fixture.json")

_JOB_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="cryptoguard-run")
_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()
_ACTIVE: set[str] = set()
_ACTIVE_GUARD = threading.Lock()


def _lock_for(run_id: str) -> threading.Lock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(run_id, threading.Lock())


def _mark_active(run_id: str, active: bool) -> None:
    with _ACTIVE_GUARD:
        if active:
            _ACTIVE.add(run_id)
        else:
            _ACTIVE.discard(run_id)


def is_active(run_id: str) -> bool:
    with _ACTIVE_GUARD:
        return run_id in _ACTIVE


def _run_job(db_path: str, run_id: str, eval_case: str = "") -> None:
    """Execute a run in the background with its own connection and one exclusive lock."""
    lock = _lock_for(run_id)
    if not lock.acquire(blocking=False):
        return
    _mark_active(run_id, True)
    repo = Repository(db_path)
    try:
        Orchestrator(repo).resume(run_id, load_expectation(eval_case))
    except Exception as exc:  # the run row already records FAILED; log for the operator
        repo.event(run_id, run_id, "web_job_error", "webapp", {"error_type": type(exc).__name__, "error": str(exc)[:400]})
        print(f"[cryptoguard] run {run_id} failed: {type(exc).__name__}: {exc}")
    finally:
        repo.close()
        _mark_active(run_id, False)
        lock.release()


def start_background(db_path: str, run_id: str, eval_case: str = "") -> None:
    _JOB_POOL.submit(_run_job, db_path, run_id, eval_case)


def _stage_status(state: str) -> list[dict[str, str]]:
    """Map a run state onto the 11-stage pipeline for the UI stepper."""
    order = [stage.value for stage in STAGE_ORDER]
    if state in order:
        index = order.index(state)
        return [
            {"name": name, "status": "done" if i < index else ("current" if i == index else "pending")}
            for i, name in enumerate(order)
        ]
    if state == RunState.FAILED.value:
        return [{"name": name, "status": "unknown"} for name in order]
    if state == RunState.CANCELLED.value:
        return [{"name": name, "status": "cancelled"} for name in order]
    return [{"name": name, "status": "pending"} for name in order]


def _degradations(artifacts: dict[str, Any]) -> list[str]:
    checks = {
        "规划": artifacts.get("plan", {}).get("degraded"),
        "项目尽调": artifacts.get("due_diligence", {}).get("degraded"),
        "独立风险审查": artifacts.get("risk_review", {}).get("degraded"),
        "策略": (artifacts.get("strategy", {}).get("hypothesis", {}) or {}).get("degraded"),
        "红队复核": artifacts.get("red_team", {}).get("degraded"),
    }
    return [name for name, flag in checks.items() if flag]


def run_payload(repo: Repository, run_id: str) -> dict[str, Any]:
    run = repo.get_run(run_id)
    artifacts = repo.artifacts(run_id)
    evaluation = artifacts.get("evaluation", {}) or {}
    strategy = artifacts.get("strategy", {}) or {}
    risks = artifacts.get("risk_review", {}) or {}
    search = artifacts.get("web_search", {}) or {}
    plan = artifacts.get("plan", {}) or {}
    return {
        "run": run,
        "state": run["state"],
        "stages": _stage_status(run["state"]),
        "artifacts": artifacts,
        "artifact_manifest": repo.artifact_manifest(run_id),
        "events": repo.events(run_id),
        "tool_calls": repo.tool_calls_detailed(run_id),
        "approvals": repo.approvals(run_id),
        "active": is_active(run_id),
        "degradations": _degradations(artifacts),
        "decision": (strategy.get("paper_decision", {}) or {}).get("status"),
        "risk_summary": {
            "total": len(risks.get("risks", []) or []),
            "critical": sum(1 for risk in risks.get("risks", []) or [] if risk.get("severity") == "critical"),
            "escalation": risks.get("human_escalation_required"),
            "model_added": risks.get("model_risk_count", 0),
        },
        "evaluation": {
            "passed": evaluation.get("passed"),
            "checks": evaluation.get("checks", {}),
            "failed": evaluation.get("failed_checks", []),
            "metrics": evaluation.get("metrics", {}),
            "scenario": evaluation.get("scenario", {}),
        },
        "data_mode": search.get("mode") or ("mock" if artifacts else "unknown"),
        "model": {
            "provider": plan.get("sources", {}).get("model_provider"),
            "name": plan.get("sources", {}).get("model"),
            "live_search": plan.get("sources", {}).get("live_search"),
        },
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "CryptoGuardConsole/2.0"
    db_path: str = ""
    verbose: bool = False

    # -------------------------------------------------------------- transport
    def log_message(self, fmt: str, *args: Any) -> None:
        if not self.verbose:
            return
        message = fmt % args if args else fmt
        if "/api/" in message:
            print(f"[cryptoguard] {message}")

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, payload: Any) -> None:
        self._send(status, json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8"), "application/json; charset=utf-8")

    def _error(self, status: int, message: str, kind: str = "error") -> None:
        self._json(status, {"ok": False, "error_type": kind, "error": message})

    def _repo(self) -> Repository:
        return Repository(self.db_path)

    def _guard_write(self) -> bool:
        """Local-only console: reject cross-origin and non-JSON writes."""
        origin = self.headers.get("Origin")
        if origin and not any(token in origin for token in ("127.0.0.1", "localhost", "::1")):
            self._error(403, "Cross-origin write rejected", "PolicyDenied")
            return False
        if "application/json" not in (self.headers.get("Content-Type") or ""):
            self._error(415, "Content-Type must be application/json", "ValidationError")
            return False
        return True

    def _body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 1_000_000:
            return {}
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise ValidationError(f"Invalid JSON body: {exc}") from exc
        return payload if isinstance(payload, dict) else {}

    # -------------------------------------------------------------------- HTTP
    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler contract
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            if path.startswith("/api/"):
                return self._api_get(path, urllib.parse.parse_qs(parsed.query))
            return self._static(path)
        except KeyError as exc:
            self._error(404, str(exc), "NotFound")
        except Exception as exc:  # noqa: BLE001 - surface a clean error, never crash the server
            traceback.print_exc()
            self._error(500, f"{type(exc).__name__}: {exc}")

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        if not self._guard_write():
            return
        try:
            return self._api_post(parsed.path)
        except (ValidationError, InvalidTransition, BudgetExceeded) as exc:
            self._error(400, str(exc), type(exc).__name__)
        except KeyError as exc:
            self._error(404, str(exc), "NotFound")
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._error(500, f"{type(exc).__name__}: {exc}")

    # ------------------------------------------------------------------ static
    def _static(self, path: str) -> None:
        relative = "index.html" if path in ("/", "") else path.lstrip("/")
        target = (WEB_ROOT / relative).resolve()
        if not str(target).startswith(str(WEB_ROOT.resolve())) or not target.is_file():
            self._error(404, f"Not found: {path}", "NotFound")
            return
        content_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in ("application/javascript", "application/json"):
            content_type += "; charset=utf-8"
        self._send(200, target.read_bytes(), content_type)

    # --------------------------------------------------------------------- API
    def _api_get(self, path: str, query: dict[str, list[str]]) -> None:
        if path == "/api/health":
            return self._json(200, {"ok": True, "service": "cryptoguard-console", "live_search": live_search_available()})
        if path == "/api/bootstrap":
            repo = self._repo()
            try:
                runs = repo.list_runs()
                return self._json(200, {
                    "summary": repo.summary(),
                    "runs": runs,
                    "tool_stats": repo.tool_stats(),
                    "tools": Orchestrator(repo)._gateway(RunConfig(goal="inspect", fixture_path=DEFAULT_FIXTURE)).manifest(),
                    "system": {
                        "live_search": live_search_available(),
                        "real_trading": False,
                        "model_default": "deepseek-flash",
                        "db": self.db_path,
                        "fixtures": {"aurora": DEFAULT_FIXTURE, "helios": HEALTHY_FIXTURE},
                    },
                })
            finally:
                repo.close()
        if path == "/api/audit":
            repo = self._repo()
            try:
                limit = int((query.get("limit") or ["160"])[0])
                return self._json(200, {"events": repo.recent_events(min(max(limit, 10), 500))})
            finally:
                repo.close()
        if path.startswith("/api/runs/"):
            run_id = path.split("/")[3]
            repo = self._repo()
            try:
                payload = run_payload(repo, run_id)
                if path.endswith("/report"):
                    report = repo.artifact(run_id, "final_report") or {}
                    return self._json(200, {"run_id": run_id, "markdown": report.get("markdown", ""), "paths": report.get("paths", {})})
                return self._json(200, payload)
            finally:
                repo.close()
        self._error(404, f"Unknown endpoint: {path}", "NotFound")

    def _api_post(self, path: str) -> None:
        body = self._body()
        if path == "/api/runs":
            return self._create_run(body)
        parts = [segment for segment in path.split("/") if segment]
        if len(parts) == 4 and parts[0] == "api" and parts[1] == "runs":
            run_id, action = parts[2], parts[3]
            repo = self._repo()
            try:
                orchestrator = Orchestrator(repo)
                if action == "approve":
                    actor = str(body.get("actor") or "").strip()
                    if not actor:
                        raise ValidationError("审批需要操作者身份（actor）")
                    orchestrator.approve(run_id, actor, str(body.get("reason") or "Research plan approved; no real asset action authorized"))
                    if body.get("resume", True):
                        start_background(self.db_path, run_id, str(body.get("eval_case") or ""))
                    return self._json(200, {"ok": True, "run_id": run_id, "state": repo.get_run(run_id)["state"], "queued": True})
                if action == "resume":
                    if is_active(run_id):
                        return self._json(202, {"ok": True, "run_id": run_id, "state": repo.get_run(run_id)["state"], "queued": False, "note": "already running"})
                    start_background(self.db_path, run_id, str(body.get("eval_case") or ""))
                    return self._json(200, {"ok": True, "run_id": run_id, "state": repo.get_run(run_id)["state"], "queued": True})
                if action == "cancel":
                    actor = str(body.get("actor") or "").strip()
                    if not actor:
                        raise ValidationError("取消需要操作者身份（actor）")
                    orchestrator.cancel(run_id, actor)
                    return self._json(200, {"ok": True, "run_id": run_id, "state": repo.get_run(run_id)["state"]})
            finally:
                repo.close()
        self._error(404, f"Unknown endpoint: {path}", "NotFound")

    def _create_run(self, body: dict[str, Any]) -> None:
        goal = str(body.get("goal") or "").strip()
        if not goal:
            raise ValidationError("研究目标不能为空")
        fixture_key = str(body.get("fixture") or "aurora")
        fixtures = {"aurora": DEFAULT_FIXTURE, "helios": HEALTHY_FIXTURE}
        fixture = fixtures.get(fixture_key)
        if not fixture:
            raise ValidationError(f"未知夹具：{fixture_key}")
        provider = str(body.get("provider") or "mock")
        if provider not in ("mock", "deepseek"):
            raise ValidationError("provider 只能是 mock 或 deepseek")
        if provider == "deepseek" and not (os.environ.get("DEEPSEEK_API_KEY") or ""):
            raise ValidationError("deepseek 引擎需要设置 DEEPSEEK_API_KEY；未配置时请使用 mock")
        config = RunConfig(
            goal=goal,
            fixture_path=fixture,
            report_dir=str(ROOT / "reports"),
            model_provider=provider,
            model_name=str(body.get("model") or "deepseek-flash"),
            enable_live_data=bool(body.get("live_search")),
            auto_approve=False,
            budget=Budget(
                max_steps=int(body.get("max_steps") or 20),
                max_tool_calls=int(body.get("max_tool_calls") or 40),
                max_model_calls=int(body.get("max_model_calls") or 20),
                max_cost_cny=float(body.get("max_cost_cny") or 8.0),
                timeout_seconds=int(body.get("timeout_seconds") or 120),
            ),
        )
        repo = self._repo()
        try:
            run_id = Orchestrator(repo).create(config)
            return self._json(201, {"ok": True, "run_id": run_id, "state": repo.get_run(run_id)["state"]})
        finally:
            repo.close()


def make_server(db_path: str, host: str = "127.0.0.1", port: int = 8787, verbose: bool = False) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"db_path": db_path, "verbose": verbose})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


def serve(db_path: str, host: str = "127.0.0.1", port: int = 8787, open_browser: bool = False) -> int:
    Repository(db_path).close()  # fail fast on an unusable path
    server = make_server(db_path, host, port, verbose=True)
    url = f"http://{host}:{port}/"
    print(f"CryptoGuard 本地研究台已启动：{url}")
    print("  只读研究 + 模拟；无真实下单、转账或授权能力。按 Ctrl+C 退出。")
    if host not in ("127.0.0.1", "localhost", "::1"):
        print(f"  [警告] 绑定到 {host} 会暴露到局域网；本控制台没有认证，请勿在不可信网络使用。")
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        server.server_close()
    return 0

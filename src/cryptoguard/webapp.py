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

from . import modelconfig
from .errors import BudgetExceeded, InvalidTransition, ValidationError
from .model import PROVIDERS, SUPPORTED_PROVIDERS
from .models import STAGE_ORDER, Budget, RunConfig, RunState
from .orchestrator import Orchestrator, load_expectation
from .services import Services, build_services, seed_knowledge_base
from .storage import Repository
from .tools import ALL_LIVE_SOURCES, live_search_available

WEB_ROOT = Path(__file__).resolve().parent / "web"
ROOT = Path(__file__).resolve().parents[2]
DEFAULT_FIXTURE = str(ROOT / "examples" / "aurora_fixture.json")
HEALTHY_FIXTURE = str(ROOT / "examples" / "helios_fixture.json")

_JOB_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="cryptoguard-run")
_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()
_ACTIVE: set[str] = set()
_ACTIVE_GUARD = threading.Lock()

# Chat/RAG services keep the BM25 index in memory, so they are cached per database
# instead of rebuilt on every request. The index invalidates itself when the corpus
# changes, so a cached instance never serves stale retrieval results.
_SERVICES: dict[str, Services] = {}
_SERVICES_GUARD = threading.Lock()


def services_for(db_path: str) -> Services:
    with _SERVICES_GUARD:
        cached = _SERVICES.get(db_path)
        if cached is not None:
            return cached
    repo = Repository(db_path)
    built = build_services(repo)
    with _SERVICES_GUARD:
        _SERVICES[db_path] = built
    return built


def invalidate_services(db_path: str) -> None:
    """Drop the cached Services so the next call rebuilds with current settings.

    Without this, saving a model configuration changed the stored settings but not
    the ChatService already holding ``model=None``: the settings page said
    "已保存", the connection test passed, and chat kept answering extractively.
    Any change that affects how services are constructed must call this.
    """
    with _SERVICES_GUARD:
        cached = _SERVICES.pop(db_path, None)
    if cached is not None:
        try:
            cached.repo.close()
        except Exception:  # noqa: BLE001 - closing a stale handle must never fail a request
            pass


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

    def _guard_write(self, require_json: bool = True) -> bool:
        """Local-only console: reject cross-origin and non-JSON writes."""
        origin = self.headers.get("Origin")
        if origin and not any(token in origin for token in ("127.0.0.1", "localhost", "::1")):
            self._error(403, "Cross-origin write rejected", "PolicyDenied")
            return False
        if require_json and "application/json" not in (self.headers.get("Content-Type") or ""):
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
        except (ValidationError, InvalidTransition, BudgetExceeded, ValueError) as exc:
            self._error(400, str(exc), type(exc).__name__)
        except KeyError as exc:
            self._error(404, str(exc), "NotFound")
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._error(500, f"{type(exc).__name__}: {exc}")

    def do_DELETE(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        if not self._guard_write(require_json=False):
            return
        try:
            parts = [segment for segment in parsed.path.split("/") if segment]
            if len(parts) == 3 and parts[:2] == ["api", "library"]:
                services = services_for(self.db_path)
                removed = services.kb.delete(parts[2])
                return self._json(200 if removed else 404, {"ok": removed, "doc_id": parts[2]})
            if len(parts) == 3 and parts[:2] == ["api", "memory"]:
                services = services_for(self.db_path)
                return self._json(200, {"ok": True, "memory_id": parts[2], "deleted": services.memory.delete(parts[2])})
            if len(parts) == 4 and parts[:3] == ["api", "chat", "sessions"]:
                services = services_for(self.db_path)
                services.chat.delete_session(parts[3])
                return self._json(200, {"ok": True, "session_id": parts[3]})
            self._error(404, f"Unknown endpoint: {parsed.path}", "NotFound")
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
                    "library": repo.kb_stats(),
                    "memory": {"total": len(repo.list_memory())},
                    "chat": repo.chat_counts(),
                    "tools": Orchestrator(repo)._gateway(RunConfig(goal="inspect", fixture_path=DEFAULT_FIXTURE)).manifest(),
                    # Providers are published, not hardcoded in the front end: a
                    # provider accepted by the API but absent from this list is a
                    # capability the user cannot reach, and one listed but rejected
                    # is a button that always fails.
                    "fixtures": [
                        {"id": key, "label": label, "path": path}
                        for key, (label, path) in FIXTURES.items()
                    ],
                    "run_defaults": {
                        "max_steps": Budget.max_steps,
                        "max_tool_calls": Budget.max_tool_calls,
                        "max_model_calls": Budget.max_model_calls,
                        "max_cost_cny": Budget.max_cost_cny,
                        "timeout_seconds": Budget.timeout_seconds,
                    },
                    "model": modelconfig.status(repo, Path(self.db_path).parent),
                    "providers": [
                        {"id": key, "note": note, "usable": key != "deepseek" or bool(os.environ.get("DEEPSEEK_API_KEY"))}
                        for key, note in PROVIDERS.items()
                    ],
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
        if path == "/api/model":
            repo = self._repo()
            try:
                state = modelconfig.status(repo, Path(self.db_path).parent)
            finally:
                repo.close()
            return self._json(200, {"ok": True, **state, "workbuddy": modelconfig.detected_workbuddy()})
        if path == "/api/audit":
            repo = self._repo()
            try:
                limit = int((query.get("limit") or ["160"])[0])
                return self._json(200, {"events": repo.recent_events(min(max(limit, 10), 500))})
            finally:
                repo.close()
        if path == "/api/chat/sessions":
            services = services_for(self.db_path)
            return self._json(200, {
                "sessions": services.chat.list_sessions(),
                "mode": "llm" if services.model is not None else "extractive",
                "model": services.model_state,
                "web_enabled": services.web_enabled,
                "counts": services.repo.chat_counts(),
            })
        if path.startswith("/api/chat/sessions/"):
            services = services_for(self.db_path)
            return self._json(200, services.chat.history(path.split("/")[4]))
        if path == "/api/library":
            services = services_for(self.db_path)
            query_text = (query.get("q") or [""])[0]
            return self._json(200, {
                "documents": services.kb.repo.list_documents(query=query_text),
                "stats": services.kb.repo.kb_stats(),
                "params": services.improver.genome().get("retrieval", {}),
            })
        if path == "/api/library/search":
            services = services_for(self.db_path)
            q = (query.get("q") or [""])[0].strip()
            if not q:
                return self._json(400, {"ok": False, "error": "缺少检索词"})
            k = min(max(int((query.get("k") or ["5"])[0]), 1), 12)
            params = dict(services.improver.genome().get("retrieval", {}))
            params["top_k"] = k
            results = services.kb.search_with_params(q, params, snippet_chars=320)
            return self._json(200, {"query": q, "results": results, "params": params})
        if path == "/api/memory":
            services = services_for(self.db_path)
            return self._json(200, {"items": services.memory.list(), "stats": services.memory.stats()})
        if path == "/api/rsi":
            services = services_for(self.db_path)
            return self._json(200, services.improver.status())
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
        if path == "/api/model":
            repo = self._repo()
            try:
                settings = modelconfig.save(
                    repo, Path(self.db_path).parent,
                    provider=str(body.get("provider") or "none"),
                    base_url=str(body.get("base_url") or ""),
                    model=str(body.get("model") or ""),
                    estimated_cost_cny=float(body.get("estimated_cost_cny") or 0.0),
                    api_key=(str(body["api_key"]).strip() if body.get("api_key") else None),
                )
                state = modelconfig.status(repo, Path(self.db_path).parent)
            finally:
                repo.close()
            invalidate_services(self.db_path)
            return self._json(200, {
                "ok": True, **state,
                # The value itself is never returned; only where it went.
                "saved_key_store": settings.key_store,
            })
        if path == "/api/model/profile/delete":
            repo = self._repo()
            try:
                removed = modelconfig.remove_profile(repo, Path(self.db_path).parent, str(body.get("provider") or ""))
                state = modelconfig.status(repo, Path(self.db_path).parent)
            finally:
                repo.close()
            invalidate_services(self.db_path)
            return self._json(200, {"ok": True, "removed": removed, **state})
        if path == "/api/model/switch":
            repo = self._repo()
            try:
                modelconfig.switch(repo, Path(self.db_path).parent, str(body.get("provider") or "none"))
                state = modelconfig.status(repo, Path(self.db_path).parent)
            finally:
                repo.close()
            invalidate_services(self.db_path)
            return self._json(200, {"ok": True, **state})
        if path == "/api/model/test":
            repo = self._repo()
            try:
                provider = str(body.get("provider") or "none")
                probe_settings = modelconfig.ModelSettings(
                    provider=provider,
                    base_url=str(body.get("base_url") or ""),
                    model=str(body.get("model") or ""),
                )
                probe_settings.key_ref = f"{provider}:default"
                candidate = str(body.get("api_key") or "").strip() or modelconfig.api_key_for(probe_settings, Path(self.db_path).parent)
                result = modelconfig.probe(probe_settings, candidate)
            finally:
                repo.close()
            return self._json(200, {"ok": True, **result})
        if path == "/api/runs":
            return self._create_run(body)

        # ------------------------------------------------------------- chat
        parts = [segment for segment in path.split("/") if segment]
        if path == "/api/chat/sessions":
            services = services_for(self.db_path)
            session = services.chat.create_session(str(body.get("title") or ""))
            return self._json(201, {"ok": True, "session": session})
        if len(parts) == 5 and parts[:3] == ["api", "chat", "sessions"]:
            services = services_for(self.db_path)
            session_id, action = parts[3], parts[4]
            if action == "messages":
                text = str(body.get("text") or "").strip()
                if not text:
                    raise ValidationError("问题不能为空")
                if len(text) > 2000:
                    raise ValidationError("单个问题不超过 2000 字符")
                result = services.chat.answer(session_id, text, use_web=bool(body.get("use_web")), actor=str(body.get("actor") or "local-user"))
                return self._json(200, {"ok": True, **result})
            if action == "extract-memory":
                created = services.chat.extract_memory(session_id)
                return self._json(200, {"ok": True, "created": created, "count": len(created)})
        if len(parts) == 5 and parts[:3] == ["api", "chat", "messages"] and parts[4] == "feedback":
            services = services_for(self.db_path)
            signal = body.get("signal")
            ok = services.chat.feedback(parts[3], signal)
            return self._json(200 if ok else 404, {"ok": ok})

        # ---------------------------------------------------------- library
        if path == "/api/library/text":
            services = services_for(self.db_path)
            document = services.kb.ingest_text(
                title=str(body.get("title") or "手动录入"),
                text=str(body.get("text") or ""),
                source=str(body.get("source") or "manual"),
                kind="text",
                tags=[str(tag) for tag in (body.get("tags") or [])][:8],
            )
            return self._json(201, {"ok": True, "document": document})
        if path == "/api/library/url":
            services = services_for(self.db_path)
            url = str(body.get("url") or "").strip()
            if not url:
                raise ValidationError("缺少 url")
            document = services.kb.ingest_url(url, title=str(body.get("title") or "") or None)
            return self._json(201, {"ok": True, "document": document})
        if path == "/api/library/run":
            services = services_for(self.db_path)
            run_id = str(body.get("run_id") or "").strip()
            document = services.kb.ingest_run_report(run_id)
            return self._json(201, {"ok": True, "document": document})
        if path == "/api/library/seed":
            outcome = seed_knowledge_base(services_for(self.db_path).repo)
            services_for(self.db_path).kb.invalidate()
            return self._json(200, {"ok": True, **outcome})

        # ----------------------------------------------------------- memory
        if path == "/api/memory":
            services = services_for(self.db_path)
            item = services.memory.add(
                str(body.get("text") or ""),
                kind=str(body.get("kind") or "fact"),
                source="manual",
                confidence=float(body.get("confidence") or 0.9),
                status="confirmed",
            )
            return self._json(201, {"ok": True, "item": item})
        if len(parts) == 4 and parts[:2] == ["api", "memory"]:
            services = services_for(self.db_path)
            memory_id, action = parts[2], parts[3]
            if action == "confirm":
                return self._json(200, {"ok": services.memory.confirm(memory_id)})
            if action == "archive":
                return self._json(200, {"ok": services.memory.archive(memory_id)})

        # -------------------------------------------------------------- rsi
        if path == "/api/rsi/generation":
            services = services_for(self.db_path)
            result = services.improver.run_generation(
                candidates=int(body.get("candidates") or 6),
                margin=float(body.get("margin") or 0.02),
                seed=body.get("seed"),
                auto_promote=bool(body.get("auto_promote", True)),
            )
            return self._json(200, {"ok": True, **result})
        if path == "/api/rsi/revert":
            services = services_for(self.db_path)
            experiment_id = str(body.get("experiment_id") or "")
            if not experiment_id:
                raise ValidationError("缺少 experiment_id")
            return self._json(200, {"ok": True, **services.improver.revert(experiment_id)})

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
        fixture = (FIXTURES.get(fixture_key) or (None, None))[1]
        if not fixture:
            raise ValidationError(f"未知夹具：{fixture_key}")
        provider = str(body.get("provider") or "mock")
        if provider not in SUPPORTED_PROVIDERS:
            raise ValidationError(f"provider 只能是 {', '.join(SUPPORTED_PROVIDERS)}")
        if provider == "deepseek" and not (os.environ.get("DEEPSEEK_API_KEY") or ""):
            raise ValidationError("deepseek 引擎需要设置 DEEPSEEK_API_KEY；未配置时请使用 mock 或 bridge")
        defaults = Budget()
        # The console's "live data" switch now enables the credential-free
        # public adapters too, not only paid DeepSeek search. Callers may narrow
        # the set explicitly; unknown names are refused by build_live_tools.
        live_on = bool(body.get("live_search"))
        requested = body.get("live_sources")
        if isinstance(requested, (list, tuple)):
            live_sources = tuple(str(item) for item in requested)
        else:
            live_sources = ALL_LIVE_SOURCES if live_on else ()
        config = RunConfig(
            goal=goal,
            fixture_path=fixture,
            report_dir=str(ROOT / "reports"),
            model_provider=provider,
            model_name=str(body.get("model") or "deepseek-flash"),
            enable_live_data=live_on,
            live_sources=live_sources,
            live_mode="live",
            auto_approve=False,
            budget=Budget(
                max_steps=int(body.get("max_steps") or defaults.max_steps),
                max_tool_calls=int(body.get("max_tool_calls") or defaults.max_tool_calls),
                max_model_calls=int(body.get("max_model_calls") or defaults.max_model_calls),
                max_cost_cny=float(body.get("max_cost_cny") or defaults.max_cost_cny),
                timeout_seconds=int(body.get("timeout_seconds") or defaults.timeout_seconds),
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


FIXTURES: dict[str, tuple[str, str]] = {
    "aurora": ("AuroraDAO（含 critical 权限风险）", DEFAULT_FIXTURE),
    "helios": ("Helios Labs（无 critical 风险）", HEALTHY_FIXTURE),
}


def serve(db_path: str, host: str = "127.0.0.1", port: int = 8787, open_browser: bool = False) -> int:
    repo = Repository(db_path)
    try:
        if repo.kb_stats()["documents"] == 0:
            outcome = seed_knowledge_base(repo)
            if outcome.get("added"):
                print(f"已载入示例知识库：{outcome['added']} 篇文档（虚构夹具，可用于离线问答）")
    finally:
        repo.close()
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

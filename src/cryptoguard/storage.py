from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from .models import RunState, utc_now
from .security import redact

SCHEMA_VERSION = 2

_BASE_SCHEMA = """
CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY, state TEXT NOT NULL, goal TEXT NOT NULL,
    config_json TEXT NOT NULL, context_json TEXT NOT NULL,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    steps INTEGER NOT NULL DEFAULT 0, model_calls INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0, error TEXT
);
CREATE TABLE IF NOT EXISTS artifacts (
    run_id TEXT NOT NULL, name TEXT NOT NULL, version INTEGER NOT NULL,
    content_json TEXT NOT NULL, created_at TEXT NOT NULL,
    PRIMARY KEY(run_id, name, version), FOREIGN KEY(run_id) REFERENCES runs(run_id)
);
CREATE TABLE IF NOT EXISTS events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
    trace_id TEXT NOT NULL, kind TEXT NOT NULL, actor TEXT NOT NULL,
    payload_json TEXT NOT NULL, created_at TEXT NOT NULL,
    FOREIGN KEY(run_id) REFERENCES runs(run_id)
);
CREATE TABLE IF NOT EXISTS tool_calls (
    call_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, agent TEXT NOT NULL,
    tool_name TEXT NOT NULL, params_json TEXT NOT NULL, status TEXT NOT NULL,
    result_json TEXT, error TEXT, duration_ms REAL NOT NULL,
    created_at TEXT NOT NULL, FOREIGN KEY(run_id) REFERENCES runs(run_id)
);
CREATE TABLE IF NOT EXISTS approvals (
    approval_id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
    kind TEXT NOT NULL, status TEXT NOT NULL, actor TEXT NOT NULL,
    reason TEXT, created_at TEXT NOT NULL, FOREIGN KEY(run_id) REFERENCES runs(run_id)
);
"""

# Forward-only migration ladder. Each entry is a list of statements applied when
# upgrading to that version. Never edit a shipped step; append a new one.
_MIGRATIONS: dict[int, list[str]] = {
    2: [
        "ALTER TABLE runs ADD COLUMN cost_cny REAL NOT NULL DEFAULT 0",
        "ALTER TABLE runs ADD COLUMN prompt_tokens INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE runs ADD COLUMN completion_tokens INTEGER NOT NULL DEFAULT 0",
        "CREATE INDEX IF NOT EXISTS idx_tool_calls_run ON tool_calls(run_id)",
        "CREATE INDEX IF NOT EXISTS idx_events_run ON events(run_id)",
        "CREATE INDEX IF NOT EXISTS idx_artifacts_run ON artifacts(run_id)",
    ],
}


class Repository:
    def __init__(self, path: str):
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA journal_mode=WAL")
        self._migrate()

    # ---------------------------------------------------------------- schema
    def _version(self) -> int:
        row = self.conn.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()
        return int(row[0]) if row else 0

    def _migrate(self) -> None:
        self.conn.executescript(_BASE_SCHEMA)
        version = self._version()
        for target in sorted(_MIGRATIONS):
            if version < target:
                for statement in _MIGRATIONS[target]:
                    try:
                        self.conn.execute(statement)
                    except sqlite3.OperationalError as exc:
                        # Re-running a partially applied migration must be safe.
                        if "duplicate column name" not in str(exc).lower():
                            raise
                version = target
        self.conn.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES('schema_version',?)", (str(max(version, SCHEMA_VERSION)),))
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # ------------------------------------------------------------------ runs
    def create_run(self, run_id: str, goal: str, config: dict[str, Any], trace_id: str) -> None:
        now = utc_now()
        self.conn.execute(
            "INSERT INTO runs(run_id,state,goal,config_json,context_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
            (run_id, RunState.CREATED.value, redact(goal), json.dumps(redact(config)), "{}", now, now),
        )
        self.conn.commit()
        self.event(run_id, trace_id, "run_created", "cli", {"goal": goal})

    def get_run(self, run_id: str) -> dict[str, Any]:
        row = self.conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            raise KeyError(f"Unknown run: {run_id}")
        result = dict(row)
        result["config"] = json.loads(result.pop("config_json"))
        result["context"] = json.loads(result.pop("context_json"))
        return result

    def list_runs(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT run_id,state,goal,created_at,updated_at,steps,model_calls,cost_cny,prompt_tokens,completion_tokens,error, "
            "COALESCE(json_extract(context_json,'$.symbol'), json_extract(config_json,'$.symbol'), '') AS symbol "
            "FROM runs ORDER BY created_at DESC"
        )
        return [dict(row) for row in rows]

    def save_context(self, run_id: str, state: RunState, context: dict[str, Any], increment_step: bool = True) -> None:
        self.conn.execute(
            "UPDATE runs SET state=?,context_json=?,updated_at=?,steps=steps+? WHERE run_id=?",
            (state.value, json.dumps(redact(context), ensure_ascii=False), utc_now(), int(increment_step), run_id),
        )
        self.conn.commit()

    def set_error(self, run_id: str, state: RunState, message: str) -> None:
        self.conn.execute("UPDATE runs SET state=?,error=?,updated_at=? WHERE run_id=?", (state.value, redact(message), utc_now(), run_id))
        self.conn.commit()

    # ------------------------------------------------------------- artifacts
    def save_artifact(self, run_id: str, name: str, content: Any, trace_id: str) -> int:
        version = self.conn.execute("SELECT COALESCE(MAX(version),0)+1 FROM artifacts WHERE run_id=? AND name=?", (run_id, name)).fetchone()[0]
        self.conn.execute(
            "INSERT INTO artifacts(run_id,name,version,content_json,created_at) VALUES(?,?,?,?,?)",
            (run_id, name, version, json.dumps(redact(content), ensure_ascii=False), utc_now()),
        )
        self.conn.commit()
        self.event(run_id, trace_id, "artifact_saved", "orchestrator", {"name": name, "version": version})
        return version

    def artifact(self, run_id: str, name: str) -> Any:
        row = self.conn.execute("SELECT content_json FROM artifacts WHERE run_id=? AND name=? ORDER BY version DESC LIMIT 1", (run_id, name)).fetchone()
        return None if row is None else json.loads(row[0])

    def artifacts(self, run_id: str) -> dict[str, Any]:
        rows = self.conn.execute(
            "SELECT name,content_json FROM artifacts a WHERE run_id=? AND version=(SELECT MAX(version) FROM artifacts WHERE run_id=a.run_id AND name=a.name)",
            (run_id,),
        ).fetchall()
        return {row["name"]: json.loads(row["content_json"]) for row in rows}

    def artifact_manifest(self, run_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT name,version,created_at,length(content_json) AS size_bytes FROM artifacts WHERE run_id=? ORDER BY name,version",
            (run_id,),
        )
        return [dict(row) for row in rows]

    # ---------------------------------------------------------------- events
    def event(self, run_id: str, trace_id: str, kind: str, actor: str, payload: Any) -> None:
        self.conn.execute(
            "INSERT INTO events(run_id,trace_id,kind,actor,payload_json,created_at) VALUES(?,?,?,?,?,?)",
            (run_id, trace_id, kind, actor, json.dumps(redact(payload), ensure_ascii=False), utc_now()),
        )
        self.conn.commit()

    def events(self, run_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM events WHERE run_id=? ORDER BY event_id", (run_id,)).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["payload"] = json.loads(item.pop("payload_json"))
            result.append(item)
        return result

    # ------------------------------------------------------------ tool calls
    def record_tool(self, call: dict[str, Any]) -> None:
        self.conn.execute(
            "INSERT INTO tool_calls(call_id,run_id,agent,tool_name,params_json,status,result_json,error,duration_ms,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                call["call_id"], call["run_id"], call["agent"], call["tool_name"],
                json.dumps(redact(call["params"]), ensure_ascii=False), call["status"],
                json.dumps(redact(call.get("result")), ensure_ascii=False), redact(call.get("error")),
                call["duration_ms"], utc_now(),
            ),
        )
        self.conn.commit()

    def tool_calls(self, run_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT call_id,agent,tool_name,status,error,duration_ms,created_at FROM tool_calls WHERE run_id=? ORDER BY created_at, call_id",
            (run_id,),
        )
        return [dict(row) for row in rows]

    def tool_calls_detailed(self, run_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT call_id,agent,tool_name,status,error,duration_ms,created_at,params_json FROM tool_calls WHERE run_id=? ORDER BY created_at, call_id",
            (run_id,),
        )
        result = []
        for row in rows:
            item = dict(row)
            item["params"] = json.loads(item.pop("params_json"))
            result.append(item)
        return result

    def count_tool_calls(self, run_id: str) -> int:
        """Persisted call count. Budgets must be derived from this, never from process memory."""
        return int(self.conn.execute("SELECT COUNT(*) FROM tool_calls WHERE run_id=?", (run_id,)).fetchone()[0])

    # ---------------------------------------------------------------- models
    def record_model(
        self,
        run_id: str,
        trace_id: str,
        role: str,
        provider: str,
        cost_cny: float = 0.0,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        model_name: str = "",
        degraded: bool = False,
        latency_ms: float = 0.0,
    ) -> None:
        self.conn.execute(
            "UPDATE runs SET model_calls=model_calls+1, cost_cny=cost_cny+?, prompt_tokens=prompt_tokens+?, "
            "completion_tokens=completion_tokens+?, updated_at=? WHERE run_id=?",
            (cost_cny, prompt_tokens, completion_tokens, utc_now(), run_id),
        )
        self.conn.commit()
        self.event(
            run_id, trace_id, "model_call", role,
            {
                "provider": provider, "model": model_name, "cost_cny": round(cost_cny, 6),
                "prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                "degraded": degraded, "latency_ms": round(latency_ms, 1),
            },
        )

    # ------------------------------------------------------------- approvals
    def approval(self, run_id: str, kind: str, status: str, actor: str, reason: str = "") -> None:
        self.conn.execute(
            "INSERT INTO approvals(run_id,kind,status,actor,reason,created_at) VALUES(?,?,?,?,?,?)",
            (run_id, kind, status, actor, reason, utc_now()),
        )
        self.conn.commit()

    def approvals(self, run_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM approvals WHERE run_id=? ORDER BY approval_id", (run_id,))
        return [dict(row) for row in rows]

    # ------------------------------------------------------------ aggregates
    def summary(self) -> dict[str, Any]:
        row = self.conn.execute(
            "SELECT COUNT(*) AS runs, "
            "SUM(CASE WHEN state='COMPLETED' THEN 1 ELSE 0 END) AS completed, "
            "SUM(CASE WHEN state='FAILED' THEN 1 ELSE 0 END) AS failed, "
            "SUM(CASE WHEN state='AWAITING_APPROVAL' THEN 1 ELSE 0 END) AS awaiting, "
            "COALESCE(SUM(cost_cny),0) AS cost_cny, "
            "COALESCE(SUM(prompt_tokens+completion_tokens),0) AS tokens "
            "FROM runs"
        ).fetchone()
        tools = self.conn.execute(
            "SELECT COUNT(*) AS calls, COALESCE(AVG(duration_ms),0) AS avg_ms, "
            "SUM(CASE WHEN status='success' THEN 1 ELSE 0 END) AS success, "
            "SUM(CASE WHEN status NOT IN ('success') THEN 1 ELSE 0 END) AS problems "
            "FROM tool_calls"
        ).fetchone()
        states = self.conn.execute("SELECT state, COUNT(*) AS n FROM runs GROUP BY state").fetchall()
        return {"runs": dict(row), "tools": dict(tools), "states": {item["state"]: item["n"] for item in states}}

    def tool_stats(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT tool_name, COUNT(*) AS calls, COALESCE(AVG(duration_ms),0) AS avg_ms, "
            "SUM(CASE WHEN status='success' THEN 1 ELSE 0 END) AS success, "
            "MAX(created_at) AS last_seen FROM tool_calls GROUP BY tool_name ORDER BY calls DESC"
        )
        return [dict(row) for row in rows]

    def recent_events(self, limit: int = 200) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT event_id, run_id, kind, actor, payload_json, created_at FROM events ORDER BY event_id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["payload"] = json.loads(item.pop("payload_json"))
            result.append(item)
        return result

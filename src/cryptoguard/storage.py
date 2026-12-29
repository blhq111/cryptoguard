from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from .integrity import canonical_sha256, event_digest, genesis_hash
from .models import RunState, utc_now
from .security import redact

SCHEMA_VERSION = 6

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
    content_sha256 TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(run_id, name, version), FOREIGN KEY(run_id) REFERENCES runs(run_id)
);
CREATE TABLE IF NOT EXISTS events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
    trace_id TEXT NOT NULL, kind TEXT NOT NULL, actor TEXT NOT NULL,
    payload_json TEXT NOT NULL, created_at TEXT NOT NULL,
    prev_hash TEXT NOT NULL DEFAULT '', event_hash TEXT NOT NULL DEFAULT '',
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
CREATE TABLE IF NOT EXISTS trace_spans (
    span_id TEXT NOT NULL, run_id TEXT NOT NULL, parent_id TEXT,
    kind TEXT NOT NULL, name TEXT NOT NULL, actor TEXT NOT NULL,
    start_at TEXT NOT NULL, end_at TEXT NOT NULL, duration_ms REAL NOT NULL DEFAULT 0,
    cost_cny REAL NOT NULL DEFAULT 0, prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0, meta_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY(run_id, span_id), FOREIGN KEY(run_id) REFERENCES runs(run_id)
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
    3: [
        """CREATE TABLE IF NOT EXISTS kb_documents (
            doc_id TEXT PRIMARY KEY, title TEXT NOT NULL, source TEXT NOT NULL, kind TEXT NOT NULL,
            tags_json TEXT NOT NULL DEFAULT '[]', sha256 TEXT NOT NULL, chars INTEGER NOT NULL,
            chunk_count INTEGER NOT NULL DEFAULT 0, added_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active'
        )""",
        """CREATE TABLE IF NOT EXISTS kb_chunks (
            chunk_id TEXT PRIMARY KEY, doc_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
            text TEXT NOT NULL, chars INTEGER NOT NULL, created_at TEXT NOT NULL,
            FOREIGN KEY(doc_id) REFERENCES kb_documents(doc_id) ON DELETE CASCADE
        )""",
        "CREATE INDEX IF NOT EXISTS idx_kb_chunks_doc ON kb_chunks(doc_id)",
        """CREATE TABLE IF NOT EXISTS chat_sessions (
            session_id TEXT PRIMARY KEY, title TEXT NOT NULL, mode TEXT NOT NULL DEFAULT 'mixed',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS chat_messages (
            message_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL,
            citations_json TEXT NOT NULL DEFAULT '[]', meta_json TEXT NOT NULL DEFAULT '{}',
            feedback TEXT, created_at TEXT NOT NULL,
            FOREIGN KEY(session_id) REFERENCES chat_sessions(session_id) ON DELETE CASCADE
        )""",
        "CREATE INDEX IF NOT EXISTS idx_chat_messages_session ON chat_messages(session_id)",
        """CREATE TABLE IF NOT EXISTS memory_items (
            memory_id TEXT PRIMARY KEY, kind TEXT NOT NULL, text TEXT NOT NULL, source TEXT NOT NULL,
            confidence REAL NOT NULL DEFAULT 0.5, status TEXT NOT NULL DEFAULT 'inferred',
            created_at TEXT NOT NULL, last_used_at TEXT, use_count INTEGER NOT NULL DEFAULT 0
        )""",
        """CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS rsi_experiments (
            experiment_id TEXT PRIMARY KEY, created_at TEXT NOT NULL, params_json TEXT NOT NULL,
            metrics_json TEXT NOT NULL, baseline_json TEXT NOT NULL, decision TEXT NOT NULL,
            reason TEXT NOT NULL, case_count INTEGER NOT NULL, previous_params_json TEXT NOT NULL DEFAULT '{}'
        )""",
    ],
    4: [
        "ALTER TABLE rsi_experiments ADD COLUMN operators_json TEXT NOT NULL DEFAULT '[]'",
    ],
    5: [
        "ALTER TABLE events ADD COLUMN prev_hash TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE events ADD COLUMN event_hash TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE artifacts ADD COLUMN content_sha256 TEXT NOT NULL DEFAULT ''",
        "CREATE INDEX IF NOT EXISTS idx_events_run_chain ON events(run_id, event_id)",
    ],
    6: [
        """CREATE TABLE IF NOT EXISTS trace_spans (
            span_id TEXT NOT NULL, run_id TEXT NOT NULL, parent_id TEXT,
            kind TEXT NOT NULL, name TEXT NOT NULL, actor TEXT NOT NULL,
            start_at TEXT NOT NULL, end_at TEXT NOT NULL, duration_ms REAL NOT NULL DEFAULT 0,
            cost_cny REAL NOT NULL DEFAULT 0, prompt_tokens INTEGER NOT NULL DEFAULT 0,
            completion_tokens INTEGER NOT NULL DEFAULT 0, meta_json TEXT NOT NULL DEFAULT '{}',
            PRIMARY KEY(run_id, span_id), FOREIGN KEY(run_id) REFERENCES runs(run_id)
        )""",
        "CREATE INDEX IF NOT EXISTS idx_trace_spans_run ON trace_spans(run_id, parent_id)",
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
        # Backfill artifact digests on databases upgraded from v4. Event hashes
        # are intentionally NOT backfilled: old events cannot be retroactively
        # proven unmodified, so verify_run reports them as LEGACY_UNCHAINED.
        if version >= 5:
            for row in self.conn.execute("SELECT run_id,name,version,content_json FROM artifacts WHERE content_sha256=''"):
                digest = canonical_sha256(row["content_json"])
                self.conn.execute(
                    "UPDATE artifacts SET content_sha256=? WHERE run_id=? AND name=? AND version=?",
                    (digest, row["run_id"], row["name"], row["version"]),
                )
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
        content_json = json.dumps(redact(content), ensure_ascii=False)
        digest = canonical_sha256(content_json)
        self.conn.execute(
            "INSERT INTO artifacts(run_id,name,version,content_json,created_at,content_sha256) VALUES(?,?,?,?,?,?)",
            (run_id, name, version, content_json, utc_now(), digest),
        )
        self.conn.commit()
        # The digest travels inside the chained event, so the chain also detects
        # silent replacement of an artifact's content.
        self.event(run_id, trace_id, "artifact_saved", "orchestrator", {"name": name, "version": version, "sha256": digest})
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
        prev = self.conn.execute(
            "SELECT event_hash FROM events WHERE run_id=? ORDER BY event_id DESC LIMIT 1", (run_id,)
        ).fetchone()
        if prev is None:
            prev_hash = genesis_hash(run_id)
        elif not prev[0]:
            # Previous event predates the hash chain (schema v4): an empty
            # prev_hash explicitly marks "unknown legacy predecessor" instead
            # of pretending the chain starts at genesis.
            prev_hash = ""
        else:
            prev_hash = prev[0]
        payload_json = json.dumps(redact(payload), ensure_ascii=False)
        created_at = utc_now()
        digest = event_digest(prev_hash, run_id, trace_id, kind, actor, payload_json, created_at)
        self.conn.execute(
            "INSERT INTO events(run_id,trace_id,kind,actor,payload_json,created_at,prev_hash,event_hash) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (run_id, trace_id, kind, actor, payload_json, created_at, prev_hash, digest),
        )
        self.conn.commit()

    def raw_events(self, run_id: str) -> list[dict[str, Any]]:
        """Event rows with the exact stored payload_json string used for hashing."""
        return [dict(row) for row in self.conn.execute(
            "SELECT * FROM events WHERE run_id=? ORDER BY event_id", (run_id,)
        ).fetchall()]

    def raw_artifacts(self, run_id: str) -> list[dict[str, Any]]:
        """Artifact rows with their exact stored JSON and recorded SHA-256."""
        return [dict(row) for row in self.conn.execute(
            "SELECT run_id,name,version,content_json,created_at,content_sha256 "
            "FROM artifacts WHERE run_id=? ORDER BY name,version", (run_id,)
        ).fetchall()]

    def events(self, run_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM events WHERE run_id=? ORDER BY event_id", (run_id,)).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["payload"] = json.loads(item.pop("payload_json"))
            result.append(item)
        return result

    # ---------------------------------------------------------- trace spans
    def trace_spans(self, run_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM trace_spans WHERE run_id=? ORDER BY start_at, span_id", (run_id,)
        ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["meta"] = json.loads(item.pop("meta_json") or "{}")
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
        cached_tokens: int = 0,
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
                "cached_tokens": cached_tokens,
                "degraded": degraded, "latency_ms": round(latency_ms, 1),
            },
        )

    def model_usage(self, run_id: str) -> dict[str, Any]:
        """Aggregate metered usage from the event stream.

        Derived from ``model_call`` events rather than a new column: the events are
        already the audit record, and a second copy of the same numbers is a second
        thing that can disagree.
        """
        prompt = completion = cached = 0
        cost = 0.0
        calls = 0
        for payload in self.conn.execute(
            "SELECT payload_json FROM events WHERE run_id=? AND kind='model_call'", (run_id,)
        ):
            item = json.loads(payload[0] or "{}")
            prompt += int(item.get("prompt_tokens") or 0)
            completion += int(item.get("completion_tokens") or 0)
            cached += int(item.get("cached_tokens") or 0)
            cost += float(item.get("cost_cny") or 0.0)
            calls += 1
        from .model import cache_hit_rate

        return {
            "calls": calls,
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "cached_tokens": cached,
            "cache_hit_rate": cache_hit_rate(prompt, cached),
            "cost_cny": round(cost, 6),
        }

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

    # -------------------------------------------------------------- settings
    def setting(self, key: str, default: Any = None) -> Any:
        row = self.conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        if row is None:
            return default
        try:
            return json.loads(row[0])
        except json.JSONDecodeError:
            return row[0]

    def settings(self) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for row in self.conn.execute("SELECT key,value FROM settings"):
            try:
                result[row["key"]] = json.loads(row["value"])
            except json.JSONDecodeError:
                result[row["key"]] = row["value"]
        return result

    def set_setting(self, key: str, value: Any) -> None:
        self.conn.execute(
            "INSERT INTO settings(key,value,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, json.dumps(value, ensure_ascii=False), utc_now()),
        )
        self.conn.commit()

    def set_settings(self, mapping: dict[str, Any]) -> None:
        now = utc_now()
        self.conn.executemany(
            "INSERT INTO settings(key,value,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            [(key, json.dumps(value, ensure_ascii=False), now) for key, value in mapping.items()],
        )
        self.conn.commit()

    # --------------------------------------------------------- knowledge base
    def add_document(self, document: dict[str, Any], chunks: list[dict[str, Any]]) -> None:
        try:
            self.conn.execute(
                "INSERT INTO kb_documents(doc_id,title,source,kind,tags_json,sha256,chars,chunk_count,added_at,status) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    document["doc_id"], document["title"], document["source"], document["kind"],
                    json.dumps(document.get("tags", []), ensure_ascii=False), document["sha256"],
                    document["chars"], len(chunks), utc_now(), document.get("status", "active"),
                ),
            )
            self.conn.executemany(
                "INSERT INTO kb_chunks(chunk_id,doc_id,ordinal,text,chars,created_at) VALUES(?,?,?,?,?,?)",
                [(chunk["chunk_id"], chunk["doc_id"], chunk["ordinal"], chunk["text"], len(chunk["text"]), utc_now()) for chunk in chunks],
            )
            self.conn.commit()
        except sqlite3.IntegrityError:
            self.conn.rollback()
            raise

    def list_documents(self, limit: int = 200, query: str = "") -> list[dict[str, Any]]:
        if query:
            rows = self.conn.execute(
                "SELECT * FROM kb_documents WHERE status='active' AND (title LIKE ? OR source LIKE ? OR tags_json LIKE ?) "
                "ORDER BY added_at DESC LIMIT ?",
                (f"%{query}%", f"%{query}%", f"%{query}%", limit),
            )
        else:
            rows = self.conn.execute("SELECT * FROM kb_documents WHERE status='active' ORDER BY added_at DESC LIMIT ?", (limit,))
        result = []
        for row in rows:
            item = dict(row)
            item["tags"] = json.loads(item.pop("tags_json") or "[]")
            result.append(item)
        return result

    def document(self, doc_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM kb_documents WHERE doc_id=?", (doc_id,)).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["tags"] = json.loads(item.pop("tags_json") or "[]")
        return item

    def document_by_title(self, title: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM kb_documents WHERE title=? AND status='active' LIMIT 1", (title,)).fetchone()
        return None if row is None else dict(row)

    def delete_document(self, doc_id: str) -> None:
        self.conn.execute("DELETE FROM kb_documents WHERE doc_id=?", (doc_id,))
        self.conn.commit()

    def all_chunks(self, limit: int = 20000) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT c.chunk_id,c.doc_id,c.ordinal,c.text,d.title,d.source,d.kind,d.tags_json "
            "FROM kb_chunks c JOIN kb_documents d ON d.doc_id=c.doc_id "
            "WHERE d.status='active' ORDER BY c.doc_id, c.ordinal LIMIT ?",
            (limit,),
        )
        result = []
        for row in rows:
            item = dict(row)
            item["tags"] = json.loads(item.pop("tags_json") or "[]")
            result.append(item)
        return result

    def kb_stats(self) -> dict[str, Any]:
        row = self.conn.execute(
            "SELECT COUNT(*) AS documents, COALESCE(SUM(chars),0) AS chars FROM kb_documents WHERE status='active'"
        ).fetchone()
        chunks = self.conn.execute("SELECT COUNT(*) FROM kb_chunks").fetchone()[0]
        latest = self.conn.execute("SELECT MAX(added_at) FROM kb_documents").fetchone()[0]
        return {"documents": row["documents"], "chunks": chunks, "chars": row["chars"], "last_added": latest}

    # ------------------------------------------------------------------ chat
    def create_session(self, session_id: str, title: str, mode: str = "mixed") -> None:
        now = utc_now()
        self.conn.execute(
            "INSERT INTO chat_sessions(session_id,title,mode,created_at,updated_at) VALUES(?,?,?,?,?)",
            (session_id, title, mode, now, now),
        )
        self.conn.commit()

    def list_sessions(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT s.*, "
            "(SELECT COUNT(*) FROM chat_messages m WHERE m.session_id=s.session_id) AS message_count, "
            "(SELECT content FROM chat_messages m WHERE m.session_id=s.session_id AND m.role='user' "
            " ORDER BY m.created_at LIMIT 1) AS first_question "
            "FROM chat_sessions s ORDER BY s.updated_at DESC LIMIT ?",
            (limit,),
        )
        return [dict(row) for row in rows]

    def session(self, session_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM chat_sessions WHERE session_id=?", (session_id,)).fetchone()
        return None if row is None else dict(row)

    def touch_session(self, session_id: str, title: str | None = None) -> None:
        if title:
            self.conn.execute("UPDATE chat_sessions SET updated_at=?, title=? WHERE session_id=?", (utc_now(), title, session_id))
        else:
            self.conn.execute("UPDATE chat_sessions SET updated_at=? WHERE session_id=?", (utc_now(), session_id))
        self.conn.commit()

    def delete_session(self, session_id: str) -> None:
        self.conn.execute("DELETE FROM chat_sessions WHERE session_id=?", (session_id,))
        self.conn.commit()

    def add_message(
        self,
        message_id: str,
        session_id: str,
        role: str,
        content: str,
        citations: list[dict[str, Any]] | None = None,
        meta: dict[str, Any] | None = None,
    ) -> None:
        self.conn.execute(
            "INSERT INTO chat_messages(message_id,session_id,role,content,citations_json,meta_json,created_at) VALUES(?,?,?,?,?,?,?)",
            (
                message_id, session_id, role, content,
                json.dumps(redact(citations or []), ensure_ascii=False),
                json.dumps(redact(meta or {}), ensure_ascii=False),
                utc_now(),
            ),
        )
        self.conn.commit()

    def messages(self, session_id: str, limit: int = 200) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM chat_messages WHERE session_id=? ORDER BY created_at, message_id LIMIT ?",
            (session_id, limit),
        )
        result = []
        for row in rows:
            item = dict(row)
            item["citations"] = json.loads(item.pop("citations_json") or "[]")
            item["meta"] = json.loads(item.pop("meta_json") or "{}")
            result.append(item)
        return result

    def set_feedback(self, message_id: str, signal: str | None) -> bool:
        cursor = self.conn.execute("UPDATE chat_messages SET feedback=? WHERE message_id=?", (signal, message_id))
        self.conn.commit()
        return cursor.rowcount > 0

    def chat_counts(self) -> dict[str, Any]:
        sessions = self.conn.execute("SELECT COUNT(*) FROM chat_sessions").fetchone()[0]
        messages = self.conn.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0]
        positive = self.conn.execute("SELECT COUNT(*) FROM chat_messages WHERE feedback='up'").fetchone()[0]
        negative = self.conn.execute("SELECT COUNT(*) FROM chat_messages WHERE feedback='down'").fetchone()[0]
        return {"sessions": sessions, "messages": messages, "feedback_up": positive, "feedback_down": negative}

    # ---------------------------------------------------------------- memory
    def add_memory(self, memory_id: str, kind: str, text: str, source: str, confidence: float, status: str = "inferred") -> None:
        self.conn.execute(
            "INSERT INTO memory_items(memory_id,kind,text,source,confidence,status,created_at) VALUES(?,?,?,?,?,?,?)",
            (memory_id, kind, redact(text), source, float(confidence), status, utc_now()),
        )
        self.conn.commit()

    def list_memory(self, status: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        if status:
            rows = self.conn.execute("SELECT * FROM memory_items WHERE status=? ORDER BY created_at DESC LIMIT ?", (status, limit))
        else:
            rows = self.conn.execute("SELECT * FROM memory_items ORDER BY created_at DESC LIMIT ?", (limit,))
        return [dict(row) for row in rows]

    def delete_memory(self, memory_id: str) -> None:
        self.conn.execute("DELETE FROM memory_items WHERE memory_id=?", (memory_id,))
        self.conn.commit()

    def update_memory_status(self, memory_id: str, status: str) -> bool:
        cursor = self.conn.execute("UPDATE memory_items SET status=? WHERE memory_id=?", (status, memory_id))
        self.conn.commit()
        return cursor.rowcount > 0

    def touch_memory(self, memory_ids: list[str]) -> None:
        if not memory_ids:
            return
        now = utc_now()
        self.conn.executemany(
            "UPDATE memory_items SET last_used_at=?, use_count=use_count+1 WHERE memory_id=?",
            [(now, memory_id) for memory_id in memory_ids],
        )
        self.conn.commit()

    # ------------------------------------------------------------------- rsi
    def add_experiment(self, experiment: dict[str, Any]) -> None:
        self.conn.execute(
            "INSERT INTO rsi_experiments(experiment_id,created_at,params_json,metrics_json,baseline_json,decision,reason,case_count,previous_params_json,operators_json) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                experiment["experiment_id"], utc_now(),
                json.dumps(experiment["params"], ensure_ascii=False),
                json.dumps(experiment["metrics"], ensure_ascii=False),
                json.dumps(experiment["baseline"], ensure_ascii=False),
                experiment["decision"], experiment["reason"], experiment["case_count"],
                json.dumps(experiment.get("previous_params", {}), ensure_ascii=False),
                json.dumps(experiment.get("operators", []), ensure_ascii=False),
            ),
        )
        self.conn.commit()

    def list_experiments(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM rsi_experiments ORDER BY created_at DESC LIMIT ?", (limit,))
        result = []
        for row in rows:
            item = dict(row)
            item["params"] = json.loads(item.pop("params_json"))
            item["metrics"] = json.loads(item.pop("metrics_json"))
            item["baseline"] = json.loads(item.pop("baseline_json"))
            item["previous_params"] = json.loads(item.pop("previous_params_json") or "{}")
            item["operators"] = json.loads(item.pop("operators_json") or "[]")
            result.append(item)
        return result

    def experiment(self, experiment_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM rsi_experiments WHERE experiment_id=?", (experiment_id,)).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["params"] = json.loads(item.pop("params_json"))
        item["metrics"] = json.loads(item.pop("metrics_json"))
        item["baseline"] = json.loads(item.pop("baseline_json"))
        item["previous_params"] = json.loads(item.pop("previous_params_json") or "{}")
        item["operators"] = json.loads(item.pop("operators_json") or "[]")
        return item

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

"""Five-level span tree (run → stage → agent → tool/model) from audit data.

Design contract (docs/19-trace-hierarchy.md):
  * Spans are derived deterministically from existing immutable audit records
    (``events``, ``tool_calls``, ``runs``) — no new instrumentation is required
    at every call site, and the tree cannot disagree with the audit trail.
  * Cost and token totals roll up bottom-up from ``model_call`` events; the
    sum is cross-checked against ``runs.cost_cny`` so coverage is explicit
    rather than assumed.
  * ``cryptoguard trace <run_id>`` rebuilds the persisted ``trace_spans`` rows
    for that run (idempotent) and prints both a machine-readable tree and a
    human-readable indented view.
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any


def _ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _ms(start: datetime | None, end: datetime | None) -> float:
    if start is None or end is None:
        return 0.0
    return round(max(0.0, (end - start).total_seconds() * 1000.0), 3)


def _span(
    span_id: str,
    parent_id: str | None,
    kind: str,
    name: str,
    actor: str,
    start_at: str,
    end_at: str,
    **extra: Any,
) -> dict[str, Any]:
    return {
        "span_id": span_id,
        "parent_id": parent_id,
        "kind": kind,
        "name": name,
        "actor": actor,
        "start_at": start_at,
        "end_at": end_at,
        "duration_ms": _ms(_ts(start_at), _ts(end_at)),
        "cost_cny": 0.0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "meta": extra,
    }


def build_spans(repository: Any, run_id: str) -> dict[str, Any]:
    """Derive the span tree and cost coverage for one run (read-only)."""
    run = repository.get_run(run_id)
    events = repository.events(run_id)
    tools = repository.tool_calls(run_id)
    if not events:
        return {
            "ok": True,
            "run_id": run_id,
            "state": run["state"],
            "spans": [],
            "tree": None,
            "lines": ["(no events)"],
            "cost_coverage": 1.0,
            "cost_coverage_ok": True,
            "model_call_coverage": 1.0,
            "metered_cost_cny": 0.0,
            "run_cost_cny": round(float(run.get("cost_cny") or 0.0), 6),
            "unattributed_cost_cny": 0.0,
        }

    first_at = events[0]["created_at"]
    last_at = events[-1]["created_at"]

    # Stage boundaries come from state_transition events, ordered by event_id.
    transitions = [e for e in events if e["kind"] == "state_transition"]
    stage_windows: list[dict[str, Any]] = []
    for index, event in enumerate(transitions):
        start = event["created_at"]
        end = transitions[index + 1]["created_at"] if index + 1 < len(transitions) else last_at
        stage_windows.append({
            "name": (event.get("payload") or {}).get("to") or event["kind"],
            "start_at": start,
            "end_at": end,
            "start_ts": _ts(start),
            "end_ts": _ts(end),
        })

    def find_stamp(timestamp: str) -> str | None:
        point = _ts(timestamp)
        if point is None:
            return None
        for window in stage_windows:
            if window["start_ts"] <= point and (window["end_ts"] is None or point < window["end_ts"]):
                return window["name"]
        if stage_windows and point >= stage_windows[-1]["end_ts"]:
            return stage_windows[-1]["name"]
        return None

    spans: list[dict[str, Any]] = [_span("run", None, "run", run["state"], "orchestrator", first_at, last_at)]
    for index, window in enumerate(stage_windows, start=1):
        spans.append(_span(
            f"stage:{index}", "run", "stage", window["name"], "orchestrator",
            window["start_at"], window["end_at"],
        ))

    # Collect leaf spans (model calls + tool calls) with their stage and actor.
    leaves: list[dict[str, Any]] = []
    for event in events:
        if event["kind"] != "model_call":
            continue
        payload = event.get("payload") or {}
        start = event["created_at"]
        latency_ms = float(payload.get("latency_ms") or 0.0)
        end_ts = (_ts(start) or datetime.min)
        from datetime import timedelta
        end = (end_ts + timedelta(milliseconds=latency_ms)).isoformat() if latency_ms > 0 else start
        leaves.append({
            "stage": find_stamp(start),
            "kind": "model",
            "name": f"{payload.get('provider', 'unknown')}:{payload.get('model', 'unknown')}",
            "actor": event["actor"],
            "start_at": start,
            "end_at": end,
            "cost_cny": round(float(payload.get("cost_cny") or 0.0), 6),
            "prompt_tokens": int(payload.get("prompt_tokens") or 0),
            "completion_tokens": int(payload.get("completion_tokens") or 0),
            "meta": {
                "event_id": event["event_id"],
                "degraded": bool(payload.get("degraded")),
                "cached_tokens": int(payload.get("cached_tokens") or 0),
            },
        })
    for call in tools:
        start = call["created_at"]
        latency_ms = float(call.get("duration_ms") or 0.0)
        from datetime import timedelta
        end = ((_ts(start) or datetime.min) + timedelta(milliseconds=latency_ms)).isoformat()
        leaves.append({
            "stage": find_stamp(start),
            "kind": "tool",
            "name": call["tool_name"],
            "actor": call["agent"],
            "start_at": start,
            "end_at": end,
            "cost_cny": 0.0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "meta": {"call_id": call["call_id"], "status": call["status"], "error": call.get("error")},
        })

    stage_by_name = {window["name"]: f"stage:{index}" for index, window in enumerate(stage_windows, start=1)}
    agent_spans: dict[tuple[str, str, str], dict[str, Any]] = {}
    leaf_counter = 0
    for leaf in leaves:
        stage_span_id = stage_by_name.get(leaf["stage"], "run")
        key = (stage_span_id, leaf["actor"])
        if key not in agent_spans:
            agent_spans[key] = _span(
                f"agent:{len(agent_spans) + 1}", stage_span_id, "agent",
                leaf["actor"], leaf["actor"], leaf["start_at"], leaf["end_at"],
            )
        agent = agent_spans[key]
        if leaf["start_at"] < agent["start_at"]:
            agent["start_at"] = leaf["start_at"]
        if leaf["end_at"] > agent["end_at"]:
            agent["end_at"] = leaf["end_at"]

        leaf_counter += 1
        leaf_id = f"{leaf['kind']}:{leaf_counter}"
        span = _span(leaf_id, agent["span_id"], leaf["kind"], leaf["name"], leaf["actor"],
                     leaf["start_at"], leaf["end_at"], **leaf["meta"])
        span["cost_cny"] = leaf["cost_cny"]
        span["prompt_tokens"] = leaf["prompt_tokens"]
        span["completion_tokens"] = leaf["completion_tokens"]
        spans.append(span)

    for agent in agent_spans.values():
        agent["duration_ms"] = _ms(_ts(agent["start_at"]), _ts(agent["end_at"]))
    spans.extend(agent_spans.values())

    # Roll up cost/tokens bottom-up by tree depth (not by span_id length, which
    # processes "agent:1" before its shorter "model:1" child and loses the cost).
    by_id = {span["span_id"]: span for span in spans}

    def depth(span: dict[str, Any]) -> int:
        level = 0
        cursor = span
        while cursor["parent_id"] in by_id:
            level += 1
            cursor = by_id[cursor["parent_id"]]
        return level

    for span in sorted(spans, key=depth, reverse=True):
        parent = by_id.get(span["parent_id"])
        if parent is not None:
            parent["cost_cny"] = round(parent["cost_cny"] + span["cost_cny"], 6)
            parent["prompt_tokens"] += span["prompt_tokens"]
            parent["completion_tokens"] += span["completion_tokens"]

    root = by_id["run"]
    metered_cost = round(root["cost_cny"], 6)
    run_cost = round(float(run.get("cost_cny") or 0.0), 6)
    unattributed = round(run_cost - metered_cost, 6)
    model_events = [e for e in events if e["kind"] == "model_call"]
    model_calls = int(run.get("model_calls") or 0)
    coverage_ok = abs(unattributed) <= max(1e-6, 1e-6 * len(model_events))
    coverage = 1.0 if run_cost == 0 and metered_cost == 0 else (metered_cost / run_cost if run_cost else 0.0)

    return {
        "ok": True,
        "run_id": run_id,
        "state": run["state"],
        "spans": spans,
        "tree": _render_tree(by_id),
        "lines": _render_lines(by_id),
        "cost_coverage": round(coverage, 6),
        "cost_coverage_ok": coverage_ok,
        "model_call_coverage": round(len(model_events) / model_calls, 6) if model_calls else 1.0,
        "metered_cost_cny": metered_cost,
        "run_cost_cny": run_cost,
        "unattributed_cost_cny": unattributed,
        "span_counts": {
            "total": len(spans),
            "stage": sum(1 for s in spans if s["kind"] == "stage"),
            "agent": sum(1 for s in spans if s["kind"] == "agent"),
            "model": sum(1 for s in spans if s["kind"] == "model"),
            "tool": sum(1 for s in spans if s["kind"] == "tool"),
        },
    }


def _children(by_id: dict[str, dict[str, Any]], parent_id: str) -> list[dict[str, Any]]:
    return sorted(
        (s for s in by_id.values() if s["parent_id"] == parent_id),
        key=lambda s: (s["start_at"], s["span_id"]),
    )


def _render_tree(by_id: dict[str, dict[str, Any]], parent_id: str | None = None) -> dict[str, Any] | None:
    node = by_id.get(parent_id) if parent_id else by_id.get("run")
    if node is None:
        return None
    return {
        "span_id": node["span_id"],
        "kind": node["kind"],
        "name": node["name"],
        "actor": node["actor"],
        "duration_ms": node["duration_ms"],
        "cost_cny": node["cost_cny"],
        "prompt_tokens": node["prompt_tokens"],
        "completion_tokens": node["completion_tokens"],
        "children": [_render_tree(by_id, child["span_id"]) for child in _children(by_id, node["span_id"])],
    }


def _render_lines(by_id: dict[str, dict[str, Any]], parent_id: str | None = None, depth: int = 0) -> list[str]:
    node = by_id.get(parent_id) if parent_id else by_id.get("run")
    if node is None:
        return []
    line = (
        "  " * depth + f"[{node['kind']}] {node['name']} ({node['actor']}) "
        f"duration={node['duration_ms']}ms cost={node['cost_cny']:.6f}CNY "
        f"tokens={node['prompt_tokens']}/{node['completion_tokens']}"
    )
    return [line] + [
        item for child in _children(by_id, node["span_id"])
        for item in _render_lines(by_id, child["span_id"], depth + 1)
    ]


def persist_spans(repository: Any, run_id: str, spans: list[dict[str, Any]]) -> int:
    """Persist parent-child relationships in SQLite (idempotent per run)."""
    repository.conn.execute("DELETE FROM trace_spans WHERE run_id=?", (run_id,))
    repository.conn.executemany(
        "INSERT INTO trace_spans(span_id,run_id,parent_id,kind,name,actor,start_at,end_at,"
        "duration_ms,cost_cny,prompt_tokens,completion_tokens,meta_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            (
                span["span_id"], run_id, span["parent_id"], span["kind"], span["name"],
                span["actor"], span["start_at"], span["end_at"], span["duration_ms"],
                span["cost_cny"], span["prompt_tokens"], span["completion_tokens"],
                json.dumps(span["meta"], ensure_ascii=False),
            )
            for span in spans
        ],
    )
    repository.conn.commit()
    return len(spans)


def trace_run(repository: Any, run_id: str) -> dict[str, Any]:
    """Build, persist and return the trace verdict for one run."""
    from .integrity import verify_run

    result = build_spans(repository, run_id)
    result["persisted_spans"] = persist_spans(repository, run_id, result["spans"])
    verdict = verify_run(repository, run_id)
    result["integrity"] = {"status": verdict["status"], "ok": verdict["ok"]}
    return result

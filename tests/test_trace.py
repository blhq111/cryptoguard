"""Tests for five-level trace spans and cost coverage (I3-2)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from cryptoguard.integrity import verify_run
from cryptoguard.model import MockModel
from cryptoguard.models import Budget, RunConfig
from cryptoguard.orchestrator import Orchestrator
from cryptoguard.storage import Repository
from cryptoguard.trace import build_spans, trace_run

ROOT = Path(__file__).resolve().parents[1]
AURORA = str(ROOT / "examples" / "aurora_fixture.json")


class TraceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cg-trace-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.db_path = str(self.tmp / "state.db")
        self.repo = Repository(self.db_path)
        self.addCleanup(self.repo.close)
        self.orchestrator = Orchestrator(self.repo)

    def config(self, **kwargs):
        values = dict(goal="Trace test on fictional AuroraDAO", fixture_path=AURORA,
                      report_dir=str(self.tmp / "reports"), auto_approve=True)
        values.update(kwargs)
        return RunConfig(**values)

    def completed_run(self, **kwargs):
        run_id = self.orchestrator.create(self.config(**kwargs))
        result = self.orchestrator.resume(run_id)
        self.assertEqual(result["state"], "COMPLETED")
        return run_id

    # --------------------------------------------------------------- structure
    def test_span_hierarchy_has_five_levels(self):
        run_id = self.completed_run()
        result = trace_run(self.repo, run_id)
        spans = result["spans"]
        kinds = {span["kind"] for span in spans}
        self.assertEqual(kinds, {"run", "stage", "agent", "model", "tool"})
        by_id = {span["span_id"]: span for span in spans}
        self.assertEqual(by_id["run"]["parent_id"], None)
        for span in spans:
            if span["parent_id"] is not None:
                self.assertIn(span["parent_id"], by_id)
        # Every non-root span traces back to run without cycles.
        for span in spans:
            seen = {span["span_id"]}
            cursor = span
            while cursor["parent_id"] is not None:
                self.assertNotIn(cursor["parent_id"], seen)
                seen.add(cursor["parent_id"])
                cursor = by_id[cursor["parent_id"]]
            self.assertEqual(cursor["span_id"], "run")
        self.assertEqual(result["tree"]["span_id"], "run")
        self.assertTrue(result["lines"][0].startswith("[run]"))

    def test_cost_coverage_is_complete(self):
        run_id = self.completed_run()
        result = trace_run(self.repo, run_id)
        self.assertTrue(result["cost_coverage_ok"])
        self.assertEqual(result["cost_coverage"], 1.0)
        self.assertEqual(result["model_call_coverage"], 1.0)
        self.assertEqual(result["unattributed_cost_cny"], 0.0)
        self.assertEqual(result["metered_cost_cny"], result["run_cost_cny"])

    def test_priced_model_cost_rolls_up(self):
        class PricedMock(MockModel):
            def __init__(self):
                super().__init__(estimated_cost_cny=0.6)

        orchestrator = Orchestrator(self.repo, PricedMock())
        run_id = orchestrator.create(self.config(budget=Budget(max_cost_cny=4.0)))
        orchestrator.resume(run_id)
        result = trace_run(self.repo, run_id)
        self.assertTrue(result["cost_coverage_ok"])
        # PricedMock charges 0.6 CNY per model call; 5 calls → 3.0 CNY.
        self.assertAlmostEqual(result["metered_cost_cny"], 3.0)
        self.assertAlmostEqual(result["run_cost_cny"], 3.0)
        self.assertEqual(result["tree"]["cost_cny"], 3.0)

    def test_tool_spans_match_tool_calls(self):
        run_id = self.completed_run()
        result = trace_run(self.repo, run_id)
        calls = self.repo.tool_calls(run_id)
        tool_spans = [s for s in result["spans"] if s["kind"] == "tool"]
        self.assertEqual(len(tool_spans), len(calls))
        self.assertEqual({s["meta"]["call_id"] for s in tool_spans}, {c["call_id"] for c in calls})
        self.assertEqual({s["name"] for s in tool_spans}, {c["tool_name"] for c in calls})
        self.assertAlmostEqual(sum(s["duration_ms"] for s in tool_spans),
                               sum(c["duration_ms"] for c in calls), places=2)

    def test_model_spans_match_model_calls(self):
        run_id = self.completed_run()
        result = trace_run(self.repo, run_id)
        model_events = [e for e in self.repo.events(run_id) if e["kind"] == "model_call"]
        model_spans = [s for s in result["spans"] if s["kind"] == "model"]
        self.assertEqual(len(model_spans), len(model_events))
        self.assertEqual({s["meta"]["event_id"] for s in model_spans}, {e["event_id"] for e in model_events})
        self.assertTrue(all(s["actor"] == e["actor"] for s, e in zip(model_spans, model_events)))

    def test_retry_status_is_visible_in_span(self):
        run_id = self.completed_run(fail_tool_once="market_data")
        result = trace_run(self.repo, run_id)
        statuses = [s["meta"].get("status") for s in result["spans"] if s["kind"] == "tool"]
        self.assertIn("retryable_error", statuses)

    def test_narrow_plan_has_fewer_stage_spans(self):
        full = trace_run(self.repo, self.completed_run())
        narrow = trace_run(self.repo, self.completed_run(plan_steps=("collect", "evaluation", "reporting")))
        self.assertLess(narrow["span_counts"]["stage"], full["span_counts"]["stage"])

    # ------------------------------------------------------------- persistence
    def test_trace_is_idempotent_and_preserves_integrity(self):
        run_id = self.completed_run()
        first = trace_run(self.repo, run_id)
        second = trace_run(self.repo, run_id)
        self.assertEqual(first["persisted_spans"], second["persisted_spans"])
        rows = self.repo.trace_spans(run_id)
        self.assertEqual(len(rows), first["persisted_spans"])
        self.assertEqual(rows[0]["meta"], first["spans"][0]["meta"])
        # Building/persisting spans must not break the event hash chain.
        self.assertEqual(verify_run(self.repo, run_id)["status"], "OK")

    def test_empty_run_returns_empty_tree(self):
        # A run row with no events (e.g. an imported/legacy record) must not
        # fabricate spans.
        run_id = "run_no_events"
        self.repo.conn.execute(
            "INSERT INTO runs(run_id,state,goal,config_json,context_json,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (run_id, "CREATED", "empty", "{}", "{}", "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"),
        )
        self.repo.conn.commit()
        result = build_spans(self.repo, run_id)
        self.assertEqual(result["spans"], [])
        self.assertIsNone(result["tree"])
        self.assertEqual(result["lines"], ["(no events)"])

        awaiting = self.orchestrator.create(self.config(auto_approve=False))
        pending = build_spans(self.repo, awaiting)
        self.assertEqual(pending["span_counts"]["tool"], 0)

    def test_unknown_run_raises_key_error(self):
        with self.assertRaises(KeyError):
            build_spans(self.repo, "run_unknown")

    def test_no_hidden_reasoning_text_in_spans(self):
        run_id = self.completed_run()
        result = trace_run(self.repo, run_id)
        dumped = json.dumps(result["spans"], ensure_ascii=False)
        for forbidden in ("reasoning", "chain_of_thought", "hidden_thought"):
            self.assertNotIn(forbidden, dumped)

    # --------------------------------------------------------------------- CLI
    def test_cli_trace_outputs_tree_and_exit_code(self):
        run_id = self.completed_run()
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}

        def invoke(target):
            proc = subprocess.run(
                [sys.executable, "-m", "cryptoguard", "trace", target, "--db", self.db_path],
                cwd=ROOT, env=env, capture_output=True, text=True, timeout=60,
            )
            return proc.returncode, json.loads(proc.stdout or proc.stderr)

        code, data = invoke(run_id)
        self.assertEqual(code, 0)
        self.assertEqual(data["run_id"], run_id)
        self.assertTrue(data["cost_coverage_ok"])
        self.assertTrue(any("duration=" in line and "cost=" in line for line in data["lines"]))
        code, data = invoke("run_unknown")
        self.assertEqual(code, 1)
        self.assertIn("Unknown run", data["error"])


if __name__ == "__main__":
    unittest.main()

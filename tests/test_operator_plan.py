"""Operator-declared plans: narrow workflows that are still real programs.

A narrow plan is not a shortcut around the acceptance gate. It must pass the
same stage-table validation, and it must not pay for a planning round it does
not need. These tests lock both properties.
"""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from cryptoguard.errors import ValidationError
from cryptoguard.models import RunConfig
from cryptoguard.orchestrator import Orchestrator
from cryptoguard.storage import Repository

ROOT = Path(__file__).resolve().parents[1]
AURORA = str(ROOT / "examples" / "aurora_fixture.json")


class OperatorPlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cg-plan-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = Repository(str(self.tmp / "plan.db"))
        self.addCleanup(self.repo.close)
        self.orchestrator = Orchestrator(self.repo)

    def config(self, steps):
        return RunConfig(goal="Narrow risk-only question", fixture_path=AURORA,
                         report_dir=str(self.tmp / "reports"), auto_approve=True,
                         plan_steps=tuple(steps))

    def test_valid_narrow_plan_completes_without_a_planning_call(self):
        run_id = self.orchestrator.create(self.config(("collect", "evaluation", "reporting")))
        result = self.orchestrator.resume(run_id)
        self.assertEqual(result["state"], "COMPLETED")
        # No planner round: an operator-declared program is deterministic.
        self.assertEqual(self.repo.get_run(run_id)["model_calls"], 0)
        artifacts = self.repo.artifacts(run_id)
        self.assertEqual(artifacts["plan"]["plan_meta"]["source"], "operator_declared")
        self.assertEqual(artifacts["plan"]["steps"], ["collect", "evaluation", "reporting"])
        self.assertTrue(artifacts["evaluation"]["passed"])
        # Skipped checks are declared, never silently counted as passed.
        self.assertGreater(len(artifacts["evaluation"]["not_applicable"]), 0)

    def test_missing_dependency_is_rejected_before_approval(self):
        with self.assertRaises(ValidationError):
            self.orchestrator.create(self.config(("strategy", "evaluation", "reporting")))

    def test_unknown_stage_is_rejected(self):
        with self.assertRaises(ValidationError):
            self.orchestrator.create(self.config(("collect", "teleport", "evaluation", "reporting")))

    def test_mandatory_stage_cannot_be_dropped(self):
        with self.assertRaises(ValidationError):
            self.orchestrator.create(self.config(("collect", "evaluation")))

    def test_historical_config_without_plan_steps_still_runs(self):
        """A stored config predating this field must remain resumable."""
        config = RunConfig(goal="Legacy", fixture_path=AURORA,
                           report_dir=str(self.tmp / "reports"), auto_approve=True)
        run_id = self.orchestrator.create(config)
        result = self.orchestrator.resume(run_id)
        self.assertEqual(result["state"], "COMPLETED")
        self.assertEqual(self.repo.artifacts(run_id)["plan"]["plan_meta"]["source"], "model")

    def test_config_loader_tolerates_a_stored_config_without_new_fields(self):
        raw = {"goal": "g", "fixture_path": AURORA, "report_dir": "r",
               "budget": {"max_steps": 20, "max_tool_calls": 40}}
        config = Orchestrator._config(raw)
        self.assertFalse(config.agent_loop)
        self.assertEqual(config.plan_steps, ())
        self.assertEqual(config.budget.max_steps, 20)


if __name__ == "__main__":
    unittest.main()

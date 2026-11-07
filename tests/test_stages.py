"""Plan-driven execution: the approved plan must equal the executed plan.

The regression these tests lock: ``plan["steps"]`` used to be written, rendered in
the report and approved by a human, then ignored by a hardcoded if/elif chain.
Every goal ran all seven stages regardless of what was approved.
"""

import shutil
import tempfile
import unittest
from pathlib import Path

from cryptoguard.errors import InvalidTransition, ValidationError
from cryptoguard.model import MockModel, ModelReply
from cryptoguard.models import Budget, RunConfig, RunState
from cryptoguard.orchestrator import Orchestrator, can_transition
from cryptoguard.stages import (
    DEFAULT_PLAN,
    MANDATORY,
    gated_artifacts,
    normalise,
    planned_states,
    validate,
)
from cryptoguard.storage import Repository

ROOT = Path(__file__).resolve().parents[1]
AURORA = str(ROOT / "examples" / "aurora_fixture.json")


class ScriptedModel(MockModel):
    """Returns a fixed plan, then falls back to MockModel for every other role.

    ``plans`` is consumed one entry per orchestrator call, which is how a repair
    attempt becomes observable.
    """

    def __init__(self, plans):
        super().__init__()
        self.plans = list(plans)
        self.calls = []

    def complete_json(self, role, instruction, payload, schema_hint=None):
        self.calls.append(role)
        if role == "orchestrator" and self.plans:
            plan = self.plans.pop(0)
            return ModelReply(data=plan, provider="scripted", model="scripted")
        return super().complete_json(role, instruction, payload, schema_hint)


class PlanValidationTests(unittest.TestCase):
    def test_unknown_stage_is_rejected(self):
        _, problems = validate(["collect", "report"])
        self.assertTrue(any("未知阶段" in p for p in problems))

    def test_missing_dependency_is_rejected(self):
        _, problems = validate(["collect", "risk_review", "strategy", "evaluation", "reporting"])
        # strategy requires risk_review (present) but red_team is not required by it,
        # so this plan is legal. Removing risk_review must break it.
        self.assertEqual(problems, [])
        _, broken = validate(["collect", "strategy", "evaluation", "reporting"])
        self.assertTrue(any("risk_review" in p for p in broken))

    def test_mandatory_stages_cannot_be_dropped(self):
        _, problems = validate(["collect", "due_diligence", "risk_review"])
        joined = " ".join(problems)
        for stage in MANDATORY:
            if stage not in ("collect",):
                self.assertIn(stage, joined)

    def test_order_is_canonical_regardless_of_input_order(self):
        plan, problems = validate(["reporting", "collect", "evaluation"])
        self.assertEqual(problems, [])
        self.assertEqual(plan, ["collect", "evaluation", "reporting"])

    def test_duplicates_collapse(self):
        self.assertEqual(normalise(["collect", "collect", "evaluation", "reporting"]),
                         ["collect", "evaluation", "reporting"])

    def test_empty_plan_means_default(self):
        self.assertEqual(normalise(None), list(DEFAULT_PLAN))

    def test_gate_does_not_require_its_own_output(self):
        artifacts = gated_artifacts(list(DEFAULT_PLAN))
        self.assertNotIn("evaluation", artifacts)
        self.assertNotIn("final_report", artifacts)
        self.assertIn("market_data", artifacts)


class TransitionTests(unittest.TestCase):
    def test_forward_skip_is_allowed(self):
        self.assertTrue(can_transition(RunState.COLLECTING, RunState.RISK_REVIEW))

    def test_backwards_is_forbidden(self):
        self.assertFalse(can_transition(RunState.STRATEGY, RunState.COLLECTING))

    def test_terminal_states_are_final(self):
        self.assertFalse(can_transition(RunState.COMPLETED, RunState.REPORTING))
        self.assertFalse(can_transition(RunState.FAILED, RunState.COLLECTING))

    def test_any_open_state_can_fail_or_cancel(self):
        self.assertTrue(can_transition(RunState.RISK_REVIEW, RunState.FAILED))
        self.assertTrue(can_transition(RunState.PLANNED, RunState.CANCELLED))


class PlanDrivenExecutionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cg-plan-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = Repository(str(self.tmp / "state.db"))
        self.addCleanup(self.repo.close)

    def config(self, **kwargs):
        values = dict(goal="测试计划驱动", fixture_path=AURORA,
                      report_dir=str(self.tmp / "reports"), auto_approve=True)
        values.update(kwargs)
        return RunConfig(**values)

    def run_with(self, plans):
        model = ScriptedModel(plans)
        orchestrator = Orchestrator(self.repo, model)
        run_id = orchestrator.create(self.config())
        result = orchestrator.resume(run_id)
        return run_id, result, model

    def test_narrow_plan_skips_stages_and_still_completes(self):
        """A risk-only memo is a legitimate plan: no strategy, no red team."""
        narrow = ["collect", "due_diligence", "risk_review", "evaluation", "reporting"]
        run_id, result, model = self.run_with([{"objective": "x", "steps": narrow}])
        self.assertEqual(result["state"], RunState.COMPLETED.value)
        artifacts = self.repo.artifacts(run_id)
        self.assertNotIn("strategy", artifacts)
        self.assertNotIn("red_team", artifacts)
        self.assertIn("risk_review", artifacts)
        # Skipped-stage checks are reported as not applicable, not as passed.
        evaluation = artifacts["evaluation"]
        self.assertTrue(evaluation["passed"], evaluation["failed_checks"])
        self.assertIn("backtest_reproducible", evaluation["not_applicable"])
        self.assertIn("no_lookahead", evaluation["not_applicable"])
        self.assertEqual(evaluation["plan"], narrow)

    def test_default_plan_still_runs_everything(self):
        run_id, result, _ = self.run_with([{"objective": "x", "steps": list(DEFAULT_PLAN)}])
        self.assertEqual(result["state"], RunState.COMPLETED.value)
        artifacts = self.repo.artifacts(run_id)
        for name in ("due_diligence", "risk_review", "strategy", "red_team"):
            self.assertIn(name, artifacts)
        self.assertEqual(artifacts["evaluation"]["not_applicable"], [])

    def test_invalid_plan_is_repaired_in_one_attempt(self):
        bad = {"objective": "x", "steps": ["collect", "report"]}
        good = {"objective": "x", "steps": list(DEFAULT_PLAN)}
        run_id, result, model = self.run_with([bad, good])
        self.assertEqual(result["state"], RunState.COMPLETED.value)
        plan = self.repo.artifact(run_id, "plan")
        self.assertEqual(plan["plan_meta"]["source"], "model_repaired")
        self.assertTrue(plan["plan_meta"]["problems"])
        self.assertEqual(model.calls.count("orchestrator"), 2, "exactly one repair attempt")

    def test_unrepairable_plan_falls_back_and_says_so(self):
        bad = {"objective": "x", "steps": ["collect", "nonsense"]}
        run_id, result, model = self.run_with([bad, bad])
        self.assertEqual(result["state"], RunState.COMPLETED.value)
        plan = self.repo.artifact(run_id, "plan")
        self.assertEqual(plan["plan_meta"]["source"], "default_after_invalid_plan")
        self.assertTrue(plan["plan_meta"]["degraded"])
        self.assertEqual(plan["steps"], list(DEFAULT_PLAN))
        kinds = {event["kind"] for event in self.repo.events(run_id)}
        self.assertIn("plan_validated", kinds)

    def test_executed_plan_matches_approved_plan(self):
        narrow = ["collect", "risk_review", "evaluation", "reporting"]
        run_id, result, _ = self.run_with([{"objective": "x", "steps": narrow}])
        self.assertEqual(result["state"], RunState.COMPLETED.value)
        context = self.repo.get_run(run_id)["context"]
        self.assertEqual(context["executed_stages"], ["collect", "risk_review", "evaluation", "reporting"])
        self.assertTrue(self.repo.artifact(run_id, "evaluation")["checks"]["plan_matches_execution"])

    def test_state_outside_plan_is_refused(self):
        """A run resumed into a state the plan never contained must fail loudly."""
        from cryptoguard.orchestrator import Orchestrator as O

        with self.assertRaises(InvalidTransition):
            O._next_state(RunState.STRATEGY, planned_states(["collect", "evaluation", "reporting"]))


if __name__ == "__main__":
    unittest.main()

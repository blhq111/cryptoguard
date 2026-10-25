import shutil
import tempfile
import unittest
from pathlib import Path

from cryptoguard.errors import InvalidTransition
from cryptoguard.model import MockModel
from cryptoguard.models import Budget, RunConfig, RunState
from cryptoguard.orchestrator import Orchestrator
from cryptoguard.storage import Repository

ROOT = Path(__file__).resolve().parents[1]
AURORA = str(ROOT / "examples" / "aurora_fixture.json")
HELIOS = str(ROOT / "examples" / "helios_fixture.json")


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cg-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.db_path = str(self.tmp / "state.db")
        self.repo = Repository(self.db_path)
        self.addCleanup(self.repo.close)
        self.orchestrator = Orchestrator(self.repo)

    def config(self, **kwargs):
        values = dict(goal="Test fictional AuroraDAO", fixture_path=AURORA, report_dir=str(self.tmp / "reports"), auto_approve=False)
        values.update(kwargs)
        return RunConfig(**values)

    # ------------------------------------------------------------------ happy
    def test_human_approval_gate_and_e2e(self):
        run_id = self.orchestrator.create(self.config())
        self.assertEqual(self.repo.get_run(run_id)["state"], RunState.AWAITING_APPROVAL.value)
        self.assertEqual(self.repo.tool_calls(run_id), [])
        self.orchestrator.approve(run_id, "unit-test-human")
        result = self.orchestrator.resume(run_id)
        self.assertEqual(result["state"], RunState.COMPLETED.value)
        artifacts = self.repo.artifacts(run_id)
        self.assertTrue(artifacts["evaluation"]["passed"])
        self.assertEqual(artifacts["strategy"]["paper_decision"]["status"], "BLOCKED_PENDING_HUMAN_RISK_REVIEW")
        self.assertTrue(artifacts["risk_review"]["human_escalation_required"])
        self.assertFalse(artifacts["strategy"]["paper_decision"]["real_order"])
        self.assertTrue(Path(artifacts["final_report"]["paths"]["markdown"]).exists())

    def test_healthy_asset_completes_and_is_eligible(self):
        """I0-1: a project without critical risk must still produce a full report."""
        run_id = self.orchestrator.create(self.config(goal="Test fictional Helios", fixture_path=HELIOS, auto_approve=True))
        result = self.orchestrator.resume(run_id)
        self.assertEqual(result["state"], RunState.COMPLETED.value)
        artifacts = self.repo.artifacts(run_id)
        self.assertEqual(artifacts["strategy"]["paper_decision"]["status"], "ELIGIBLE_FOR_LIMITED_SIMULATION")
        self.assertFalse(artifacts["risk_review"]["human_escalation_required"])
        self.assertTrue(artifacts["evaluation"]["passed"])

    def test_audit_attribution_uses_real_role_names(self):
        """D-4: every tool call must be attributed to the role that made it."""
        run_id = self.orchestrator.create(self.config(auto_approve=True))
        self.orchestrator.resume(run_id)
        agents = {call["agent"] for call in self.repo.tool_calls(run_id)}
        self.assertIn("data", agents)
        self.assertIn("strategy", agents)
        self.assertNotIn("onchain_data", agents)

    # --------------------------------------------------------------- failures
    def test_transient_tool_failure_is_retried(self):
        run_id = self.orchestrator.create(self.config(auto_approve=True, fail_tool_once="market_data"))
        result = self.orchestrator.resume(run_id)
        self.assertEqual(result["state"], RunState.COMPLETED.value)
        statuses = [c["status"] for c in self.repo.tool_calls(run_id) if c["tool_name"] == "market_data"]
        self.assertEqual(statuses[:2], ["retryable_error", "success"])

    def test_crash_resume_uses_next_checkpoint_without_duplicate_collection(self):
        run_id = self.orchestrator.create(self.config(auto_approve=True, crash_after="collection"))
        with self.assertRaisesRegex(RuntimeError, "Injected crash"):
            self.orchestrator.resume(run_id)
        failed = self.repo.get_run(run_id)
        self.assertEqual(failed["state"], RunState.FAILED.value)
        self.assertEqual(failed["context"]["checkpoint_state"], RunState.DUE_DILIGENCE.value)
        recovered = Orchestrator(self.repo).resume(run_id)
        self.assertEqual(recovered["state"], RunState.COMPLETED.value)
        versions = [e["payload"]["version"] for e in self.repo.events(run_id) if e["kind"] == "artifact_saved" and e["payload"]["name"] == "market_data"]
        self.assertEqual(versions, [1])

    def test_invalid_approval_transition_rejected(self):
        run_id = self.orchestrator.create(self.config(auto_approve=True))
        with self.assertRaises(InvalidTransition):
            self.orchestrator.approve(run_id, "wrong-state")

    def test_step_budget_stops_run(self):
        run_id = self.orchestrator.create(self.config(auto_approve=True, budget=Budget(max_steps=3)))
        with self.assertRaisesRegex(Exception, "Maximum workflow steps"):
            self.orchestrator.resume(run_id)
        self.assertEqual(self.repo.get_run(run_id)["state"], RunState.FAILED.value)

    def test_tool_budget_is_persisted_across_resume(self):
        """D-2: repeated resume must not reset the quota. Cumulative calls stay capped."""
        budget = Budget(max_tool_calls=5, timeout_seconds=120)
        run_id = self.orchestrator.create(self.config(auto_approve=True, crash_after="collection", budget=budget))
        for _ in range(4):
            with self.assertRaises(Exception):
                Orchestrator(self.repo).resume(run_id)
        self.assertLessEqual(self.repo.count_tool_calls(run_id), 5)

    def test_model_call_budget_is_enforced(self):
        run_id = self.orchestrator.create(self.config(auto_approve=True, budget=Budget(max_model_calls=1)))
        with self.assertRaisesRegex(Exception, "Model call budget"):
            self.orchestrator.resume(run_id)
        self.assertEqual(self.repo.get_run(run_id)["state"], RunState.FAILED.value)

    def test_cost_budget_is_enforced_and_actual_cost_recorded(self):
        class PricedMock(MockModel):
            def __init__(self):
                super().__init__(estimated_cost_cny=0.6)

        model = PricedMock()
        orchestrator = Orchestrator(self.repo, model)
        run_id = orchestrator.create(self.config(auto_approve=True, budget=Budget(max_cost_cny=1.0)))
        with self.assertRaisesRegex(Exception, "cost budget"):
            orchestrator.resume(run_id)
        run = self.repo.get_run(run_id)
        self.assertEqual(run["state"], RunState.FAILED.value)
        self.assertAlmostEqual(run["cost_cny"], 0.6)

    def test_zero_wall_clock_budget_fails_closed(self):
        run_id = self.orchestrator.create(self.config(auto_approve=True, budget=Budget(timeout_seconds=0)))
        with self.assertRaisesRegex(Exception, "Wall-clock"):
            self.orchestrator.resume(run_id)
        self.assertEqual(self.repo.get_run(run_id)["state"], RunState.FAILED.value)

    def test_plan_degrades_when_model_is_unavailable(self):
        """A model outage must not kill the run: the plan degrades, rules still conclude."""
        from cryptoguard.errors import SourceUnavailable

        class OfflineModel(MockModel):
            def complete_json(self, role, instruction, payload, schema_hint=None):
                raise SourceUnavailable("provider offline")

        model = OfflineModel(estimated_cost_cny=0.02)
        orchestrator = Orchestrator(self.repo, model)
        run_id = orchestrator.create(self.config(auto_approve=True, budget=Budget(max_cost_cny=1.0)))
        result = orchestrator.resume(run_id)
        self.assertEqual(result["state"], RunState.COMPLETED.value)
        artifacts = self.repo.artifacts(run_id)
        self.assertTrue(artifacts["plan"]["degraded"])
        self.assertTrue(artifacts["due_diligence"]["degraded"])
        self.assertTrue(artifacts["risk_review"]["degraded"])
        self.assertTrue(artifacts["evaluation"]["passed"])
        # Rule engine still produces the critical risk, so the decision is still blocked.
        self.assertEqual(artifacts["strategy"]["paper_decision"]["status"], "BLOCKED_PENDING_HUMAN_RISK_REVIEW")
        self.assertIn("降级提示", artifacts["final_report"]["markdown"])

    def test_no_database_left_in_repo_data_dir(self):
        data_dir = ROOT / "data"
        before = set(data_dir.glob("test_*.db")) if data_dir.exists() else set()
        run_id = self.orchestrator.create(self.config(auto_approve=True))
        self.orchestrator.resume(run_id)
        after = set(data_dir.glob("test_*.db")) if data_dir.exists() else set()
        self.assertEqual(before, after, "tests must not write state into the repository")


if __name__ == "__main__":
    unittest.main()

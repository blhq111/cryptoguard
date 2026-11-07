"""Cost admission must use an upper bound, not a per-call average.

The regression: the guard added a flat 0.02 CNY per model call regardless of the
payload, so a long-context call costing ~0.5 CNY could pass roughly 25 times
before the budget noticed. A cost ceiling that cannot see the payload is a
decorative ceiling.
"""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from cryptoguard.context import estimate_tokens
from cryptoguard.errors import BudgetExceeded
from cryptoguard.model import ModelReply, cache_hit_rate, worst_case_cost_cny
from cryptoguard.models import Budget, RunConfig
from cryptoguard.orchestrator import Orchestrator
from cryptoguard.storage import Repository

ROOT = Path(__file__).resolve().parents[1]
AURORA = str(ROOT / "examples" / "aurora_fixture.json")


class UpperBoundMathTests(unittest.TestCase):
    def test_unknown_model_has_no_upper_bound_so_callers_must_fall_back(self):
        self.assertIsNone(worst_case_cost_cny("mystery-model", 1000, 1000))

    def test_upper_bound_scales_with_prompt(self):
        small = worst_case_cost_cny("deepseek-flash", 1_000, 2_048)
        large = worst_case_cost_cny("deepseek-flash", 100_000, 2_048)
        self.assertGreater(large, small)
        # 100k prompt + 2k output at flash list price (2 / 8 CNY per Mtok)
        self.assertAlmostEqual(large, (100_000 * 2.0 + 2_048 * 8.0) / 1_000_000, places=6)

    def test_upper_bound_exceeds_actual_for_a_typical_reply(self):
        prompt_tokens, completion_tokens, cached = 5_000, 800, 0
        upper = worst_case_cost_cny("deepseek-flash", prompt_tokens, 2_048)
        from cryptoguard.model import estimate_cost_cny

        actual = estimate_cost_cny("deepseek-flash", prompt_tokens, completion_tokens, cached)
        self.assertGreaterEqual(upper, actual)

    def test_cache_hit_rate_is_bounded_and_handles_zero(self):
        self.assertIsNone(cache_hit_rate(0, 0))
        self.assertEqual(cache_hit_rate(1000, 250), 0.25)
        self.assertEqual(cache_hit_rate(1000, 5000), 1.0)


class CostAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cg-budget-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = Repository(str(self.tmp / "state.db"))
        self.addCleanup(self.repo.close)

    def test_priced_model_is_admitted_on_upper_bound_not_flat_estimate(self):
        """A payload larger than the budget allows must be refused up front."""
        from cryptoguard.agents.roles import AgentBase
        from cryptoguard.tools import ToolGateway

        class Priced:
            name = "deepseek"
            model_name = "deepseek-flash"
            estimated_cost_cny = 0.02  # the old flat number
            max_tokens = 2048

        agent = AgentBase(ToolGateway(self.repo), Priced(), self.repo, None)
        huge = {"blob": "甲" * 200_000}
        prompt_text = agent._prompt_text("do work", huge, None)
        upper = agent._worst_case_cost(prompt_text)
        # The flat estimate would say 0.02; the truth is far larger.
        self.assertGreater(upper, 0.02 * 10)
        self.assertGreater(upper, 0.3)

    def test_budget_refuses_before_spending(self):
        from cryptoguard.agents.roles import AgentBase
        from cryptoguard.tools import ToolGateway

        class Priced:
            name = "deepseek"
            model_name = "deepseek-flash"
            estimated_cost_cny = 0.02
            max_tokens = 2048

        run_id = "run_test"
        self.repo.create_run(
            run_id, "g",
            {"budget": {"max_cost_cny": 0.05, "max_model_calls": 10, "max_total_tokens": 400_000},
             "fixture_path": AURORA, "goal": "g"},
            run_id,
        )
        agent = AgentBase(ToolGateway(self.repo), Priced(), self.repo, None)
        with self.assertRaises(BudgetExceeded) as ctx:
            agent._check_budget(run_id, agent._prompt_text("x", {"blob": "甲" * 20_000}, None))
        self.assertIn("成本预算", str(ctx.exception))

    def test_unpriced_provider_still_binds_via_configured_estimate(self):
        from cryptoguard.agents.roles import AgentBase
        from cryptoguard.tools import ToolGateway

        class Flat:
            name = "openai-compatible"
            model_name = "some-vendor-model"
            estimated_cost_cny = 1.0

        run_id = "run_flat"
        self.repo.create_run(
            run_id, "g",
            {"budget": {"max_cost_cny": 0.5, "max_model_calls": 10, "max_total_tokens": 400_000},
             "fixture_path": AURORA, "goal": "g"},
            run_id,
        )
        agent = AgentBase(ToolGateway(self.repo), Flat(), self.repo, None)
        with self.assertRaises(BudgetExceeded):
            agent._check_budget(run_id, "small")

    def test_token_budget_counts_the_incoming_request(self):
        from cryptoguard.agents.roles import AgentBase
        from cryptoguard.tools import ToolGateway

        class Priced:
            name = "deepseek"
            model_name = "deepseek-flash"
            estimated_cost_cny = 0.0
            max_tokens = 256

        run_id = "run_tokens"
        self.repo.create_run(
            run_id, "g",
            {"budget": {"max_cost_cny": 100.0, "max_model_calls": 10, "max_total_tokens": 1_000},
             "fixture_path": AURORA, "goal": "g"},
            run_id,
        )
        agent = AgentBase(ToolGateway(self.repo), Priced(), self.repo, None)
        with self.assertRaises(BudgetExceeded) as ctx:
            agent._check_budget(run_id, "甲" * 5_000)
        self.assertIn("token", str(ctx.exception))


class UsageAggregationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cg-usage-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = Repository(str(self.tmp / "state.db"))
        self.addCleanup(self.repo.close)

    def test_usage_is_derived_from_the_event_stream(self):
        run_id = "run_usage"
        self.repo.create_run(run_id, "g", {"fixture_path": AURORA, "goal": "g"}, run_id)
        self.repo.record_model(run_id, run_id, "due_diligence", "deepseek", 0.01, 1000, 200,
                               "deepseek-flash", False, 12.0, cached_tokens=400)
        self.repo.record_model(run_id, run_id, "risk_security", "deepseek", 0.02, 2000, 300,
                               "deepseek-flash", False, 20.0, cached_tokens=100)
        usage = self.repo.model_usage(run_id)
        self.assertEqual(usage["calls"], 2)
        self.assertEqual(usage["prompt_tokens"], 3000)
        self.assertEqual(usage["cached_tokens"], 500)
        self.assertEqual(usage["cache_hit_rate"], 0.1667)
        self.assertAlmostEqual(usage["cost_cny"], 0.03, places=6)

    def test_usage_is_zero_for_a_run_without_calls(self):
        run_id = "run_empty"
        self.repo.create_run(run_id, "g", {"fixture_path": AURORA, "goal": "g"}, run_id)
        usage = self.repo.model_usage(run_id)
        self.assertEqual(usage["calls"], 0)
        self.assertIsNone(usage["cache_hit_rate"])


if __name__ == "__main__":
    unittest.main()

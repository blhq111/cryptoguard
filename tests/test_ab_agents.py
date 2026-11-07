"""The A/B harness must not be able to flatter the architecture.

A comparison script is easy to write in a way that always concludes "more agents
is better". These tests check the comparison *logic* (synthetic arms with known
outcomes), the arm definitions, and one real single-arm run's metric shape.
"""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

spec = importlib.util.spec_from_file_location("_cg_ab_agents", ROOT / "scripts" / "ab_agents.py")
assert spec and spec.loader
ab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ab)


def arm(name, *, evidence=9, claims=5, risks=5, passed=18, applicable=18,
        not_applicable=0, tool_calls=9, model_calls=5, cost=0.0, duration=18.0):
    return {
        "arm": name,
        "state": "COMPLETED",
        "quality": {
            "evidence_count": evidence, "claims_count": claims, "risks_count": risks,
            "citation_validity": 1.0, "invariants_passed": passed,
            "invariants_applicable": applicable, "not_applicable": not_applicable,
            "evaluation_passed": True, "decision": "BLOCKED_PENDING_HUMAN_RISK_REVIEW",
        },
        "cost": {"tool_calls": tool_calls, "model_calls": model_calls,
                 "cost_cny": cost, "duration_ms": duration},
        "loop": {"tool_order": [], "fallback": [], "degraded": False},
    }


class ComparisonLogicTests(unittest.TestCase):
    def test_no_gain_with_extra_cost_is_reported_as_a_negative_result(self):
        arms = {"single": arm("single", claims=0, risks=0, passed=3, applicable=3,
                              not_applicable=15, tool_calls=8, model_calls=0),
                "multi_fixed": arm("multi_fixed"),
                "multi_loop": arm("multi_loop", model_calls=6, duration=21.2, cost=0.002)}
        summary = ab.compare(arms)
        self.assertTrue(summary["quality_identical_under_mock"])
        self.assertEqual(summary["verdict"], "NO_MEASURABLE_QUALITY_GAIN_UNDER_MOCK")
        self.assertEqual(summary["delta"]["model_calls"], 1)
        self.assertGreater(summary["delta"]["duration_ms"], 0)
        self.assertTrue(any("负结果" in line for line in summary["findings"]))

    def test_quality_difference_is_not_auto_credited_to_the_loop(self):
        arms = {"single": arm("single"),
                "multi_fixed": arm("multi_fixed"),
                "multi_loop": arm("multi_loop", claims=9, model_calls=6)}
        summary = ab.compare(arms)
        self.assertFalse(summary["quality_identical_under_mock"])
        self.assertEqual(summary["verdict"], "QUALITY_DIFFERENCE_NEEDS_INVESTIGATION")
        self.assertTrue(any("不得直接归因" in line for line in summary["findings"]))

    def test_narrow_arm_is_never_read_as_equal_quality(self):
        arms = {"single": arm("single", claims=0, risks=0, passed=3, applicable=3,
                              not_applicable=15, model_calls=0),
                "multi_fixed": arm("multi_fixed"),
                "multi_loop": arm("multi_loop", model_calls=6)}
        summary = ab.compare(arms)
        self.assertTrue(any("不可与完整臂直接比较" in line for line in summary["findings"]))

    def test_limitations_are_declared(self):
        summary = ab.compare({"single": arm("single"), "multi_fixed": arm("multi_fixed"),
                              "multi_loop": arm("multi_loop")})
        self.assertGreaterEqual(len(summary["limitations"]), 4)
        self.assertTrue(any("MockModel" in line for line in summary["limitations"]))

    def test_arm_definitions_are_distinct_and_offline(self):
        names = [name for name, _ in ab.ARMS]
        self.assertEqual(names, ["single", "multi_fixed", "multi_loop"])
        by_name = dict(ab.ARMS)
        self.assertTrue(by_name["single"]["plan_steps"])
        self.assertFalse(by_name["multi_fixed"]["agent_loop"])
        self.assertTrue(by_name["multi_loop"]["agent_loop"])

    def test_real_single_arm_produces_the_declared_metric_shape(self):
        with tempfile.TemporaryDirectory(prefix="cg-ab-test-") as tmp:
            result = ab.run_arm("single", dict(ab.ARMS)["single"], Path(tmp))
        self.assertEqual(result["state"], "COMPLETED")
        self.assertEqual(result["plan_source"], "operator_declared")
        self.assertEqual(result["cost"]["model_calls"], 0)
        self.assertGreater(result["quality"]["not_applicable"], 0)
        self.assertEqual(result["quality"]["claims_count"], 0)
        self.assertTrue(result["quality"]["evaluation_passed"])
        for key in ("evidence_count", "claims_count", "risks_count", "citation_validity",
                    "invariants_passed", "invariants_applicable", "not_applicable"):
            self.assertIn(key, result["quality"])


if __name__ == "__main__":
    unittest.main()

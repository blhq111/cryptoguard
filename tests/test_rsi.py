import json
import shutil
import tempfile
import unittest
from pathlib import Path

from cryptoguard.kb import KnowledgeBase
from cryptoguard.rsi import MAX_GENERATIONS, RecursiveImprover
from cryptoguard.services import seed_knowledge_base
from cryptoguard.storage import Repository

ROOT = Path(__file__).resolve().parents[1]
CASES = str(ROOT / "examples" / "rag_eval.json")


class RsiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cg-rsi-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = Repository(str(self.tmp / "rsi.db"))
        self.addCleanup(self.repo.close)
        seed_knowledge_base(self.repo)
        self.kb = KnowledgeBase(self.repo)
        self.improver = RecursiveImprover(self.repo, self.kb, CASES)

    def test_status_shape(self):
        status = self.improver.status()
        for key in ("genome", "meta", "current_metrics", "safety_kernel", "immutable_rules", "evaluator", "experiments", "can_run"):
            self.assertIn(key, status)
        self.assertEqual(status["meta"]["generation"], 0)
        self.assertGreater(status["current_metrics"]["case_count"], 0)
        self.assertTrue(status["can_run"])

    def test_metrics_are_bounded(self):
        metrics = self.improver.evaluate(self.improver.genome())
        for key in ("hit_rate", "mrr", "top1_accuracy", "refusal_accuracy"):
            self.assertGreaterEqual(metrics[key], 0.0, key)
            self.assertLessEqual(metrics[key], 1.0, key)
        self.assertGreaterEqual(metrics["composite"], 0.0)

    def test_safety_kernel_rejects_out_of_bounds(self):
        genome = self.improver.genome()
        genome["retrieval"]["top_k"] = 99
        self.assertTrue(self.improver.safety_violations(genome))
        genome["retrieval"]["top_k"] = 5
        self.assertEqual(self.improver.safety_violations(genome), [])

    def test_generation_promotes_a_real_improvement(self):
        before = self.improver.evaluate(self.improver.genome())
        result = self.improver.run_generation(candidates=6, seed=1)
        self.assertEqual(result["decision"], "promoted", result["reason"])
        self.assertGreater(result["improvement"], 0)
        self.assertEqual(result["generation"], 1)
        after = self.improver.evaluate(self.improver.genome())
        self.assertGreaterEqual(after["composite"], before["composite"])
        # The promoted genome must be persisted, not just returned.
        self.assertEqual(self.repo.setting("rsi.genome")["retrieval"], result["params"]["retrieval"])
        self.assertEqual(self.repo.setting("rsi.meta")["generation"], 1)

    def test_noise_level_changes_are_rejected_by_margin(self):
        self.improver.run_generation(candidates=6, seed=1)
        second = self.improver.run_generation(candidates=6, seed=2)
        self.assertIn(second["decision"], ("rejected",))
        self.assertTrue(second["reason"])

    def test_operator_weights_are_updated_and_normalised(self):
        before = self.improver.meta()["operators"]
        self.improver.run_generation(candidates=6, seed=1)
        after = self.improver.meta()["operators"]
        self.assertNotEqual(before, after)
        self.assertAlmostEqual(sum(after.values()) / len(after), 1.0, places=2)
        for value in after.values():
            self.assertGreater(value, 0)
            self.assertLessEqual(value, 4.0)

    def test_experiment_is_recorded_with_operators(self):
        result = self.improver.run_generation(candidates=6, seed=1)
        stored = self.repo.experiment(result["experiment_id"])
        self.assertIsNotNone(stored)
        self.assertEqual(stored["decision"], "promoted")
        self.assertTrue(stored["operators"])
        self.assertTrue(stored["previous_params"])

    def test_revert_restores_previous_genome(self):
        original = self.improver.genome()
        result = self.improver.run_generation(candidates=6, seed=1)
        reverted = self.improver.revert(result["experiment_id"])
        self.assertEqual(reverted["reverted_to"]["retrieval"], original["retrieval"])
        self.assertEqual(self.improver.genome()["retrieval"], original["retrieval"])

    def test_revert_requires_a_promoted_experiment(self):
        rejected = self.improver.run_generation(candidates=1, seed=1)
        # Force a rejected decision by demanding an impossible margin.
        strict = self.improver.run_generation(candidates=6, margin=99.0, seed=3)
        self.assertEqual(strict["decision"], "rejected")
        with self.assertRaises(ValueError):
            self.improver.revert(strict["experiment_id"])
        self.assertTrue(rejected)

    def test_generation_cap_is_enforced(self):
        self.repo.set_setting("rsi.meta", {**self.improver.meta(), "generation": MAX_GENERATIONS})
        with self.assertRaises(ValueError):
            self.improver.run_generation()

    def test_fingerprint_changes_with_the_golden_set(self):
        base = self.improver.fingerprint()
        alt_cases = self.tmp / "cases.json"
        alt_cases.write_text(json.dumps([{"id": "X1", "query": "解锁", "expect_doc": "kb-aurora-risk-memo"}]), encoding="utf-8")
        other = RecursiveImprover(self.repo, self.kb, alt_cases)
        self.assertNotEqual(base, other.fingerprint())

    def test_changed_objective_resets_lineage(self):
        self.improver.run_generation(candidates=6, seed=1)
        self.assertEqual(self.improver.meta()["generation"], 1)
        alt_cases = self.tmp / "cases2.json"
        alt_cases.write_text(
            json.dumps([
                {"id": "Y1", "query": "AUR 下一次解锁占流通量多少", "expect_doc": "kb-aurora-risk-memo"},
                {"id": "Y2", "query": "创始人毕业于哪所大学", "expect": "no_answer"},
            ], ensure_ascii=False),
            encoding="utf-8",
        )
        other = RecursiveImprover(self.repo, self.kb, alt_cases)
        result = other.run_generation(candidates=4, seed=5)
        self.assertEqual(result["generation"], 1, "changed objective must restart the lineage at generation 1")

    def test_empty_golden_set_is_rejected(self):
        empty = self.tmp / "empty.json"
        empty.write_text("[]", encoding="utf-8")
        improver = RecursiveImprover(self.repo, self.kb, empty)
        with self.assertRaises(ValueError):
            improver.run_generation()
        self.assertFalse(improver.status()["can_run"])


if __name__ == "__main__":
    unittest.main()

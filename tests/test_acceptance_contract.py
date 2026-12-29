"""The acceptance runner is itself part of the product and must be tested.

History: a clean machine without a browser binary or a model key used to be
reported as a failing build. The runner was then "fixed" by skipping layers,
which risks the opposite failure — a fully green report where nothing was
verified. These tests lock the three-state contract so neither regression can
come back silently.
"""

from __future__ import annotations

import ast
import importlib.util
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def load_script(name: str):
    path = ROOT / "scripts" / name
    spec = importlib.util.spec_from_file_location(f"_cg_{name.replace('.', '_')}", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class AcceptanceStateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.acceptance = load_script("acceptance.py")
        self.acceptance.RESULTS.clear()
        # ``record`` prints by design; keep the unit-test stream clean.
        self._silence = mock.patch("builtins.print")
        self._silence.start()
        self.addCleanup(self._silence.stop)

    def tearDown(self) -> None:
        self.acceptance.RESULTS.clear()

    def test_skip_is_neither_pass_nor_fail(self) -> None:
        self.acceptance.record("L1", "unit", True)
        self.acceptance.skip("L6", "live", "no credential")
        summary = self.acceptance.summarise()
        self.assertTrue(summary["passed"])
        self.assertFalse(summary["fully_verified"])
        self.assertEqual(len(summary["skipped"]), 1)
        self.assertEqual(summary["results"][1]["status"], "SKIP")
        self.assertFalse(summary["results"][1]["ok"])

    def test_any_failure_fails_the_run(self) -> None:
        self.acceptance.record("L1", "unit", True)
        self.acceptance.record("L2", "cli", False, "boom")
        self.acceptance.skip("L6", "live", "no credential")
        summary = self.acceptance.summarise()
        self.assertFalse(summary["passed"])
        self.assertFalse(summary["fully_verified"])
        self.assertEqual([item["name"] for item in summary["failed"]], ["cli"])

    def test_require_live_promotes_skip_to_failure(self) -> None:
        self.acceptance.skip("L6", "live", "no credential")
        normal = self.acceptance.summarise()
        strict = self.acceptance.summarise(require_live=True)
        self.assertTrue(normal["passed"])
        self.assertFalse(strict["passed"])
        self.assertEqual(len(strict["skipped"]), 0)
        self.assertIn("--require-live", strict["failed"][0]["detail"])

    def test_summarise_does_not_mutate_recorded_results(self) -> None:
        """A strict summary must not rewrite the ordinary one's history."""
        self.acceptance.skip("L6", "live", "no credential")
        self.acceptance.summarise(require_live=True)
        self.assertEqual(self.acceptance.RESULTS[0]["status"], "SKIP")
        self.assertTrue(self.acceptance.summarise()["passed"])

    def test_full_coverage_requires_no_skip(self) -> None:
        self.acceptance.record("L1", "unit", True)
        self.acceptance.record("L2", "cli", True)
        summary = self.acceptance.summarise()
        self.assertTrue(summary["passed"])
        self.assertTrue(summary["fully_verified"])

    def test_record_rejects_unknown_status(self) -> None:
        with self.assertRaises(ValueError):
            self.acceptance.record("L1", "unit", "MAYBE")

    def test_offline_mode_is_a_real_flag(self) -> None:
        """An offline run must never copy the user's provider configuration."""
        source = (ROOT / "scripts" / "acceptance.py").read_text(encoding="utf-8")
        self.assertIn('"--offline"', source)
        self.assertIn("if not args.offline and not args.skip_live:", source)
        self.assertEqual(source.count("_seed_model_config(db)"), 1)


class OfflineGateTests(unittest.TestCase):
    def test_check_script_has_no_third_party_imports(self) -> None:
        """The offline gate must run on a bare Python with no pip install."""
        path = ROOT / "scripts" / "check.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        roots: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                roots.add(node.module.split(".")[0])
        stdlib = set(getattr(sys, "stdlib_module_names", ()))
        self.assertTrue(roots, "no imports found — the check is not inspecting anything")
        self.assertEqual(roots - stdlib, set(), f"third-party imports in check.py: {roots - stdlib}")

    def test_check_script_covers_all_offline_layers(self) -> None:
        source = (ROOT / "scripts" / "check.py").read_text(encoding="utf-8")
        for name in ("compile", "unit", "golden", "e2e-cli", "e2e-api", "e2e-bridge",
                     "security", "offline-demo", "agent-loop-demo", "ab-agents",
                     "live-replay-demo", "verify-chain", "cli-verify", "trace"):
            self.assertIn(f'run_check("{name}"', source)


if __name__ == "__main__":
    unittest.main()

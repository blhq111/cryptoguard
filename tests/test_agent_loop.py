"""Bounded tool-selection loop: security floor and artifact contract (I1-1).

The point of these tests is not "the model picked a tool". It is that the model
cannot *do* anything outside its permission, and that its choices can never make
the evidence pack incomplete. Every test below is deterministic and offline.
"""

from __future__ import annotations

import shutil
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path

from cryptoguard.agentloop import ROLE_WHITELIST, BoundedAgentLoop, default_params
from cryptoguard.agents.roles import CORE_TOOLS, DataAgent
from cryptoguard.model import MockModel, ModelReply
from cryptoguard.models import RunConfig
from cryptoguard.orchestrator import Orchestrator
from cryptoguard.storage import Repository
from cryptoguard.tools import ToolGateway, build_tools

ROOT = Path(__file__).resolve().parents[1]
AURORA = str(ROOT / "examples" / "aurora_fixture.json")
SYMBOL = "AUR"


class ScriptedModel:
    """Returns a scripted sequence of actions; no network, no cost."""

    name = "scripted"
    model_name = "mock"
    estimated_cost_cny = 0.0
    max_tokens = 2048

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls: list[tuple[str, dict]] = []

    def complete_json(self, role, instruction, payload, schema_hint=None):
        self.calls.append((role, payload))
        item = self.replies.pop(0) if self.replies else {"tool_calls": [], "final": {"done": True}}
        if isinstance(item, ModelReply):
            return item
        return ModelReply(data=item, provider="scripted", model="mock")


def action(calls, final=None, thought="scripted"):
    return {"thought": thought, "tool_calls": calls, "final": final}


class LoopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cg-loop-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = Repository(str(self.tmp / "loop.db"))
        self.addCleanup(self.repo.close)
        self.config = RunConfig(goal="Test bounded tool selection", fixture_path=AURORA,
                                report_dir=str(self.tmp / "reports"))
        self._seq = 0

    def harness(self, model, max_turns=2):
        self._seq += 1
        run_id = f"run_loop_{self._seq:04d}"
        self.repo.create_run(run_id, self.config.goal, asdict(self.config), run_id)
        gateway = ToolGateway(self.repo, 60, None)
        for tool in build_tools(AURORA, live_search=False):
            gateway.register(tool)
        agent = DataAgent(gateway, model, self.repo, self.config)
        loop = BoundedAgentLoop(agent, gateway, self.repo, role="data",
                                enforce_symbol=SYMBOL, max_turns=max_turns)
        return run_id, gateway, agent, loop

    # ------------------------------------------------------------- permissions
    def test_out_of_role_tool_is_rejected_and_never_called(self):
        model = ScriptedModel([action([{"name": "backtest", "args": {"window": 3}}], final={"done": True})])
        run_id, _, _, loop = self.harness(model)
        outcome = loop.run(run_id, self.config.goal)
        self.assertIn("tool_not_in_role_whitelist", [item["reason"] for item in outcome.rejected])
        self.assertNotIn("backtest", outcome.observations)
        self.assertNotIn("backtest", [call["tool_name"] for call in self.repo.tool_calls_detailed(run_id)])

    def test_unknown_tool_is_rejected(self):
        model = ScriptedModel([action([{"name": "place_real_order", "args": {}}], final={"done": True})])
        run_id, _, _, loop = self.harness(model)
        outcome = loop.run(run_id, self.config.goal)
        self.assertIn("tool_not_in_role_whitelist", [item["reason"] for item in outcome.rejected])

    def test_forbidden_parameter_never_reaches_the_gateway(self):
        model = ScriptedModel([action([{"name": "market_data", "args": {"symbol": SYMBOL, "real": True}}],
                                     final={"done": True})])
        run_id, _, _, loop = self.harness(model)
        outcome = loop.run(run_id, self.config.goal)
        self.assertIn("forbidden_parameter:real", [item["reason"] for item in outcome.rejected])
        for call in self.repo.tool_calls_detailed(run_id):
            self.assertNotIn("real", call.get("params") or {})

    def test_symbol_is_forced_even_if_the_model_asks_for_another_asset(self):
        model = ScriptedModel([action([{"name": "market_data", "args": {"symbol": "WRONG"}}],
                                     final={"done": True})])
        run_id, _, _, loop = self.harness(model)
        outcome = loop.run(run_id, self.config.goal)
        market_calls = [c for c in self.repo.tool_calls_detailed(run_id) if c["tool_name"] == "market_data"]
        self.assertTrue(market_calls)
        self.assertEqual(market_calls[0]["params"]["symbol"], SYMBOL)
        self.assertIn("market_data", outcome.observations)
        self.assertTrue(any("symbol_overridden_by_orchestrator" in item.get("detail", "")
                            for item in outcome.rejected))

    def test_unknown_parameters_are_dropped_with_a_note(self):
        model = ScriptedModel([action([{"name": "onchain_data", "args": {"symbol": SYMBOL, "injected": "payload"}}],
                                     final={"done": True})])
        run_id, _, _, loop = self.harness(model)
        outcome = loop.run(run_id, self.config.goal)
        self.assertIn("onchain_data", outcome.observations)
        self.assertTrue(any("dropped_unknown_params:injected" in item.get("detail", "")
                            for item in outcome.rejected))

    def test_network_tools_are_not_in_any_role_whitelist(self):
        for role, allowed in ROLE_WHITELIST.items():
            self.assertFalse(allowed & {"web_search", "web_fetch", "real_trade"}, role)

    # ------------------------------------------------------------------ bounds
    def test_turn_budget_caps_the_loop(self):
        never_finish = action([{"name": "market_data", "args": {"symbol": SYMBOL}}], final=None)
        model = ScriptedModel([never_finish, never_finish, never_finish])
        run_id, _, _, loop = self.harness(model, max_turns=2)
        outcome = loop.run(run_id, self.config.goal)
        self.assertEqual(outcome.reason, "max_turns_reached")
        self.assertEqual(len(outcome.turns), 2)
        self.assertEqual(len(model.calls), 2)

    def test_degraded_model_still_produces_the_full_evidence_contract(self):
        model = ScriptedModel([ModelReply(data={}, provider="scripted", model="mock", degraded=True,
                                          note="provider outage")])
        run_id, _, _, loop = self.harness(model)
        outcome = loop.run(run_id, self.config.goal)
        self.assertTrue(outcome.degraded)
        self.assertEqual(outcome.reason, "model_degraded_or_invalid_output")
        self.assertEqual(set(outcome.observations), set((*CORE_TOOLS, "knowledge_search")))

    def test_malformed_output_never_crashes(self):
        model = ScriptedModel(["not-an-object"])
        run_id, _, _, loop = self.harness(model)
        outcome = loop.run(run_id, self.config.goal)
        self.assertTrue(outcome.degraded)
        self.assertEqual(len(outcome.observations), 6)

    def test_incomplete_selection_is_completed_by_fallback(self):
        model = ScriptedModel([action([{"name": "onchain_data", "args": {"symbol": SYMBOL}}],
                                     final={"done": True})])
        run_id, _, _, loop = self.harness(model)
        outcome = loop.run(run_id, self.config.goal)
        self.assertEqual(len(outcome.completed_by_fallback), 5)
        self.assertEqual(set(outcome.observations), set((*CORE_TOOLS, "knowledge_search")))
        self.assertFalse(outcome.degraded)

    def test_audit_events_are_written(self):
        model = ScriptedModel([action([{"name": "tokenomics", "args": {"symbol": SYMBOL}}],
                                     final={"done": True})])
        run_id, _, _, loop = self.harness(model)
        loop.run(run_id, self.config.goal)
        kinds = [event["kind"] for event in self.repo.events(run_id)]
        self.assertIn("agent_loop_turn", kinds)
        self.assertIn("agent_loop_completed", kinds)

    # --------------------------------------------------------------- contract
    def test_loop_artifact_matches_the_fixed_sequence(self):
        model = MockModel()
        fixed_id, fixed_gateway, fixed_agent, _ = self.harness(model)
        fixed = fixed_agent.run(fixed_id, SYMBOL, self.config.goal)

        loop_model = MockModel()
        loop_id, loop_gateway, loop_agent, loop = self.harness(loop_model)
        dynamic = loop_agent.run_with_loop(loop_id, SYMBOL, self.config.goal, loop=loop)

        for key in ("evidence", "quarantined", "quality", "documents", "web_search", *CORE_TOOLS):
            self.assertEqual(fixed[key], dynamic[key], key)
        self.assertFalse(dynamic["tool_selection"]["degraded"])
        self.assertNotEqual(dynamic["tool_selection"]["tool_order"][:2], list(CORE_TOOLS)[:2])

    def test_default_config_disables_the_loop(self):
        self.assertFalse(RunConfig(goal="g", fixture_path=AURORA).agent_loop)

    def test_orchestrator_end_to_end_with_loop_enabled(self):
        orchestrator = Orchestrator(self.repo)
        run_id = orchestrator.create(RunConfig(
            goal=self.config.goal, fixture_path=AURORA, report_dir=self.config.report_dir,
            auto_approve=True, agent_loop=True,
        ))
        result = orchestrator.resume(run_id)
        self.assertEqual(result["state"], "COMPLETED")
        artifacts = self.repo.artifacts(run_id)
        self.assertTrue(artifacts["evaluation"]["passed"])
        self.assertEqual(artifacts["plan"]["sources"]["tool_selection"], "bounded_loop")
        self.assertFalse(artifacts["market_data"]["tool_selection"]["degraded"])
        self.assertEqual(artifacts["strategy"]["paper_decision"]["real_order"], False)

    def test_default_params_are_schema_valid(self):
        for name in (*CORE_TOOLS, "knowledge_search"):
            params = default_params(name, SYMBOL)
            self.assertIsInstance(params, dict)
            self.assertNotIn("real", params)


if __name__ == "__main__":
    unittest.main()

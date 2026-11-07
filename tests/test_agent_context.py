"""Agent-level context budgeting.

The regression: due diligence pasted each untrusted source at up to 4,000
characters, so three external documents could out-weigh every number that decides
the verdict. The payload is now budgeted and every cut item keeps its evidence id.
"""

import shutil
import tempfile
import unittest
from pathlib import Path

from cryptoguard.agents.roles import DueDiligenceAgent
from cryptoguard.context import estimate_tokens
from cryptoguard.model import MockModel, ModelReply
from cryptoguard.models import Budget, RunConfig
from cryptoguard.storage import Repository
from cryptoguard.tools import ToolGateway

ROOT = Path(__file__).resolve().parents[1]
AURORA = str(ROOT / "examples" / "aurora_fixture.json")


class SpyModel(MockModel):
    def __init__(self):
        super().__init__()
        self.payloads = []

    def complete_json(self, role, instruction, payload, schema_hint=None):
        self.payloads.append({"role": role, "payload": payload, "schema": schema_hint})
        return ModelReply(data={"summary": "s", "claims": []}, provider="spy", model="spy")


def build_data(chars_per_doc: int = 5000, docs: int = 3):
    evidence = [
        {
            "evidence_id": "E-MARKET_DATA", "source": "fixture", "mode": "mock",
            "scope": "fixture", "observed_at": "2026-01-15T00:00:00Z",
            "content": {"price_usd": 2.4},
        },
        {
            "evidence_id": "E-TOKENOMICS", "source": "fixture", "mode": "mock",
            "scope": "fixture", "observed_at": "2026-01-15T00:00:00Z",
            "content": {"annual_incentives_usd": 2_100_000},
        },
    ]
    for index in range(docs):
        evidence.append(
            {
                "evidence_id": f"DOC-{index}",
                "source": f"https://example.invalid/doc-{index}",
                "mode": "mock",
                "scope": "untrusted web",
                "observed_at": "2026-01-15T00:00:00Z",
                "content": {"title": f"doc {index}", "text": "外部内容。" * (chars_per_doc // 5)},
            }
        )
    return {
        "symbol": "AUR",
        "project_facts": {"data": {"name": "AuroraDAO", "product_status": "testnet", "governance": "5-of-9"}},
        "market_data": {"data": {"price_usd": 2.4, "max_supply": 100_000_000, "circulating_supply": 25_000_000}},
        "onchain_data": {"data": {"active_addresses_30d": 100, "top10_holder_pct": 68, "admin_key_can_upgrade": True}},
        "tokenomics": {"data": {"value_capture": "governance only", "annual_incentives_usd": 2_100_000,
                                "annual_protocol_revenue_usd": 480_000, "next_unlock_pct_circulating": 12,
                                "next_unlock_at": "2026-02-01"}},
        "evidence": evidence,
    }


class DueDiligenceContextTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cg-ddctx-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = Repository(str(self.tmp / "state.db"))
        self.addCleanup(self.repo.close)
        self.run_id = "run_dd"
        self.repo.create_run(self.run_id, "g", {"fixture_path": AURORA, "goal": "g",
                                                "budget": {"max_cost_cny": 8.0}}, self.run_id)

    def agent(self, model):
        config = RunConfig(goal="g", fixture_path=AURORA, budget=Budget())
        return DueDiligenceAgent(ToolGateway(self.repo), model, self.repo, config)

    def test_external_text_is_bounded(self):
        model = SpyModel()
        data = build_data()
        raw = sum(len(item["content"]["text"]) for item in data["evidence"] if item["evidence_id"].startswith("DOC-"))
        self.assertGreater(raw, 10_000, "fixture must be large enough to force a spill")

        self.agent(model).run(self.run_id, data, "AUR")
        payload = model.payloads[0]["payload"]
        rendered = payload["untrusted_sources"]
        # Budget is 900 tokens; allow the per-block labels and the collapse line.
        self.assertLessEqual(estimate_tokens(rendered), 900 + 300)
        self.assertLess(estimate_tokens(rendered), estimate_tokens("外部内容。" * 2000))

    def test_every_source_remains_citable_after_budgeting(self):
        model = SpyModel()
        data = build_data()
        self.agent(model).run(self.run_id, data, "AUR")
        payload = model.payloads[0]["payload"]
        for index in range(3):
            self.assertIn(f"DOC-{index}", payload["evidence_ids"])
            self.assertIn(f"DOC-{index}", payload["untrusted_source_ids"])
            self.assertIn(f"DOC-{index}", payload["untrusted_sources"])

    def test_truncation_leaves_a_read_pointer(self):
        model = SpyModel()
        self.agent(model).run(self.run_id, build_data(), "AUR")
        payload = model.payloads[0]["payload"]
        self.assertIn("read_context", payload["read_hint"])
        self.assertIn("read_context", payload["untrusted_sources"])
        self.assertGreater(payload["untrusted_context_stats"]["spilled"], 0)

    def test_small_corpus_is_not_truncated(self):
        model = SpyModel()
        self.agent(model).run(self.run_id, build_data(chars_per_doc=200, docs=2), "AUR")
        payload = model.payloads[0]["payload"]
        self.assertEqual(payload["untrusted_context_stats"]["spilled"], 0)
        self.assertNotIn("已溢出", payload["untrusted_sources"])


if __name__ == "__main__":
    unittest.main()

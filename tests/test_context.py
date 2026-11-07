"""Context-management invariants.

Each test maps to a failure mode that the previous ``json.dumps(payload)`` design
had. If one of these fails, the system is either losing context silently or
blowing the window.
"""

import json
import unittest
from pathlib import Path

from cryptoguard.context import (
    MAX_READ_TOKENS,
    ContextBuilder,
    ContextObject,
    ContextReader,
    ContextRegistry,
    build_from_artifacts,
    estimate_tokens,
)

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "reports" / "run_cec9b2f8bce7.json"


def _registry_with(n_large: int, size: int = 900) -> ContextRegistry:
    reg = ContextRegistry()
    for i in range(n_large):
        reg.put(
            ContextObject(
                obj_id=f"e{i}",
                kind="evidence",
                summary=f"证据 {i}：关于解锁与集中度的观测",
                content=f"证据{i} " + ("解锁压力与持币集中度需要独立核验。" * (size // 18)),
                links=("doc-root",),
            )
        )
    reg.put(ContextObject(obj_id="doc-root", kind="document", summary="根文档", content="根"))
    return reg


class ContextBudgetTests(unittest.TestCase):
    def test_budget_is_respected(self):
        reg = _registry_with(40)
        builder = ContextBuilder(reg, {"evidence": (600, 10), "prior": (300, 20)})
        for i in range(40):
            builder.add("evidence", f"e{i}")
        rendered = builder.render()
        # The section must stay inside its budget, with a bounded allowance for
        # the single collapse line that advertises what is left.
        self.assertLessEqual(rendered.stats["sections"]["evidence"]["tokens"], 600 + 120)
        self.assertGreater(rendered.stats["omitted"], 0, "40 items cannot fit in 600 tokens")

    def test_collapsed_items_stay_reachable_by_paging(self):
        reg = _registry_with(40)
        builder = ContextBuilder(reg, {"evidence": (600, 10)})
        for i in range(40):
            builder.add("evidence", f"e{i}")
        rendered = builder.render()
        self.assertIn("page_context", rendered.text)
        self.assertGreater(rendered.stats["omitted"], 0)
        # The paging handle must open onto the items that were collapsed, not
        # onto an empty list. This is the difference between a pointer and a lie.
        offered = builder.section_ids("evidence")
        self.assertEqual(len(offered), 40)
        reader = ContextReader(reg, max_reads=1000)
        page = reader.page(offered)
        self.assertEqual(len(page["items"]), 20)
        self.assertIsNotNone(page["next_offset"])
        self.assertEqual(page["items"][0]["id"], "e0")
        last = reader.page(offered, offset=page["next_offset"])
        self.assertIsNone(last["next_offset"])
        self.assertEqual(last["items"][-1]["id"], "e39")
        # Everything the page advertises must be individually readable.
        for item in page["items"]:
            self.assertTrue(reader.read(item["id"])["ok"])

    def test_no_silent_loss_every_spilled_object_is_readable(self):
        reg = _registry_with(40)
        builder = ContextBuilder(reg, {"evidence": (600, 10)})
        for i in range(40):
            builder.add("evidence", f"e{i}")
        rendered = builder.render()
        reader = ContextReader(reg, max_reads=1000)
        for obj_id in rendered.spilled_ids:
            result = reader.read(obj_id)
            self.assertTrue(result["ok"], obj_id)
            self.assertTrue(result["content"].strip())
        self.assertTrue(rendered.spilled_ids, "budget must force at least one spill")

    def test_spill_round_trip_is_lossless(self):
        reg = ContextRegistry()
        payload = "甲" * 5000
        reg.put(ContextObject(obj_id="big", kind="document", summary="大文档", content=payload))
        builder = ContextBuilder(reg, {"docs": (200, 10)})
        builder.add("docs", "big")
        rendered = builder.render()
        self.assertIn("big", rendered.spilled_ids)
        reader = ContextReader(reg)
        collected, offset = "", 0
        while offset is not None:
            page = reader.read("big", offset=offset)
            collected += page["content"]
            offset = page["next_offset"]
        # Whitespace may be stripped at page boundaries; the character content
        # itself must survive intact.
        self.assertEqual(collected.replace("\n", ""), payload)
        self.assertGreater(len(collected), 4000)

    def test_sections_cannot_starve_each_other(self):
        reg = _registry_with(30)
        builder = ContextBuilder(reg, {"evidence": (500, 10), "output": (300, 30)})
        for i in range(30):
            builder.add("evidence", f"e{i}")
        builder.add("output", "doc-root")
        rendered = builder.render()
        self.assertIn("doc-root", rendered.text)
        self.assertNotIn("[已溢出] 未内联。读取：read_context(\"doc-root\")", rendered.text)

    def test_missing_object_is_an_explicit_gap(self):
        reg = ContextRegistry()
        builder = ContextBuilder(reg, {"evidence": (200, 10)})
        builder.add("evidence", "does-not-exist")
        text = builder.render().text
        self.assertIn("缺失", text)
        self.assertIn("信息缺口", text)

    def test_dedup_renders_pointer_not_copy(self):
        reg = _registry_with(1)
        builder = ContextBuilder(reg, {"evidence": (800, 10)})
        builder.add("evidence", "e0")
        builder.add("evidence", "e0")
        text = builder.render().text
        self.assertEqual(text.count("e0 ← kind=evidence"), 1)
        self.assertIn("[见上文] e0", text)

    def test_section_order_is_stable_for_prefix_cache(self):
        reg = _registry_with(3)
        first = ContextBuilder(reg, {"task": (100, 0), "evidence": (400, 10), "prior": (200, 20)})
        first.add("evidence", "e0")
        first.add("task", "doc-root")
        second = ContextBuilder(reg, {"prior": (200, 20), "task": (100, 0), "evidence": (400, 10)})
        second.add("task", "doc-root")
        second.add("evidence", "e0")
        self.assertEqual(first.render().text, second.render().text)


class ChainOfRecallTests(unittest.TestCase):
    def test_artifact_links_to_evidence(self):
        reg = ContextRegistry()
        build_from_artifacts(
            reg,
            {
                "market_data": {
                    "evidence": [
                        {"evidence_id": "E-MARKET_DATA", "source": "fixture", "mode": "mock", "content": {"price": 1}},
                        {"evidence_id": "E-WEB", "source": "web", "mode": "live", "scope": "untrusted web", "content": {"s": "x"}},
                    ]
                },
                "due_diligence": {"claims": [{"claim_id": "C1", "evidence_ids": ["E-MARKET_DATA"]}]},
            },
        )
        self.assertIn("E-MARKET_DATA", reg)
        self.assertEqual(reg.get("E-WEB").trust, "untrusted")
        self.assertEqual(reg.neighbours("artifact:due_diligence"), ("E-MARKET_DATA",))
        self.assertEqual(reg.expand("artifact:due_diligence", hops=1), ["E-MARKET_DATA"])

    def test_two_hop_recall(self):
        reg = ContextRegistry()
        reg.put(ContextObject("a", "artifact", "A", "a", links=("b",)))
        reg.put(ContextObject("b", "evidence", "B", "b", links=("c", "d")))
        reg.put(ContextObject("c", "document", "C", "c"))
        self.assertEqual(reg.expand("a", hops=2), ["b", "c", "d"])
        self.assertEqual(reg.dangling("b"), ["d"])

    def test_read_reports_its_own_cost(self):
        reg = ContextRegistry()
        reg.put(ContextObject("a", "artifact", "A", "甲" * 100))
        page = ContextReader(reg).read("a")
        self.assertIn("returned_tokens", page)
        self.assertGreater(page["returned_tokens"], 0)

    def test_document_cited_but_absent_from_evidence_is_still_reachable(self):
        """A claim may cite a document id that never appears in
        market_data.evidence. Harvesting evidence alone would make that hop a
        dead end at exactly the point where a source is required."""
        reg = ContextRegistry()
        build_from_artifacts(
            reg,
            {
                "market_data": {"evidence": [{"evidence_id": "E-1", "source": "f", "mode": "mock"}]},
                "documents": {"data": [{"id": "DOC-ONLY", "title": "白皮书", "text": "全文", "source": "fixture"}]},
                "due_diligence": {"claims": [{"claim_id": "C1", "evidence_ids": ["DOC-ONLY"]}]},
            },
        )
        self.assertIn("DOC-ONLY", reg)
        self.assertEqual(reg.get("DOC-ONLY").trust, "untrusted")
        self.assertEqual(reg.dangling("artifact:due_diligence"), [])
        self.assertTrue(ContextReader(reg).read("DOC-ONLY")["ok"])

    def test_reader_returns_neighbours_for_next_hop(self):
        reg = ContextRegistry()
        reg.put(ContextObject("a", "artifact", "A", "a" * 50, links=("b",)))
        reg.put(ContextObject("b", "evidence", "B", "b" * 50))
        page = ContextReader(reg).read("a")
        self.assertEqual(page["links"][0]["id"], "b")
        self.assertEqual(page["links"][0]["summary"], "B")

    def test_read_budget_is_enforced(self):
        reg = _registry_with(5)
        reader = ContextReader(reg, max_reads=3)
        for _ in range(3):
            self.assertTrue(reader.read("e0")["ok"])
        denied = reader.read("e0")
        self.assertFalse(denied["ok"])
        self.assertEqual(denied["error"], "read_budget_exhausted")
        self.assertEqual(reader.trace()["count"], 3)

    def test_single_page_capped(self):
        reg = ContextRegistry()
        reg.put(ContextObject("big", "document", "big", "z" * 20000))
        page = ContextReader(reg).read("big")
        self.assertLessEqual(estimate_tokens(page["content"]), MAX_READ_TOKENS + 10)
        self.assertTrue(page["truncated"])


class RealArtifactTests(unittest.TestCase):
    """Measured on a real run, not a synthetic one."""

    def test_real_run_compresses_without_losing_evidence(self):
        if not SAMPLE.exists():
            self.skipTest("sample run not present")
        artifacts = json.loads(SAMPLE.read_text(encoding="utf-8"))["artifacts"]
        naive = len(json.dumps(artifacts, ensure_ascii=False))
        reg = ContextRegistry()
        build_from_artifacts(reg, artifacts)
        builder = ContextBuilder(reg, {"task": (80, 0), "evidence": (900, 10), "prior": (600, 20)})
        builder.add("task", "artifact:plan")
        for name in ("market_data", "onchain_data", "project_facts", "tokenomics", "risk_events"):
            builder.add("evidence", f"artifact:{name}")
        for name in ("due_diligence", "risk_review", "strategy"):
            builder.add("prior", f"artifact:{name}")
        rendered = builder.render()
        rendered_len = len(rendered.text)
        self.assertLess(rendered_len, naive, "rendered context must be smaller than naive dumps")
        # Every evidence id from the run must still be reachable.
        for item in artifacts["market_data"]["evidence"]:
            eid = item["evidence_id"]
            self.assertIn(eid, reg)
        self.assertGreater(rendered.stats["spilled"], 0)
        self.assertIn("read_context", rendered.text)


if __name__ == "__main__":
    unittest.main()

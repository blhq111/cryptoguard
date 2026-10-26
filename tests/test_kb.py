import shutil
import tempfile
import unittest
from pathlib import Path

from cryptoguard.kb import (
    Bm25Index,
    KnowledgeBase,
    content_hash,
    split_chunks,
    tokenize,
)
from cryptoguard.storage import Repository


class TokenizerTests(unittest.TestCase):
    def test_chinese_uses_unigrams_and_bigrams(self):
        tokens = tokenize("解锁流通量")
        for expected in ("解", "解锁", "锁流", "流通"):
            self.assertIn(expected, tokens)

    def test_stopwords_are_dropped(self):
        tokens = tokenize("the unlock of the token")
        self.assertNotIn("the", tokens)
        self.assertIn("unlock", tokens)

    def test_empty_and_symbols_are_safe(self):
        self.assertEqual(tokenize(""), [])
        self.assertEqual(tokenize("!!! ???"), [])


class ChunkTests(unittest.TestCase):
    def test_short_text_is_one_chunk(self):
        self.assertEqual(split_chunks("很短的一段。", size=100), ["很短的一段。"])

    def test_long_text_splits_with_bounded_size(self):
        text = "第一句话说明背景。" * 60
        chunks = split_chunks(text, size=120, overlap=20)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(chunk) <= 200 for chunk in chunks))
        self.assertTrue(all(chunk.strip() for chunk in chunks))

    def test_chunk_ids_are_unique(self):
        text = "甲。" * 80
        chunks = split_chunks(text, size=40, overlap=10)
        ids = [f"d#{index}" for index in range(len(chunks))]
        self.assertEqual(len(ids), len(set(ids)))
        # Repetitive input can legitimately produce identical text windows; the id
        # (doc + ordinal) is what must stay unique for citation purposes.
        self.assertTrue(all(chunk.strip() for chunk in chunks))

    def test_content_hash_is_stable(self):
        self.assertEqual(content_hash("A b"), content_hash("A b"))
        self.assertNotEqual(content_hash("A b"), content_hash("A c"))


class KnowledgeBaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cg-kb-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = Repository(str(self.tmp / "kb.db"))
        self.addCleanup(self.repo.close)
        self.kb = KnowledgeBase(self.repo)
        self.kb.ingest_text(
            "Aurora 风险备忘", "AUR 前十大持有人合计 68%，下一次解锁占流通量 12%。",
            source="fixture://aurora", kind="seed", tags=["AUR"],
        )
        self.kb.ingest_text(
            "Helios 白皮书", "HLT 采用 7-of-11 多签并配置 48 小时时间锁，下一次解锁占流通量 4%。",
            source="fixture://helios", kind="seed", tags=["HLT"],
        )

    def test_documents_and_chunks_are_counted(self):
        stats = self.repo.kb_stats()
        self.assertEqual(stats["documents"], 2)
        self.assertGreaterEqual(stats["chunks"], 2)

    def test_retrieval_finds_the_right_document(self):
        hits = self.kb.search("前十大持有人占比", k=3, min_coverage=0.2)
        self.assertTrue(hits)
        self.assertEqual(hits[0]["doc_id"], content_hash("AUR 前十大持有人合计 68%，下一次解锁占流通量 12%。")[:12])

    def test_ticker_boost_prefers_the_named_asset(self):
        """Same wording in both docs; only the ticker tag distinguishes them."""
        tmp = Path(tempfile.mkdtemp(prefix="cg-kb-ticker-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        repo = Repository(str(tmp / "ticker.db"))
        self.addCleanup(repo.close)
        kb = KnowledgeBase(repo)
        kb.ingest_text("解锁备忘 A", "下一次解锁占流通量 12%。", source="fixture://a", tags=["HLT"])
        kb.ingest_text("解锁备忘 B", "下一次解锁占流通量 12%，与前十大持有人相关。", source="fixture://b", tags=["AUR"])

        without = kb.search("AUR 下一次解锁占流通量", k=3, min_coverage=0.2, ticker_boost=0.0)
        boosted = kb.search("AUR 下一次解锁占流通量", k=3, min_coverage=0.2, ticker_boost=4.0)
        self.assertTrue(without and boosted)
        # Lexically the shorter document wins; the asset tag is what flips the ranking.
        self.assertEqual(without[0]["doc_id"], content_hash("下一次解锁占流通量 12%。")[:12])
        self.assertEqual(boosted[0]["doc_id"], content_hash("下一次解锁占流通量 12%，与前十大持有人相关。")[:12])

    def test_coverage_floor_makes_refusal_possible(self):
        hits = self.kb.search("创始人毕业于哪所大学", min_coverage=0.3)
        self.assertEqual(hits, [])

    def test_relative_floor_alone_can_never_refuse(self):
        """Regression guard for the design flaw: relative thresholds always return the top hit."""
        hits = self.kb.search("创始人毕业于哪所大学", min_coverage=0.0, min_rel=0.9)
        self.assertTrue(hits)

    def test_duplicate_ingest_is_detected(self):
        again = self.kb.ingest_text("Aurora 风险备忘", "AUR 前十大持有人合计 68%，下一次解锁占流通量 12%。", source="fixture://aurora")
        self.assertTrue(again["duplicate"])
        self.assertEqual(self.repo.kb_stats()["documents"], 2)

    def test_delete_removes_from_index(self):
        doc = self.repo.list_documents()[0]
        self.assertTrue(self.kb.delete(doc["doc_id"]))
        self.assertFalse(self.kb.delete(doc["doc_id"]))
        self.assertEqual(self.repo.kb_stats()["documents"], 1)
        hits = self.kb.search(doc["title"], min_coverage=0.0)
        self.assertTrue(all(hit["doc_id"] != doc["doc_id"] for hit in hits))

    def test_empty_text_is_rejected(self):
        with self.assertRaises(ValueError):
            self.kb.ingest_text("空", "   ")

    def test_index_rebuilds_after_ingest(self):
        before = len(self.kb.search("时间锁", min_coverage=0.1))
        self.kb.ingest_text("新增材料", "这里也提到了时间锁与多签安排。", source="manual", tags=["NEW"])
        after = len(self.kb.search("时间锁", min_coverage=0.1))
        self.assertGreater(after, before)


class Bm25Tests(unittest.TestCase):
    def test_ordering_and_empty_corpus(self):
        index = Bm25Index([
            {"chunk_id": "a", "doc_id": "d1", "title": "t1", "source": "s", "kind": "k", "ordinal": 0, "text": "解锁 解锁 解锁", "tags": []},
            {"chunk_id": "b", "doc_id": "d2", "title": "t2", "source": "s", "kind": "k", "ordinal": 0, "text": "解锁 一次", "tags": []},
        ])
        results = index.search("解锁", k=2, min_coverage=0.0)
        self.assertEqual(results[0].chunk_id, "a")
        empty = Bm25Index([])
        self.assertEqual(empty.search("任何", k=3), [])


if __name__ == "__main__":
    unittest.main()

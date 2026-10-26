import shutil
import tempfile
import unittest
from pathlib import Path

from cryptoguard.chat import REFUSAL_TEXT, ChatService
from cryptoguard.kb import KnowledgeBase
from cryptoguard.memory import MemoryStore
from cryptoguard.model import ModelReply
from cryptoguard.storage import Repository


class FakeModel:
    name = "fake"
    model_name = "fake-model"
    estimated_cost_cny = 0.0

    def __init__(self, data):
        self.data = data
        self.calls = []

    def complete_json(self, role, instruction, payload, schema_hint=None):
        self.calls.append({"role": role, "payload": payload})
        return ModelReply(data=self.data, provider="fake", model="fake-model")


class ChatTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cg-chat-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = Repository(str(self.tmp / "chat.db"))
        self.addCleanup(self.repo.close)
        self.kb = KnowledgeBase(self.repo)
        self.kb.ingest_text(
            "AUR 风险备忘",
            "AUR 前十大持有人合计 68%，下一次解锁占流通量 12%，年度激励 210 万美元高于协议收入 48 万美元。",
            source="fixture://aurora", tags=["AUR"],
        )
        self.memory = MemoryStore(self.repo)
        self.params = {"top_k": 5, "min_rel": 0.25, "min_coverage": 0.3, "diversity": 0.0, "ticker_boost": 3.0, "snippet_chars": 240}

    def service(self, model=None):
        return ChatService(self.repo, self.kb, self.memory, model, retrieval_params=lambda: dict(self.params))

    # ------------------------------------------------------------ offline
    def test_extractive_mode_cites_and_labels_itself(self):
        service = self.service(model=None)
        session = service.create_session()
        result = service.answer(session["session_id"], "AUR 下一次解锁占流通量多少")
        self.assertEqual(result["mode"], "extractive")
        self.assertTrue(result["message"]["citations"])
        self.assertIn("未启用模型", result["message"]["content"])
        self.assertIn("[S1]", result["message"]["content"])

    def test_no_evidence_means_refusal_not_guessing(self):
        service = self.service(model=None)
        session = service.create_session()
        result = service.answer(session["session_id"], "创始人毕业于哪所大学")
        self.assertEqual(result["mode"], "refusal")
        self.assertEqual(result["message"]["content"], REFUSAL_TEXT)
        self.assertEqual(result["message"]["citations"], [])

    # ---------------------------------------------------------------- llm
    def test_valid_citations_are_kept(self):
        model = FakeModel({"answer": "解锁占流通量 12%。[S1]", "citations": ["S1"], "confidence": "high", "insufficient_evidence": False})
        service = self.service(model)
        session = service.create_session()
        result = service.answer(session["session_id"], "AUR 下一次解锁占流通量多少")
        self.assertEqual(result["mode"], "llm")
        self.assertEqual([cite["id"] for cite in result["message"]["citations"]], ["S1"])
        self.assertFalse(result["message"]["meta"]["ungrounded"])

    def test_invalid_citations_are_dropped_and_flagged(self):
        model = FakeModel({"answer": "猜测一个答案。[S9]", "citations": ["S9"], "confidence": "low", "insufficient_evidence": False})
        service = self.service(model)
        session = service.create_session()
        result = service.answer(session["session_id"], "AUR 下一次解锁占流通量多少")
        self.assertEqual(result["message"]["citations"], [])
        self.assertEqual(result["message"]["meta"]["dropped_citations"], ["S9"])
        self.assertTrue(result["message"]["meta"]["ungrounded"])

    def test_model_can_declare_insufficient_evidence(self):
        model = FakeModel({"answer": "依据不足。", "citations": [], "confidence": "low", "insufficient_evidence": True})
        service = self.service(model)
        session = service.create_session()
        result = service.answer(session["session_id"], "AUR 下一次解锁占流通量多少")
        self.assertEqual(result["mode"], "refusal")

    def test_memory_is_offered_as_context_not_evidence(self):
        self.memory.add("我更关注解锁风险", kind="preference")
        model = FakeModel({"answer": "好的。[S1]", "citations": ["S1"], "confidence": "high", "insufficient_evidence": False})
        service = self.service(model)
        session = service.create_session()
        result = service.answer(session["session_id"], "AUR 下一次解锁占流通量多少")
        self.assertEqual(result["mode"], "llm")
        payload = model.calls[0]["payload"]
        self.assertIn("user_memory", payload)
        self.assertTrue(payload["user_memory"])
        for item in payload["user_memory"]:
            self.assertIn("不是事实证据", item["note"])
        self.assertIn("untrusted_data", payload["retrieved_snippets"])

    # ------------------------------------------------------------- memory
    def test_explicit_memory_statement_is_written(self):
        service = self.service(model=None)
        session = service.create_session()
        result = service.answer(session["session_id"], "记住：我只看带引用的结论")
        self.assertIsNotNone(result["memory_written"])
        self.assertEqual(result["memory_written"]["status"], "confirmed")
        self.assertEqual(len(self.memory.list()), 1)

    def test_memory_is_recalled_on_later_questions(self):
        self.memory.add("我偏好先看风险再看收益", kind="preference")
        service = self.service(model=None)
        session = service.create_session()
        result = service.answer(session["session_id"], "我的风险偏好是什么")
        self.assertTrue(result["memory_used"])

    def test_extract_memory_requires_model(self):
        service = self.service(model=None)
        session = service.create_session()
        service.answer(session["session_id"], "AUR 下一次解锁占流通量多少")
        with self.assertRaises(ValueError):
            service.extract_memory(session["session_id"])

    def test_extract_memory_stores_inferred_items(self):
        model = FakeModel({"items": [{"kind": "preference", "text": "偏好短报告"}]})
        service = self.service(model)
        session = service.create_session()
        service.answer(session["session_id"], "AUR 下一次解锁占流通量多少")
        created = service.extract_memory(session["session_id"])
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0]["status"], "inferred")

    # ---------------------------------------------------------- bookkeeping
    def test_feedback_is_persisted(self):
        service = self.service(model=None)
        session = service.create_session()
        result = service.answer(session["session_id"], "AUR 下一次解锁占流通量多少")
        message_id = result["message"]["message_id"]
        self.assertTrue(service.feedback(message_id, "up"))
        self.assertEqual(self.repo.chat_counts()["feedback_up"], 1)
        self.assertTrue(service.feedback(message_id, None))
        self.assertEqual(self.repo.chat_counts()["feedback_up"], 0)
        with self.assertRaises(ValueError):
            service.feedback(message_id, "sideways")

    def test_history_and_session_deletion(self):
        service = self.service(model=None)
        session = service.create_session()
        service.answer(session["session_id"], "AUR 下一次解锁占流通量多少")
        history = service.history(session["session_id"])
        self.assertEqual(len(history["messages"]), 2)
        service.delete_session(session["session_id"])
        with self.assertRaises(KeyError):
            service.history(session["session_id"])

    def test_empty_question_is_rejected(self):
        service = self.service(model=None)
        session = service.create_session()
        with self.assertRaises(ValueError):
            service.answer(session["session_id"], "   ")


if __name__ == "__main__":
    unittest.main()

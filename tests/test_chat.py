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


class ChatContextBudgetTests(unittest.TestCase):
    """The greedy character fill is gone: sections have budgets and spills keep ids."""

    def setUp(self):
        import shutil
        import tempfile
        from pathlib import Path

        from cryptoguard.kb import KnowledgeBase
        from cryptoguard.memory import MemoryStore
        from cryptoguard.storage import Repository

        self.tmp = Path(tempfile.mkdtemp(prefix="cg-chatbudget-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = Repository(str(self.tmp / "chat.db"))
        self.addCleanup(self.repo.close)
        self.kb = KnowledgeBase(self.repo)
        # Long documents so the evidence section must spill.
        for index in range(6):
            self.kb.ingest_text(
                f"AUR 备忘 {index}",
                "AUR 解锁与集中度说明。" * 200,
                source=f"fixture://aur-{index}",
                tags=["AUR"],
            )
        self.memory = MemoryStore(self.repo)
        self.params = {"top_k": 6, "min_rel": 0.1, "min_coverage": 0.2, "diversity": 0.0,
                       "ticker_boost": 3.0, "snippet_chars": 4000}

    def service(self, model):
        return ChatService(self.repo, self.kb, self.memory, model,
                           retrieval_params=lambda: dict(self.params))

    def test_payload_carries_section_budget_and_keeps_spills_addressable(self):
        model = FakeModel({"answer": "x", "citations": ["S1"], "confidence": "low", "insufficient_evidence": False})
        service = self.service(model)
        session = service.create_session()
        service.answer(session["session_id"], "AUR 解锁与集中度")
        payload = model.calls[0]["payload"]
        self.assertIn("context_budget", payload)
        budget = payload["context_budget"]
        self.assertLessEqual(budget["sections"]["evidence"]["tokens"], 1600 + 150)
        self.assertGreater(budget["spilled"], 0, "the fixture must be large enough to spill")
        self.assertIn("read_context", payload["read_hint"])

    def test_memory_never_enters_the_evidence_section(self):
        self.memory.add("AUR 相关：我要求回撤不超过 5%", kind="constraint")
        model = FakeModel({"answer": "x", "citations": ["S1"], "confidence": "low", "insufficient_evidence": False})
        service = self.service(model)
        session = service.create_session()
        service.answer(session["session_id"], "AUR 解锁与集中度")
        payload = model.calls[0]["payload"]
        self.assertNotIn("回撤不超过", payload["retrieved_snippets"])
        self.assertTrue(any("回撤不超过" in item["text"] for item in payload["user_memory"]))

    def test_model_can_ask_for_a_spilled_source_and_receive_it(self):
        class CuriousModel(FakeModel):
            def __init__(self):
                super().__init__({"answer": "先看已有片段。[S1]", "citations": ["S1"],
                                  "confidence": "low", "insufficient_evidence": False, "need_more": ["S6"]})

            def complete_json(self, role, instruction, payload, schema_hint=None):
                self.calls.append({"role": role, "payload": payload})
                if len(self.calls) == 1:
                    return ModelReply(data={"answer": "需要更多", "citations": [], "confidence": "low",
                                            "insufficient_evidence": False, "need_more": ["S6"]},
                                      provider="fake", model="fake-model")
                return ModelReply(data={"answer": "展开后回答。[S6]", "citations": ["S6"],
                                        "confidence": "medium", "insufficient_evidence": False},
                                  provider="fake", model="fake-model")

        model = CuriousModel()
        service = self.service(model)
        session = service.create_session()
        result = service.answer(session["session_id"], "AUR 解锁与集中度")
        self.assertEqual(len(model.calls), 2, "exactly one bounded expansion round")
        self.assertIn("按需展开", model.calls[1]["payload"]["retrieved_snippets"])
        self.assertEqual(result["message"]["meta"]["expanded_ids"], ["S6"])

    def test_unknown_expansion_id_is_ignored_not_invented(self):
        class LyingModel(FakeModel):
            def __init__(self):
                super().__init__({"answer": "x"})

            def complete_json(self, role, instruction, payload, schema_hint=None):
                self.calls.append({"role": role, "payload": payload})
                return ModelReply(data={"answer": "回答。[S1]", "citations": ["S1"], "confidence": "low",
                                        "insufficient_evidence": False, "need_more": ["S99"]},
                                  provider="fake", model="fake-model")

        model = LyingModel()
        service = self.service(model)
        session = service.create_session()
        result = service.answer(session["session_id"], "AUR 解锁与集中度")
        self.assertEqual(len(model.calls), 1, "an unknown id must not trigger a second call")
        self.assertEqual(result["message"]["meta"]["expanded_ids"], [])


class ChatDegradationTests(unittest.TestCase):
    """A provider failure must degrade, not kill the conversation.

    The regression: ``answer()`` called the model with no try/except, so one
    timeout or 429 returned HTTP 500. From the user's side the assistant simply
    stopped working — and every later message failed the same way.
    """

    def setUp(self):
        import shutil
        import tempfile
        from pathlib import Path

        from cryptoguard.kb import KnowledgeBase
        from cryptoguard.memory import MemoryStore
        from cryptoguard.storage import Repository

        self.tmp = Path(tempfile.mkdtemp(prefix="cg-chat-degrade-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = Repository(str(self.tmp / "chat.db"))
        self.addCleanup(self.repo.close)
        self.kb = KnowledgeBase(self.repo)
        self.kb.ingest_text("AUR 备忘", "AUR 前十大持有人合计 68%，下一次解锁占流通量 12%。",
                            source="fixture://aur", tags=["AUR"])
        self.memory = MemoryStore(self.repo)
        self.params = {"top_k": 3, "min_rel": 0.1, "min_coverage": 0.2,
                       "diversity": 0.0, "ticker_boost": 3.0, "snippet_chars": 240}

    class BrokenModel:
        name = "broken"
        model_name = "broken-model"
        estimated_cost_cny = 0.0

        def __init__(self, message="upstream 429"):
            self.message = message

        def complete_json(self, role, instruction, payload, schema_hint=None):
            raise RuntimeError(self.message)

    def service(self, model):
        return ChatService(self.repo, self.kb, self.memory, model,
                           retrieval_params=lambda: dict(self.params))

    def test_provider_error_falls_back_to_extractive(self):
        service = self.service(self.BrokenModel())
        session = service.create_session()
        result = service.answer(session["session_id"], "AUR 前十大持有人占比")
        self.assertEqual(result["mode"], "extractive")
        self.assertIn("未启用模型", result["message"]["content"])
        self.assertTrue(result["message"]["citations"], "the retrieved evidence must still be shown")

    def test_degraded_answer_is_labelled_not_hidden(self):
        service = self.service(self.BrokenModel("upstream 429"))
        session = service.create_session()
        result = service.answer(session["session_id"], "AUR 前十大持有人占比")
        meta = result["message"]["meta"]
        self.assertTrue(meta["degraded"])
        self.assertIn("429", meta["model_error"])

    def test_conversation_survives_repeated_failures(self):
        """The exact symptom: one failure used to end the session."""
        service = self.service(self.BrokenModel())
        session = service.create_session()
        for _ in range(3):
            result = service.answer(session["session_id"], "AUR 前十大持有人占比")
            self.assertEqual(result["mode"], "extractive")

    def test_failure_reason_is_persisted_with_the_message(self):
        """The reason must survive a page reload, not just live in the response."""
        service = self.service(self.BrokenModel("upstream 429"))
        session = service.create_session()
        service.answer(session["session_id"], "AUR 前十大持有人占比")
        stored = [m for m in self.repo.messages(session["session_id"]) if m["role"] == "assistant"]
        self.assertTrue(stored)
        meta = stored[-1]["meta"]
        self.assertTrue(meta["degraded"])
        self.assertIn("429", meta["model_error"])


class ModelBypassesRetrievalTests(unittest.TestCase):
    """A configured model must answer even when the knowledge base has nothing.

    The regression: `if not sources: refusal` ran before the model check, so with
    DeepSeek configured the assistant still refused everything outside the local
    documents — retrieval was acting as a gate in front of the model instead of an
    input to it.
    """

    def setUp(self):
        import shutil
        import tempfile
        from pathlib import Path

        from cryptoguard.kb import KnowledgeBase
        from cryptoguard.memory import MemoryStore
        from cryptoguard.storage import Repository

        self.tmp = Path(tempfile.mkdtemp(prefix="cg-bypass-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = Repository(str(self.tmp / "chat.db"))
        self.addCleanup(self.repo.close)
        self.kb = KnowledgeBase(self.repo)
        self.kb.ingest_text("AUR 备忘", "AUR 前十大持有人合计 68%。", source="fixture://aur", tags=["AUR"])
        self.memory = MemoryStore(self.repo)
        self.params = {"top_k": 3, "min_rel": 0.1, "min_coverage": 0.2,
                       "diversity": 0.0, "ticker_boost": 3.0, "snippet_chars": 240}

    class EchoModel:
        name = "deepseek"
        model_name = "deepseek-flash"
        estimated_cost_cny = 0.01

        def __init__(self):
            self.prompts = []

        def complete_json(self, role, instruction, payload, schema_hint=None):
            from cryptoguard.model import ModelReply

            self.prompts.append({"instruction": instruction, "snippets": payload.get("retrieved_snippets")})
            return ModelReply(data={
                "answer": "以下回答不来自知识库：这是一个通用知识回答。",
                "citations": [], "confidence": "medium",
                "insufficient_evidence": False, "followups": [],
            }, provider="deepseek", model="deepseek-flash", prompt_tokens=100, completion_tokens=20)

    def service(self, model):
        return ChatService(self.repo, self.kb, self.memory, model,
                           retrieval_params=lambda: dict(self.params))

    def test_model_answers_when_no_snippet_matches(self):
        model = self.EchoModel()
        service = self.service(model)
        session = service.create_session()
        result = service.answer(session["session_id"], "以太坊的共识机制是什么")
        self.assertEqual(result["mode"], "llm", "the model must be called, not bypassed")
        self.assertIn("不来自知识库", result["message"]["content"])
        self.assertEqual(len(model.prompts), 1)

    def test_ungrounded_answer_is_labelled(self):
        service = self.service(self.EchoModel())
        session = service.create_session()
        result = service.answer(session["session_id"], "以太坊的共识机制是什么")
        self.assertTrue(result["message"]["meta"]["ungrounded"])
        self.assertEqual(result["message"]["citations"], [])

    def test_instruction_tells_the_model_the_kb_is_empty(self):
        model = self.EchoModel()
        service = self.service(model)
        session = service.create_session()
        service.answer(session["session_id"], "以太坊的共识机制是什么")
        self.assertIn("没有与该问题相关的片段", model.prompts[0]["instruction"])

    def test_no_model_still_refuses_without_evidence(self):
        """Without a model there is nothing to answer from; refusal remains right."""
        service = self.service(None)
        session = service.create_session()
        result = service.answer(session["session_id"], "以太坊的共识机制是什么")
        self.assertEqual(result["mode"], "refusal")

    def test_grounded_answer_still_cites(self):
        class CitingModel:
            name = "deepseek"
            model_name = "deepseek-flash"
            estimated_cost_cny = 0.01

            def complete_json(self, role, instruction, payload, schema_hint=None):
                from cryptoguard.model import ModelReply

                return ModelReply(data={"answer": "68%。[S1]", "citations": ["S1"], "confidence": "high",
                                        "insufficient_evidence": False, "followups": []},
                                  provider="deepseek", model="deepseek-flash")

        service = self.service(CitingModel())
        session = service.create_session()
        result = service.answer(session["session_id"], "AUR 前十大持有人占比")
        self.assertEqual(result["mode"], "llm")
        self.assertEqual([c["id"] for c in result["message"]["citations"]], ["S1"])
        self.assertFalse(result["message"]["meta"]["ungrounded"])

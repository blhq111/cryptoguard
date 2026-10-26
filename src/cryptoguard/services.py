"""Composition root for the chat / knowledge-base / memory / RSI surfaces.

Keeping wiring in one place means the web app, the CLI and the tests exercise the
same objects instead of three slightly different stacks.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .chat import ChatService
from .kb import KnowledgeBase
from .memory import MemoryStore
from .model import DeepSeekModel, ModelProvider, resolve_model_name
from .rsi import RecursiveImprover
from .tools.web import WebSearchTool, deepseek_api_key

ROOT = Path(__file__).resolve().parents[2]
KB_SEED = ROOT / "examples" / "kb_seed.json"
RAG_EVAL = ROOT / "examples" / "rag_eval.json"


@dataclass
class Services:
    repo: Any
    kb: KnowledgeBase
    memory: MemoryStore
    improver: RecursiveImprover
    chat: ChatService
    model: ModelProvider | None
    web_enabled: bool


def chat_model_from_env() -> ModelProvider | None:
    """Chat uses a real model or nothing.

    Returning a canned mock here would produce authoritative-looking text with no
    relation to the retrieved evidence, so offline chat is explicitly extractive
    instead of pretending to reason.
    """
    key = deepseek_api_key()
    if not key:
        return None
    return DeepSeekModel(
        api_key=key,
        model=resolve_model_name(os.environ.get("DEEPSEEK_MODEL", "deepseek-flash")),
        base_url=os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
    )


def seed_knowledge_base(repo: Any, seed_path: Path | str = KB_SEED) -> dict[str, Any]:
    kb = KnowledgeBase(repo)
    path = Path(seed_path)
    if not path.exists():
        return {"added": 0, "documents": 0, "reason": "seed file not found"}
    entries = json.loads(path.read_text(encoding="utf-8"))
    added = 0
    duplicates = 0
    for entry in entries:
        result = kb.ingest_text(
            title=entry["title"],
            text=entry["text"],
            source=entry.get("source", "seed"),
            kind="seed",
            tags=entry.get("tags", []),
            doc_id=entry.get("doc_id"),
        )
        if result.get("duplicate"):
            duplicates += 1
        else:
            added += 1
    return {"added": added, "duplicates": duplicates, "documents": kb.repo.kb_stats()["documents"]}


def build_services(repo: Any, model: ModelProvider | None = None, cases_path: Path | str = RAG_EVAL) -> Services:
    kb = KnowledgeBase(repo)
    memory = MemoryStore(repo)
    improver = RecursiveImprover(repo, kb, cases_path)
    chosen = model if model is not None else chat_model_from_env()
    web_enabled = bool(deepseek_api_key())

    def retrieval_params() -> dict[str, Any]:
        genome = improver.genome()
        retrieval = dict(genome.get("retrieval", {}))
        retrieval["snippet_chars"] = int(genome.get("answer", {}).get("snippet_chars", 240))
        return retrieval

    def web_search(query: str) -> list[dict[str, Any]]:
        payload = WebSearchTool().execute({"query": query[:128], "count": 5})
        return payload.get("data", [])

    chat = ChatService(
        repository=repo,
        kb=kb,
        memory=memory,
        model=chosen,
        retrieval_params=retrieval_params,
        web_search=web_search if web_enabled else None,
    )
    return Services(repo=repo, kb=kb, memory=memory, improver=improver, chat=chat, model=chosen, web_enabled=web_enabled)

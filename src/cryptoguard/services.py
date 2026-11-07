"""Composition root for the chat / knowledge-base / memory / RSI surfaces.

Keeping wiring in one place means the web app, the CLI and the tests exercise the
same objects instead of three slightly different stacks.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import modelconfig
from .chat import ChatService
from .kb import KnowledgeBase
from .memory import MemoryStore
from .model import DeepSeekModel, ModelProvider, OpenAICompatibleModel, resolve_model_name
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
    model_state: dict[str, Any] = field(default_factory=dict)


def resolve_chat_model(repo: Any) -> tuple[ModelProvider | None, dict[str, Any]]:
    """Build the chat model from saved settings, or return ``None`` explicitly.

    ``None`` is a legitimate outcome, not an error: chat then answers
    extractively. Returning a canned mock here would produce authoritative-looking
    text unrelated to the retrieved evidence, which is why ``mock`` is treated the
    same as ``none`` for chat.
    """
    root = Path(repo.path).parent
    settings = modelconfig.load(repo, root)
    state = modelconfig.status(repo, root)

    if settings.provider in ("none", "mock"):
        return None, state

    key = modelconfig.api_key_for(settings, root)
    if settings.provider == "deepseek":
        if not key:
            state["error"] = "已选择 DeepSeek，但没有可用的 API Key"
            return None, state
        return DeepSeekModel(
            api_key=key,
            model=resolve_model_name(settings.model or "deepseek-flash"),
            base_url=settings.base_url or "https://api.deepseek.com",
        ), state

    if settings.provider == "bridge":
        from .bridge import BridgeModel

        if not os.environ.get("CRYPTOGUARD_BRIDGE_REPLAY") and not os.environ.get("CRYPTOGUARD_BRIDGE_DIR"):
            state["error"] = "文件桥模式需要 CRYPTOGUARD_BRIDGE_DIR 或回放文件，当前未配置"
            return None, state
        return BridgeModel(
            directory=os.environ.get("CRYPTOGUARD_BRIDGE_DIR", "/tmp/cg-bridge"),
            replay_path=os.environ.get("CRYPTOGUARD_BRIDGE_REPLAY") or None,
            label=settings.model or "workbuddy-bridge",
        ), state

    # openai-compatible and workbuddy share one wire protocol.
    if not key:
        state["error"] = f"已选择 {settings.provider}，但没有可用的 API Key"
        return None, state
    return OpenAICompatibleModel(
        base_url=settings.base_url,
        model=settings.model,
        api_key=key,
        estimated_cost_cny=settings.estimated_cost_cny,
        name=settings.provider,
    ), state


def chat_model_from_env() -> ModelProvider | None:
    """Environment-only fallback, kept for headless callers and tests."""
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
    model_state: dict[str, Any] = {}
    if model is not None:
        chosen, model_state = model, modelconfig.status(repo, Path(repo.path).parent)
    else:
        chosen, model_state = resolve_chat_model(repo)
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
    return Services(
        repo=repo, kb=kb, memory=memory, improver=improver, chat=chat,
        model=chosen, web_enabled=web_enabled, model_state=model_state,
    )

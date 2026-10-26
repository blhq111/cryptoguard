"""Long-term memory with explicit provenance and user control.

Design rules:
1. Memory is *user context*, never evidence. It is injected into prompts under a
   separate label so the model cannot present it as a cited fact.
2. Nothing is written silently. Explicit statements ("记住…") are stored as
   confirmed; model-extracted items are stored as inferred and must be confirmed.
3. Every item is listable and deletable from the UI.
"""

from __future__ import annotations

import uuid
from typing import Any

from .kb import tokenize

KINDS = ("preference", "fact", "decision", "constraint")
EXPLICIT_MARKERS = ("记住", "请记得", "以后都", "always ", "remember ", "从我这里记住")
DEFAULT_PARAMS = {"top_k": 3, "min_confidence": 0.4}


class MemoryStore:
    def __init__(self, repository: Any):
        self.repo = repository

    # ------------------------------------------------------------------ write
    def add(self, text: str, kind: str = "fact", source: str = "user", confidence: float = 0.9, status: str = "confirmed") -> dict[str, Any]:
        text = (text or "").strip()
        if not text:
            raise ValueError("记忆内容不能为空")
        if len(text) > 500:
            raise ValueError("单条记忆不超过 500 字符，请拆分")
        if kind not in KINDS:
            kind = "fact"
        if status not in ("confirmed", "inferred"):
            status = "confirmed"
        memory_id = "mem_" + uuid.uuid4().hex[:10]
        self.repo.add_memory(memory_id, kind, text, source, max(0.0, min(1.0, confidence)), status)
        return {"memory_id": memory_id, "kind": kind, "text": text, "source": source, "confidence": confidence, "status": status}

    def delete(self, memory_id: str) -> bool:
        self.repo.delete_memory(memory_id)
        return True

    def confirm(self, memory_id: str) -> bool:
        return self.repo.update_memory_status(memory_id, "confirmed")

    def archive(self, memory_id: str) -> bool:
        return self.repo.update_memory_status(memory_id, "archived")

    # ------------------------------------------------------------------- read
    def list(self, status: str | None = None) -> list[dict[str, Any]]:
        return self.repo.list_memory(status)

    def stats(self) -> dict[str, Any]:
        items = self.repo.list_memory()
        by_status: dict[str, int] = {}
        for item in items:
            by_status[item["status"]] = by_status.get(item["status"], 0) + 1
        return {"total": len(items), "by_status": by_status}

    def recall(self, query: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Lexical recall. Returns at most ``top_k`` items above the confidence floor."""
        params = {**DEFAULT_PARAMS, **(params or {})}
        top_k = int(params["top_k"])
        floor = float(params["min_confidence"])
        if top_k <= 0:
            return []
        terms = set(tokenize(query))
        if not terms:
            return []
        scored = []
        for item in self.repo.list_memory():
            if item["status"] not in ("confirmed", "inferred"):
                continue
            if float(item["confidence"]) < floor:
                continue
            overlap = len(terms & set(tokenize(item["text"])))
            if overlap == 0:
                continue
            weight = 1.0 if item["status"] == "confirmed" else 0.7
            scored.append((overlap * float(item["confidence"]) * weight, item))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        chosen = scored[:top_k]
        if chosen:
            self.repo.touch_memory([item["memory_id"] for _, item in chosen])
        return [{**item, "score": round(score, 3)} for score, item in chosen]

    # -------------------------------------------------------------- extraction
    @staticmethod
    def looks_explicit(text: str) -> bool:
        lowered = (text or "").lower()
        return any(marker.strip() in lowered for marker in EXPLICIT_MARKERS)

    @staticmethod
    def explicit_payload(text: str) -> str:
        stripped = text.strip()
        for marker in EXPLICIT_MARKERS:
            index = stripped.find(marker.strip())
            if index >= 0:
                return stripped[index + len(marker.strip()) :].lstrip("：: ，,　") or stripped
        return stripped

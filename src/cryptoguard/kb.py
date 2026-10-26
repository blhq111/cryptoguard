"""Local knowledge base with dependency-free lexical retrieval (BM25).

Why lexical and not embeddings: DeepSeek exposes no embedding endpoint, and a
"vector search" implemented by hashing strings would be fake. BM25 over
character bigrams is honest, deterministic, inspectable (you can see which terms
matched) and good enough for a personal research library of this size.

Scale note: the index is built in memory from SQLite on first query and rebuilt
when the corpus changes. Practical ceiling is roughly 10k chunks; beyond that
this module needs an on-disk inverted index.
"""

from __future__ import annotations

import hashlib
import math
import re
import threading
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

CJK = r"\u3400-\u9fff\uf900-\ufaff"
TOKEN_RE = re.compile(rf"[{CJK}]+|[a-zA-Z0-9_]+")
CJK_ONLY = re.compile(rf"^[{CJK}]+$")
SENTENCE_SPLIT = re.compile(r"(?<=[。！？；!?;\n])")

STOPWORDS = {
    "the", "a", "an", "of", "to", "and", "or", "is", "are", "was", "were", "in", "on", "for", "with",
    "that", "this", "it", "as", "by", "at", "be", "from", "we", "you", "i", "they", "but", "not",
    "的", "了", "和", "是", "在", "有", "与", "及", "或", "也", "就", "都", "而", "对", "把", "被",
    "这", "那", "我", "你", "他", "它", "什么", "怎么", "如何", "吗", "呢", "一", "个", "些",
}

DEFAULT_CHUNK_SIZE = 700
DEFAULT_OVERLAP = 120
MAX_DOC_CHARS = 400_000


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").strip()


def tokenize(text: str) -> list[str]:
    """CJK -> unigrams + bigrams; latin/digits -> lowercase words.

    Bigrams give Chinese a workable substitute for word segmentation without
    shipping a dictionary, at the cost of a larger posting list.
    """
    tokens: list[str] = []
    for match in TOKEN_RE.finditer(normalize(text).lower()):
        piece = match.group(0)
        if CJK_ONLY.match(piece):
            tokens.extend(piece)
            tokens.extend(piece[i : i + 2] for i in range(len(piece) - 1))
        else:
            if len(piece) > 1 and piece not in STOPWORDS:
                tokens.append(piece)
            elif len(piece) == 1 and piece.isdigit():
                tokens.append(piece)
    return [token for token in tokens if token not in STOPWORDS]


def content_hash(text: str) -> str:
    return hashlib.sha256(normalize(text).encode("utf-8")).hexdigest()


def split_chunks(text: str, size: int = DEFAULT_CHUNK_SIZE, overlap: int = DEFAULT_OVERLAP) -> list[str]:
    """Sentence-aware packing. Overlap is carried as trailing sentences, not mid-character."""
    text = normalize(text)
    if not text:
        return []
    if len(text) <= size:
        return [text]
    sentences = [part for part in SENTENCE_SPLIT.split(text) if part.strip()]
    chunks: list[str] = []
    buffer: list[str] = []
    length = 0
    for sentence in sentences:
        if length + len(sentence) > size and buffer:
            chunks.append("".join(buffer).strip())
            carry: list[str] = []
            carry_len = 0
            for previous in reversed(buffer):
                if carry_len + len(previous) > overlap:
                    break
                carry.insert(0, previous)
                carry_len += len(previous)
            buffer = carry
            length = carry_len
        buffer.append(sentence)
        length += len(sentence)
    if buffer:
        tail = "".join(buffer).strip()
        if tail and (not chunks or tail != chunks[-1]):
            chunks.append(tail)
    return [chunk for chunk in chunks if chunk]


@dataclass
class ScoredChunk:
    chunk_id: str
    doc_id: str
    title: str
    source: str
    kind: str
    ordinal: int
    text: str
    score: float

    def to_dict(self, snippet_chars: int = 240) -> dict[str, Any]:
        text = self.text
        snippet = text if len(text) <= snippet_chars else text[:snippet_chars].rstrip() + "…"
        return {
            "chunk_id": self.chunk_id,
            "doc_id": self.doc_id,
            "title": self.title,
            "source": self.source,
            "kind": self.kind,
            "ordinal": self.ordinal,
            "score": round(self.score, 4),
            "snippet": snippet,
            "text": text,
        }


class Bm25Index:
    """Okapi BM25 with optional MMR-style diversity re-ranking."""

    def __init__(self, chunks: list[dict[str, Any]], k1: float = 1.5, b: float = 0.75, ticker_boost: float = 3.0):
        self.chunks = chunks
        self.k1 = k1
        self.b = b
        self.ticker_boost = ticker_boost
        self.tokens: list[list[str]] = []
        self.tickers: list[set[str]] = []
        self.postings: dict[str, dict[int, int]] = {}
        self.doc_freq: dict[str, int] = {}
        self.lengths: list[int] = []
        for position, chunk in enumerate(chunks):
            tokens = tokenize(chunk["text"])
            self.tokens.append(tokens)
            self.tickers.append({tag.lower() for tag in chunk.get("tags", []) if _is_ticker(tag)})
            self.lengths.append(len(tokens) or 1)
            local: dict[str, int] = {}
            for token in tokens:
                local[token] = local.get(token, 0) + 1
            for token, count in local.items():
                self.postings.setdefault(token, {})[position] = count
                self.doc_freq[token] = self.doc_freq.get(token, 0) + 1
        self.total = len(chunks)
        self.avg_length = (sum(self.lengths) / self.total) if self.total else 1.0

    def _bm25(self, position: int, query_tokens: Iterable[str]) -> float:
        score = 0.0
        length = self.lengths[position]
        for token in query_tokens:
            posting = self.postings.get(token)
            if not posting:
                continue
            frequency = posting.get(position)
            if not frequency:
                continue
            doc_freq = self.doc_freq.get(token, 1)
            idf = math.log(1 + (self.total - doc_freq + 0.5) / (doc_freq + 0.5))
            denominator = frequency + self.k1 * (1 - self.b + self.b * length / self.avg_length)
            score += idf * (frequency * (self.k1 + 1)) / denominator
        return score

    def search(
        self,
        query: str,
        k: int = 5,
        min_rel: float = 0.25,
        min_coverage: float = 0.35,
        diversity: float = 0.0,
        snippet_chars: int = 240,
        ticker_boost: float | None = None,
    ) -> list[ScoredChunk]:
        """BM25 retrieval with two independent floors.

        ``min_rel`` is relative to the best hit of this query, which keeps the
        result list short and focused. It can never produce a refusal, because
        the top hit is always 100% of itself. ``min_coverage`` (share of distinct
        query terms present in the chunk) is the absolute floor that makes
        "nothing relevant here" representable — without it a question about an
        unknown entity would still return the least-bad chunk, and refusal
        accuracy would be meaningless.

        Chunks inherit their document's ticker tags (e.g. ``AUR``). When the
        question names a ticker, documents scoped to it get a flat boost: bigram
        matching alone will happily rank another asset's "解锁" paragraph first.
        """
        query_tokens = tokenize(query)
        if not query_tokens or not self.total:
            return []
        distinct = set(query_tokens)
        lower_tokens = {token.lower() for token in distinct}
        boost = self.ticker_boost if ticker_boost is None else ticker_boost
        scored = []
        for position in range(self.total):
            score = self._bm25(position, query_tokens)
            if score <= 0:
                continue
            matched = len(distinct & set(self.tokens[position]))
            coverage = matched / len(distinct)
            if coverage < min_coverage:
                continue
            hits = len(lower_tokens & self.tickers[position])
            if hits and boost:
                score += boost * hits
            scored.append((position, score))
        if not scored:
            return []
        scored.sort(key=lambda item: item[1], reverse=True)
        top = scored[0][1]
        threshold = top * max(min_rel, 0.0)
        candidates = [item for item in scored if item[1] >= threshold][: max(k * 4, k)]

        selected: list[tuple[int, float]] = []
        pool = list(candidates)
        while pool and len(selected) < k:
            if not selected or diversity <= 0:
                selected.append(pool.pop(0))
                continue
            best_index = 0
            best_value = float("-inf")
            for index, (position, score) in enumerate(pool):
                penalty = max(_jaccard(self.tokens[position], self.tokens[chosen]) for chosen, _ in selected)
                value = score - diversity * top * penalty
                if value > best_value:
                    best_value = value
                    best_index = index
            selected.append(pool.pop(best_index))

        results = []
        for position, score in selected:
            chunk = self.chunks[position]
            results.append(
                ScoredChunk(
                    chunk_id=chunk["chunk_id"], doc_id=chunk["doc_id"], title=chunk["title"],
                    source=chunk["source"], kind=chunk["kind"], ordinal=chunk.get("ordinal", 0),
                    text=chunk["text"], score=score,
                )
            )
        return results


def _is_ticker(tag: str) -> bool:
    return tag.isascii() and tag.isalnum() and 2 <= len(tag) <= 8


def _jaccard(left: list[str], right: list[str]) -> float:
    if not left or not right:
        return 0.0
    a, b = set(left), set(right)
    union = len(a | b)
    return len(a & b) / union if union else 0.0


class KnowledgeBase:
    """Ingestion + retrieval service over the SQLite-backed library."""

    def __init__(self, repository: Any):
        self.repo = repository
        self._index: Bm25Index | None = None
        self._signature: tuple | None = None
        self._lock = threading.Lock()

    # --------------------------------------------------------------- indexing
    def _current_signature(self) -> tuple:
        stats = self.repo.kb_stats()
        return (stats["documents"], stats["chunks"], stats["last_added"])

    def index(self) -> Bm25Index:
        signature = self._current_signature()
        if self._index is not None and signature == self._signature:
            return self._index
        with self._lock:
            if self._index is None or signature != self._signature:
                self._index = Bm25Index(self.repo.all_chunks())
                self._signature = signature
        return self._index

    def invalidate(self) -> None:
        with self._lock:
            self._index = None
            self._signature = None

    # -------------------------------------------------------------- ingestion
    def ingest_text(
        self,
        title: str,
        text: str,
        source: str = "manual",
        kind: str = "text",
        tags: list[str] | None = None,
        doc_id: str | None = None,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
        overlap: int = DEFAULT_OVERLAP,
    ) -> dict[str, Any]:
        title = normalize(title)[:200] or "未命名文档"
        text = normalize(text)
        if not text:
            raise ValueError("文档内容为空")
        if len(text) > MAX_DOC_CHARS:
            raise ValueError(f"文档超过 {MAX_DOC_CHARS} 字符上限，请拆分后再入库")
        digest = content_hash(text)
        existing = self.repo.document_by_title(title)
        if existing and existing.get("sha256") == digest:
            return {**existing, "duplicate": True}
        doc_id = doc_id or digest[:12]
        if self.repo.document(doc_id):
            doc_id = f"{digest[:10]}-{abs(hash(source)) % 9973:04d}"
        chunks = [
            {"chunk_id": f"{doc_id}#{ordinal}", "doc_id": doc_id, "ordinal": ordinal, "text": piece}
            for ordinal, piece in enumerate(split_chunks(text, chunk_size, overlap))
        ]
        document = {
            "doc_id": doc_id, "title": title, "source": source, "kind": kind,
            "tags": tags or [], "sha256": digest, "chars": len(text), "status": "active",
        }
        self.repo.add_document(document, chunks)
        self.invalidate()
        return {**document, "chunk_count": len(chunks), "added_at": None, "duplicate": False}

    def ingest_file(self, path: str, title: str | None = None, tags: list[str] | None = None) -> dict[str, Any]:
        file_path = Path(path)
        text = file_path.read_text(encoding="utf-8", errors="replace")
        suffix = file_path.suffix.lstrip(".").lower() or "text"
        return self.ingest_text(
            title=title or file_path.stem,
            text=text,
            source=str(file_path.resolve()),
            kind=suffix,
            tags=tags or [],
        )

    def ingest_url(self, url: str, title: str | None = None) -> dict[str, Any]:
        """Fetch through DeepSeek Fetch, then store as an untrusted external document."""
        from .tools.web import deepseek_fetch

        page = deepseek_fetch(url)
        text = page.get("content", "")
        if not text.strip():
            raise ValueError("抓取结果为空，站点可能禁止抓取或内容无法提取")
        return self.ingest_text(
            title=title or page.get("title") or url,
            text=text,
            source=url,
            kind="web",
            tags=["external", "untrusted"],
        )

    def ingest_run_report(self, run_id: str) -> dict[str, Any]:
        report = self.repo.artifact(run_id, "final_report") or {}
        markdown = report.get("markdown", "")
        if not markdown:
            raise ValueError("该运行还没有最终报告")
        artifacts = self.repo.artifacts(run_id)
        symbol = (artifacts.get("market_data", {}) or {}).get("symbol") or run_id
        return self.ingest_text(
            title=f"{symbol} 研究报告 {run_id}",
            text=markdown,
            source=f"run://{run_id}",
            kind="run-report",
            tags=["research", symbol],
            doc_id=f"run-{run_id}",
        )

    def delete(self, doc_id: str) -> bool:
        if not self.repo.document(doc_id):
            return False
        self.repo.delete_document(doc_id)
        self.invalidate()
        return True

    # -------------------------------------------------------------- retrieval
    def search(
        self,
        query: str,
        k: int = 5,
        min_rel: float = 0.25,
        min_coverage: float = 0.35,
        diversity: float = 0.0,
        snippet_chars: int = 240,
        ticker_boost: float | None = None,
    ) -> list[dict[str, Any]]:
        index = self.index()
        return [item.to_dict(snippet_chars) for item in index.search(query, k, min_rel, min_coverage, diversity, snippet_chars, ticker_boost)]

    def search_with_params(self, query: str, params: dict[str, Any], snippet_chars: int = 240) -> list[dict[str, Any]]:
        return self.search(
            query,
            k=int(params.get("top_k", 5)),
            min_rel=float(params.get("min_rel", 0.25)),
            min_coverage=float(params.get("min_coverage", 0.35)),
            diversity=float(params.get("diversity", 0.0)),
            snippet_chars=snippet_chars,
            ticker_boost=float(params.get("ticker_boost", 3.0)),
        )

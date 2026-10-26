from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from typing import Any

from ..errors import NoDataError, SourceUnavailable, ValidationError
from ..security import contains_injection
from .base import Tool, ToolSpec
from .mock import FixtureTool

DEFAULT_BASE_URL = "https://api.deepseek.com"
SEARCH_PATH = "/v1/tools/search"
FETCH_PATH = "/v1/tools/fetch"
STALE_AFTER_DAYS = 180


class _RateLimiter:
    """Small process-wide token bucket. DeepSeek Search allows 100 QPS per account;
    we stay far below it so a research run never trips the account limit."""

    def __init__(self, rate_per_second: float, burst: int):
        self.rate = rate_per_second
        self.burst = burst
        self.tokens = float(burst)
        self.updated = time.monotonic()
        self.lock = threading.Lock()

    def acquire(self) -> None:
        with self.lock:
            now = time.monotonic()
            self.tokens = min(self.burst, self.tokens + (now - self.updated) * self.rate)
            self.updated = now
            if self.tokens < 1.0:
                wait = (1.0 - self.tokens) / self.rate
                time.sleep(wait)
                self.tokens = 0.0
            else:
                self.tokens -= 1.0


_SEARCH_LIMITER = _RateLimiter(rate_per_second=5.0, burst=5)
_FETCH_LIMITER = _RateLimiter(rate_per_second=2.0, burst=2)


def deepseek_api_key() -> str:
    return os.environ.get("DEEPSEEK_API_KEY") or os.environ.get("CRYPTOGUARD_DEEPSEEK_API_KEY") or ""


def deepseek_base_url() -> str:
    return os.environ.get("DEEPSEEK_BASE_URL", DEFAULT_BASE_URL).rstrip("/")


def _post_json(path: str, body: dict[str, Any], timeout: float = 20.0, limiter: _RateLimiter | None = None) -> dict[str, Any]:
    api_key = deepseek_api_key()
    if not api_key:
        raise ValidationError("DEEPSEEK_API_KEY is not configured; live search is unavailable")
    if limiter is not None:
        limiter.acquire()
    request = urllib.request.Request(
        deepseek_base_url() + path,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = _error_detail(exc)
        if exc.code in (401, 403, 404):
            raise ValidationError(f"DeepSeek {path} rejected the request ({exc.code}): {detail}") from exc
        if exc.code == 402:
            raise SourceUnavailable(f"DeepSeek balance exhausted (402): {detail}") from exc
        if exc.code in (408, 429) or 500 <= exc.code < 600:
            raise SourceUnavailable(f"DeepSeek {path} unavailable ({exc.code}): {detail}") from exc
        raise ValidationError(f"DeepSeek {path} bad request ({exc.code}): {detail}") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise SourceUnavailable(f"DeepSeek {path} unreachable: {exc}") from exc


def _error_detail(exc: urllib.error.HTTPError) -> str:
    try:
        payload = json.loads(exc.read().decode("utf-8"))
    except Exception:  # noqa: BLE001 - error body is best-effort only
        return exc.reason if isinstance(exc.reason, str) else str(exc.reason)
    error = payload.get("error", payload) if isinstance(payload, dict) else {}
    return str(error.get("message", error))[:300]


def _stale_days(published: str | None, as_of_epoch: float) -> float | None:
    if not published:
        return None
    from datetime import datetime

    try:
        stamp = published.replace("Z", "+00:00")
        value = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    return round((as_of_epoch - value.timestamp()) / 86400, 1)


class WebSearchTool(Tool):
    """DeepSeek Search. Results are untrusted external content, always labelled and quarantined."""

    spec = ToolSpec(
        "web_search",
        "通过 DeepSeek Search 检索公开网页，返回带来源与时间戳的不可信结果",
        {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "count": {"type": "integer", "minimum": 1, "maximum": 20},
                "need_content": {"type": "boolean"},
                "ori_question": {"type": "string"},
            },
            "required": ["query"],
        },
        timeout_seconds=25.0,
        cacheable=True,
        network=True,
        mode="live",
    )

    def execute(self, params: dict[str, Any]) -> Any:
        query = str(params["query"]).strip()
        if not 1 <= len(query) <= 128:
            raise ValidationError("query must be 1-128 characters")
        body: dict[str, Any] = {"query": query, "count": int(params.get("count", 8)), "need_content": bool(params.get("need_content", False))}
        if params.get("ori_question"):
            body["ori_question"] = str(params["ori_question"])[:128]
        payload = _post_json(SEARCH_PATH, body, timeout=25.0, limiter=_SEARCH_LIMITER)
        now = time.time()
        results = []
        for index, item in enumerate(payload.get("results", []), start=1):
            text = " ".join(str(item.get(key, "") or "") for key in ("title", "snippet", "summary", "content"))
            results.append(
                {
                    "evidence_id": f"WEB-{index}",
                    "title": str(item.get("title", "")),
                    "url": str(item.get("url", "")),
                    "snippet": str(item.get("snippet", "")),
                    "summary": str(item.get("summary", "")),
                    "content": str(item.get("content", "")),
                    "site_name": item.get("site_name"),
                    "published_at": item.get("date"),
                    "authority": item.get("authority"),
                    "rerank_score": item.get("rerank_score"),
                    "age_days": _stale_days(item.get("date"), now),
                    "untrusted": True,
                    "injection_detected": contains_injection(text),
                }
            )
        if not results:
            raise NoDataError(f"No search results for query={query!r}")
        return {
            "data": results,
            "query": query,
            "source": f"deepseek://search?q={query}",
            "observed_at": _iso(now),
            "mode": "live",
            "count": len(results),
            "stale_after_days": STALE_AFTER_DAYS,
            "untrusted": True,
        }


class WebFetchTool(Tool):
    spec = ToolSpec(
        "web_fetch",
        "通过 DeepSeek Fetch 抓取单个网页正文（Markdown），不可信外部内容",
        {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
        timeout_seconds=25.0,
        cacheable=True,
        network=True,
        mode="live",
    )

    MAX_CHARS = 24_000

    def execute(self, params: dict[str, Any]) -> Any:
        url = str(params["url"]).strip()
        if not url.startswith(("http://", "https://")):
            raise ValidationError("url must be an absolute http(s) URL")
        payload = _post_json(FETCH_PATH, {"url": url}, timeout=25.0, limiter=_FETCH_LIMITER)
        content = str(payload.get("content", ""))
        if not content.strip():
            raise NoDataError(f"No extractable content at {url}")
        truncated = content[: self.MAX_CHARS]
        return {
            "data": {
                "title": str(payload.get("title", "")),
                "url": url,
                "content": truncated,
                "truncated": len(content) > self.MAX_CHARS,
                "injection_detected": contains_injection(truncated),
                "untrusted": True,
            },
            "source": f"deepseek://fetch?url={url}",
            "observed_at": _iso(time.time()),
            "mode": "live",
        }


class MockWebSearchTool(FixtureTool):
    """Offline stand-in with the exact same response contract as WebSearchTool,
    so the whole pipeline is testable without credentials."""

    spec = ToolSpec(
        "web_search",
        "检索本地不可信文档（DeepSeek Search 的离线 Mock）",
        {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "count": {"type": "integer", "minimum": 1, "maximum": 20},
                "need_content": {"type": "boolean"},
                "ori_question": {"type": "string"},
            },
            "required": ["query"],
        },
        timeout_seconds=5.0,
        cacheable=True,
        network=False,
        mode="mock",
    )

    def execute(self, params: dict[str, Any]) -> Any:
        terms = set(str(params["query"]).lower().split())
        docs = []
        for doc in self.fixture["documents"]:
            score = len(terms & set((doc["title"] + " " + doc["text"]).lower().split()))
            docs.append((score, doc))
        docs.sort(key=lambda item: item[0], reverse=True)
        results = []
        for index, (score, doc) in enumerate(docs[: int(params.get("count", 8))], start=1):
            results.append(
                {
                    "evidence_id": f"WEB-{index}",
                    "title": doc["title"],
                    "url": doc["source"],
                    "snippet": doc["text"][:180],
                    "summary": doc["text"][:600],
                    "content": "",
                    "site_name": "fixture",
                    "published_at": doc.get("observed_at"),
                    "authority": 1,
                    "rerank_score": round(min(3.0, score / 3), 2),
                    "age_days": None,
                    "untrusted": True,
                    "injection_detected": contains_injection(doc["text"]),
                }
            )
        return {
            "data": results,
            "query": params["query"],
            "source": "mock://fixtures/aurora/documents",
            "observed_at": self.fixture["as_of"],
            "mode": "mock",
            "count": len(results),
            "stale_after_days": STALE_AFTER_DAYS,
            "untrusted": True,
        }


class MockWebFetchTool(FixtureTool):
    spec = ToolSpec(
        "web_fetch",
        "读取夹具文档（DeepSeek Fetch 的离线 Mock）",
        {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
        timeout_seconds=5.0,
        cacheable=True,
        network=False,
        mode="mock",
    )

    def execute(self, params: dict[str, Any]) -> Any:
        url = str(params["url"])
        for doc in self.fixture["documents"]:
            if doc["source"] == url or doc["id"] == url:
                return {
                    "data": {
                        "title": doc["title"],
                        "url": url,
                        "content": doc["text"],
                        "truncated": False,
                        "injection_detected": contains_injection(doc["text"]),
                        "untrusted": True,
                    },
                    "source": url,
                    "observed_at": doc.get("observed_at", self.fixture["as_of"]),
                    "mode": "mock",
                }
        raise NoDataError(f"No fixture document at {url}")


def deepseek_fetch(url: str, timeout: float = 25.0) -> dict[str, Any]:
    """Public helper for one-off fetches (used by knowledge-base ingestion)."""
    if not url.startswith(("http://", "https://")):
        raise ValidationError("url must be an absolute http(s) URL")
    payload = _post_json(FETCH_PATH, {"url": url}, timeout=timeout, limiter=_FETCH_LIMITER)
    content = str(payload.get("content", ""))
    if not content.strip():
        raise NoDataError(f"No extractable content at {url}")
    return {"title": str(payload.get("title", "")), "content": content[:24_000], "url": url, "mode": "live"}


def _iso(epoch: float) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()

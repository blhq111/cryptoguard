"""Read-only live data adapters: news, on-chain statistics, derivatives.

Why a new module instead of extending ``web.py``: DeepSeek Search is a paid,
credential-gated *search* service whose results are prose. The sources here are
public, credential-free **structured endpoints** with their own units, time
semantics and failure modes. Mixing the two would make it impossible to answer
"what exactly was observed, at what time, in which unit, from which source".

Design invariants (all enforced below, not documented as wishes):

* **Unified envelope.** Every adapter returns source, observed_at, fetched_at,
  mode, freshness, quality_flags, unit/scope notes and an explicit disclaimer.
  ``mode`` is one of ``live`` / ``replay`` / ``mock`` — never ambiguous.
* **Explicit opt-in.** Tools are registered only when ``--enable-live-data`` is
  set. There is no code path that silently turns a fixture into a network call.
* **No credential required.** Public endpoints only. No API key is read, stored
  or logged by this module.
* **Hard URL allowlist.** Callers may choose among enumerated chains and
  instruments; they cannot supply a URL. This removes the SSRF surface that a
  generic "fetch this URL" tool would create.
* **Untrusted by default.** Every external string is labelled, bounded,
  injection-scanned and wrapped before it can be put in front of a model.
* **Degrade honestly.** A source that is down yields a structured
  ``SOURCE_UNAVAILABLE`` result and an evidence gap. It never falls back to a
  fixture that pretends to be live. Replay mode is explicitly ``mode=replay``.
* **Cross-source conflicts are visible**, not averaged away. Price divergence
  above a declared threshold is reported with both values and the reason.

License / compliance: these are third-party public endpoints with their own
terms and rate limits. This project uses them for local, read-only research,
does not redistribute data, and makes no availability or accuracy warranty.
The operator is responsible for confirming each provider's terms before use.
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from ..errors import NoDataError, SourceUnavailable, ValidationError
from ..security import contains_injection, redact
from .base import Tool, ToolSpec

SCHEMA_VERSION = "1.0"
DISCLAIMER = (
    "第三方公开端点，仅供本地只读研究；数据可能延迟、缺失或有误，"
    "不构成投资建议、实时行情保证或收益承诺。使用前须确认服务方条款。"
)

# Only these absolute URL templates can ever be requested. Callers choose a
# key from an enum; they cannot inject a host, path or query string.
NEWS_FEEDS: dict[str, str] = {
    "coindesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "cointelegraph": "https://cointelegraph.com/rss",
    "decrypt": "https://decrypt.co/feed",
    "theblock": "https://www.theblock.co/rss.xml",
}
CHAIN_URLS: dict[str, str] = {
    "bitcoin": "https://api.blockchair.com/bitcoin/stats",
    "ethereum": "https://api.blockchair.com/ethereum/stats",
}
OKX_BASE = "https://www.okx.com"
COINGECKO_BASE = "https://api.coingecko.com/api/v3"
INSTRUMENTS: dict[str, dict[str, str]] = {
    "BTC-USDT-SWAP": {"spot": "BTC-USDT", "coin": "bitcoin"},
    "ETH-USDT-SWAP": {"spot": "ETH-USDT", "coin": "ethereum"},
}

# Declared, not tuned to make a particular result look good. OKX spot is one
# venue's last trade; CoinGecko is an aggregate across venues. A small gap is
# normal; a larger one is worth surfacing rather than averaging.
PRICE_DIVERGENCE_THRESHOLD_PCT = 0.5

TTL_SECONDS = {"news": 300, "onchain": 60, "derivatives": 30}
DEFAULT_TIMEOUT = 8.0
USER_AGENT = "CryptoGuard/0.6 (local read-only research; +no-contact)"


def iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def parse_http_date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return parsedate_to_datetime(value).astimezone(timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError):
        return None


class _Limiter:
    """Process-wide token bucket. Public endpoints are a shared resource."""

    def __init__(self, rate: float = 3.0, burst: int = 3):
        self.rate, self.burst = rate, burst
        self.tokens = float(burst)
        self.updated = time.monotonic()
        self.lock = threading.Lock()

    def acquire(self) -> None:
        with self.lock:
            now = time.monotonic()
            self.tokens = min(self.burst, self.tokens + (now - self.updated) * self.rate)
            self.updated = now
            if self.tokens < 1.0:
                time.sleep((1.0 - self.tokens) / self.rate)
                self.tokens = 0.0
            else:
                self.tokens -= 1.0


_LIMITER = _Limiter()


class LiveFetcher:
    """HTTP transport with bounded retries, TTL cache and a replay mode.

    Replay reads a recorded transcript and is the only offline way to exercise
    the full live path. It is deliberately labelled ``replay`` everywhere so a
    recorded response can never be mistaken for a fresh observation.
    """

    def __init__(
        self,
        mode: str = "live",
        replay_path: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        retries: int = 1,
        cache_ttl: float | None = None,
        now: float | None = None,
    ):
        if mode not in {"live", "replay"}:
            raise ValidationError(f"Unknown live mode: {mode}")
        self.mode = mode
        self.timeout = timeout
        self.retries = max(0, retries)
        self.cache_ttl = cache_ttl
        self._now = now
        self._cache: dict[str, tuple[float, Any]] = {}
        self._replay: dict[str, Any] = {}
        self.calls: list[str] = []
        if mode == "replay":
            path = Path(replay_path or (Path(__file__).resolve().parents[3] / "examples" / "live_replay.json"))
            if not path.exists():
                raise SourceUnavailable(f"Replay transcript not found: {path}")
            transcript = json.loads(path.read_text(encoding="utf-8"))
            self._replay = transcript.get("responses", {})
            if self._now is None:
                # A replay must age like a recording, not like a fresh fetch.
                # Using the wall clock here would make a weeks-old transcript
                # pass the freshness check and quietly masquerade as live data.
                try:
                    recorded = str(transcript["recorded_at"]).replace("Z", "+00:00")
                    self._now = datetime.fromisoformat(recorded).timestamp()
                except (KeyError, ValueError, TypeError):
                    pass

    def clock(self) -> float:
        return self._now if self._now is not None else time.time()

    def get(self, url: str, *, text: bool = False) -> tuple[Any, bool]:
        """Return ``(body, cache_hit)``. Never raises a bare network exception."""
        self.calls.append(url)
        if self.mode == "replay":
            entry = self._replay.get(url)
            if entry is None:
                raise SourceUnavailable(f"No recorded response for {url}")
            return entry["body"], False

        if self.cache_ttl:
            hit = self._cache.get(url)
            if hit and self.clock() - hit[0] <= self.cache_ttl:
                return hit[1], True

        last_error = "unknown"
        for attempt in range(self.retries + 1):
            _LIMITER.acquire()
            try:
                request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json, application/xml, text/xml, */*"})
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    raw = response.read().decode("utf-8", errors="replace")
                body = raw if text else json.loads(raw)
                if self.cache_ttl:
                    self._cache[url] = (self.clock(), body)
                return body, False
            except urllib.error.HTTPError as exc:
                last_error = f"HTTP {exc.code}"
                if exc.code not in (408, 429) and not 500 <= exc.code < 600:
                    raise SourceUnavailable(f"{url} rejected the request: HTTP {exc.code}") from exc
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, UnicodeError) as exc:
                last_error = type(exc).__name__
            if attempt < self.retries:
                time.sleep(0.4 * (2**attempt))
        raise SourceUnavailable(f"{url} unavailable after {self.retries + 1} attempt(s): {last_error}")


def envelope(
    *,
    data: Any,
    source: str,
    source_name: str,
    mode: str,
    fetched_at: float,
    observed_at: str | None,
    ttl_seconds: int,
    quality_flags: list[str] | None = None,
    scope: str = "",
    units: str = "",
    sources: list[dict[str, Any]] | None = None,
    cache_hit: bool = False,
) -> dict[str, Any]:
    """Single response contract shared by all three adapters."""
    flags = list(quality_flags or [])
    age = None
    if observed_at:
        try:
            age = round(fetched_at - datetime.fromisoformat(observed_at.replace("Z", "+00:00")).timestamp(), 1)
        except ValueError:
            age = None
    if age is None:
        flags.append("timestamp_unavailable")
    elif age > ttl_seconds:
        flags.append("stale")
    if cache_hit:
        flags.append("cache_hit")
    return {
        "schema_version": SCHEMA_VERSION,
        "data": data,
        "source": source,
        "source_name": source_name,
        "mode": mode,
        "observed_at": observed_at or iso(fetched_at),
        "fetched_at": iso(fetched_at),
        "freshness": {"ttl_seconds": ttl_seconds, "age_seconds": age, "stale": "stale" in flags},
        "quality_flags": sorted(set(flags)),
        "scope": scope,
        "units": units,
        "sources": sources or [],
        "untrusted": True,
        "disclaimer": DISCLAIMER,
    }


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _rss_items(xml_text: str, feed_name: str, max_items: int = 8) -> list[dict[str, Any]]:
    root = ET.fromstring(xml_text)
    items: list[dict[str, Any]] = []
    for node in root.iter():
        if _local_name(node.tag) != "item":
            continue
        fields: dict[str, str] = {}
        for child in node:
            key = _local_name(child.tag)
            if key in {"title", "link", "pubDate", "description", "guid"} and child.text:
                fields[key] = child.text.strip()
        title = re.sub(r"<[^>]+>", "", fields.get("title", ""))[:200]
        summary = re.sub(r"<[^>]+>", "", fields.get("description", ""))[:400]
        text = f"{title} {summary}"
        items.append({
            "feed": feed_name,
            "title": title,
            "url": fields.get("link", "")[:400],
            "published_at": parse_http_date(fields.get("pubDate")),
            "summary": summary,
            "injection_detected": contains_injection(text),
            "untrusted": True,
        })
        if len(items) >= max_items:
            break
    return items


class LiveNewsTool(Tool):
    """Aggregated RSS headlines. External prose is always untrusted."""

    spec = ToolSpec(
        "live_news",
        "读取公开加密新闻 RSS（多源聚合），返回带来源与发布时间的不可信标题",
        {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20},
            },
            "required": [],
        },
        timeout_seconds=12.0,
        cacheable=True,
        network=True,
        mode="live",
    )

    def __init__(self, fetcher: LiveFetcher):
        self.fetcher = fetcher

    def execute(self, params: dict[str, Any]) -> Any:
        limit = int(params.get("limit", 8))
        query = str(params.get("query", "")).strip().lower()
        items: list[dict[str, Any]] = []
        states: list[dict[str, Any]] = []
        for name, url in NEWS_FEEDS.items():
            try:
                body, _ = self.fetcher.get(url, text=True)
                found = _rss_items(body, name)
                items.extend(found)
                states.append({"feed": name, "url": url, "status": "ok", "items": len(found)})
            except (SourceUnavailable, ET.ParseError, ValueError) as exc:
                states.append({"feed": name, "url": url, "status": "unavailable", "error": str(exc)[:200]})
        if not items:
            raise NoDataError("All news feeds are unavailable")
        if query:
            terms = set(query.split())
            ranked = sorted(items, key=lambda item: len(terms & set(f"{item['title']} {item['summary']}".lower().split())), reverse=True)
        else:
            ranked = sorted(items, key=lambda item: item.get("published_at") or "", reverse=True)
        chosen = ranked[:limit]
        flags: list[str] = []
        if any(state["status"] != "ok" for state in states):
            flags.append("partial_source_failure")
        if any(item["injection_detected"] for item in chosen):
            flags.append("injection_detected")
        evidence_items = [
            {
                "evidence_id": f"LIVE-NEWS-{index}",
                "title": item["title"],
                "text": item["summary"],
                "source": item["url"] or f"rss://{item['feed']}",
                "observed_at": item["published_at"],
                "injection_detected": item["injection_detected"],
                "feed": item["feed"],
            }
            for index, item in enumerate(chosen, start=1)
        ]
        matched = sum(1 for item in chosen if query and set(query.split()) & set(f"{item['title']} {item['summary']}".lower().split()))
        if query and not matched:
            flags.append("query_no_match_general_industry_news")
        return {
            **envelope(
                data=evidence_items,
                source="rss://" + ",".join(NEWS_FEEDS),
                source_name="公开新闻 RSS 聚合（CoinDesk / Cointelegraph / Decrypt / The Block）",
                mode=self.fetcher.mode,
                fetched_at=self.fetcher.clock(),
                # The envelope's observation time is when *this feed set* was
                # read. Each item keeps its own published_at; using the newest
                # headline as the feed's timestamp would invent freshness.
                observed_at=iso(self.fetcher.clock()),
                ttl_seconds=TTL_SECONDS["news"],
                quality_flags=flags,
                scope="行业新闻标题与摘要；未经核实、非研究标的专属，仅作事件线索，不得作为项目基本面证据",
                units="文本；顶层观测时间为抓取时刻，各条自带发布时间",
                sources=states,
            ),
            "query_matches": matched,
            "asset_relevance": "not_asset_specific",
            "count": len(chosen),
            "query": query or None,
            "feeds_total": len(NEWS_FEEDS),
            "feeds_ok": sum(1 for state in states if state["status"] == "ok"),
        }


def _blockchair_observed(body: Any) -> str | None:
    """Blockchair reports when its cached snapshot was built, not an ISO stamp."""
    if not isinstance(body, dict):
        return None
    since = ((body.get("context") or {}).get("cache") or {}).get("since")
    if not isinstance(since, str):
        return None
    try:
        return datetime.strptime(since, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).isoformat()
    except ValueError:
        return None


class LiveOnchainTool(Tool):
    """Blockchair chain statistics. Chain-level, not project/token specific."""

    spec = ToolSpec(
        "live_onchain",
        "读取公开链上统计（区块高度、24h 交易数、mempool 与费用），链级口径",
        {
            "type": "object",
            "properties": {"chain": {"type": "string", "enum": sorted(CHAIN_URLS)}},
            "required": [],
        },
        timeout_seconds=10.0,
        cacheable=True,
        network=True,
        mode="live",
    )

    def __init__(self, fetcher: LiveFetcher):
        self.fetcher = fetcher

    def execute(self, params: dict[str, Any]) -> Any:
        chain = str(params.get("chain", "bitcoin"))
        if chain not in CHAIN_URLS:
            raise ValidationError(f"Unsupported chain: {chain}")
        url = CHAIN_URLS[chain]
        body, cache_hit = self.fetcher.get(url)
        payload = body.get("data") if isinstance(body, dict) else None
        if not isinstance(payload, dict):
            raise NoDataError(f"Blockchair {chain} returned no statistics")
        keys = ("blocks", "blocks_24h", "transactions", "transactions_24h",
                "mempool_transactions", "mempool_size", "mempool_tps",
                "difficulty", "circulation", "market_price_usd",
                "suggested_transaction_fee_per_byte", "mempool_median_gas_price")
        stats = {key: payload.get(key) for key in keys if key in payload}
        if not stats:
            raise NoDataError(f"Blockchair {chain} statistics are empty")
        observed = _blockchair_observed(body)
        evidence_items = [{
            "evidence_id": f"LIVE-CHAIN-{chain.upper()}",
            "title": f"{chain} 链级统计",
            "text": json.dumps(stats, ensure_ascii=False)[:1200],
            "source": url,
            "observed_at": observed,
            "injection_detected": False,
        }]
        return {
            **envelope(
                data=evidence_items,
                source=url,
                source_name=f"Blockchair {chain} /stats（公共端点）",
                mode=self.fetcher.mode,
                fetched_at=self.fetcher.clock(),
                observed_at=observed,
                ttl_seconds=TTL_SECONDS["onchain"],
                quality_flags=["chain_level_not_asset_specific"],
                scope=f"{chain} 链级统计；不代表本项目代币的持币集中度、合约权限或解锁数据",
                units="区块数 / 笔 / sat-per-byte 或 wei；由源端定义",
                sources=[{"chain": chain, "url": url, "status": "ok"}],
                cache_hit=cache_hit,
            ),
            "chain": chain,
            "stats": stats,
        }


class LiveDerivativesTool(Tool):
    """OKX perpetual funding / open interest / mark price, cross-checked with CoinGecko."""

    spec = ToolSpec(
        "live_derivatives",
        "读取永续合约资金费率、未平仓量、标记价与现货价，并做跨源价格偏差检查",
        {
            "type": "object",
            "properties": {"inst_id": {"type": "string", "enum": sorted(INSTRUMENTS)}},
            "required": [],
        },
        timeout_seconds=12.0,
        cacheable=True,
        network=True,
        mode="live",
    )

    def __init__(self, fetcher: LiveFetcher, threshold_pct: float = PRICE_DIVERGENCE_THRESHOLD_PCT):
        self.fetcher = fetcher
        self.threshold_pct = threshold_pct

    def _okx(self, path: str, inst_id: str) -> tuple[dict[str, Any], str]:
        url = f"{OKX_BASE}{path}?instId={inst_id}"
        body, _ = self.fetcher.get(url)
        if not isinstance(body, dict) or str(body.get("code")) != "0" or not body.get("data"):
            raise NoDataError(f"OKX {path} returned no usable data")
        return body["data"][0], url

    def execute(self, params: dict[str, Any]) -> Any:
        inst_id = str(params.get("inst_id", "BTC-USDT-SWAP"))
        if inst_id not in INSTRUMENTS:
            raise ValidationError(f"Unsupported instrument: {inst_id}")
        spot = INSTRUMENTS[inst_id]["spot"]
        coin = INSTRUMENTS[inst_id]["coin"]

        funding, funding_url = self._okx("/api/v5/public/funding-rate", inst_id)
        oi, oi_url = self._okx("/api/v5/public/open-interest", inst_id)
        mark, mark_url = self._okx("/api/v5/public/mark-price", inst_id)
        ticker, ticker_url = self._okx("/api/v5/market/ticker", spot)

        cg_url = f"{COINGECKO_BASE}/simple/price?ids={coin}&vs_currencies=usd&include_last_updated_at=true"
        cg, _ = self.fetcher.get(cg_url)
        cg_price = float((cg.get(coin) or {}).get("usd")) if isinstance(cg, dict) else None
        cg_stamp = (cg.get(coin) or {}).get("last_updated_at") if isinstance(cg, dict) else None
        # ``fundingTime`` is the NEXT settlement, not an observation time. The
        # ticker's ``ts`` is the actual trade timestamp, so it is the honest
        # choice for observed_at; CoinGecko's last_updated_at is the fallback.
        observed = None
        for candidate in (ticker.get("ts"), cg_stamp):
            if candidate is None:
                continue
            try:
                value = float(candidate)
                observed = iso(value / 1000 if value > 1e11 else value)
                break
            except (TypeError, ValueError):
                continue

        okx_spot = float(ticker.get("last")) if ticker.get("last") is not None else None
        mark_px = float(mark.get("markPx")) if mark.get("markPx") is not None else None
        funding_rate = float(funding["fundingRate"]) if funding.get("fundingRate") is not None else None
        oi_usd = float(oi["oiUsd"]) if oi.get("oiUsd") is not None else None
        basis_pct = round((mark_px - okx_spot) / okx_spot * 100, 6) if mark_px is not None and okx_spot else None
        divergence_pct = round((okx_spot - cg_price) / cg_price * 100, 6) if okx_spot is not None and cg_price else None

        conflicts: list[dict[str, Any]] = []
        if divergence_pct is not None and abs(divergence_pct) > self.threshold_pct:
            conflicts.append({
                "field": "spot_price_usd",
                "sources": ["OKX 现货 last", "CoinGecko 聚合 usd"],
                "values": [okx_spot, cg_price],
                "divergence_pct": divergence_pct,
                "threshold_pct": self.threshold_pct,
                "handling": "显式并列两个取值，不取平均、不静默选其一；口径差异（单所成交价 vs 多市场聚合）需人工判断。",
            })

        metrics = {
            "instrument": inst_id,
            "funding_rate": funding_rate,
            "funding_rate_scope": "当前周期费率；年化需按结算周期换算，本工具不推算",
            "open_interest_usd": oi_usd,
            "mark_price_usd": mark_px,
            "okx_spot_last_usd": okx_spot,
            "coingecko_aggregated_usd": cg_price,
            "basis_pct": basis_pct,
            "price_divergence_pct": divergence_pct,
            "cross_source_conflicts": conflicts,
        }
        evidence_items = [{
            "evidence_id": "LIVE-DERIV",
            "title": f"{inst_id} 衍生品与跨源价格快照",
            "text": json.dumps(metrics, ensure_ascii=False)[:1400],
            "source": funding_url,
            "observed_at": observed,
            "injection_detected": False,
        }]
        flags = ["derivatives_leverage_risk"]
        if conflicts:
            flags.append("cross_source_conflict")
        if cg_price is None:
            flags.append("cross_check_unavailable")
        return {
            **envelope(
                data=evidence_items,
                source=f"okx://public/{inst_id}+coingecko://{coin}",
                source_name="OKX 公共行情 + CoinGecko 聚合价（跨源校验）",
                mode=self.fetcher.mode,
                fetched_at=self.fetcher.clock(),
                observed_at=observed,
                ttl_seconds=TTL_SECONDS["derivatives"],
                quality_flags=flags,
                scope=f"{inst_id} 永续合约与 {spot} 现货；宏观市场指标，不代表本项目代币的基本面",
                units="USD / 费率（每周期，非年化）/ 张数换算的美元名义价值",
                sources=[
                    {"name": "OKX funding-rate", "url": funding_url, "status": "ok"},
                    {"name": "OKX open-interest", "url": oi_url, "status": "ok"},
                    {"name": "OKX mark-price", "url": mark_url, "status": "ok"},
                    {"name": "OKX spot ticker", "url": ticker_url, "status": "ok"},
                    {"name": "CoinGecko simple price", "url": cg_url, "status": "ok" if cg_price is not None else "unavailable"},
                ],
            ),
            "metrics": metrics,
            "risk_note": "永续合约含杠杆、资金费率与强平风险，可能造成快速或全部损失；本工具只读，不提供交易指令。",
        }


LIVE_TOOL_CLASSES = {"news": LiveNewsTool, "onchain": LiveOnchainTool, "derivatives": LiveDerivativesTool}
LIVE_TOOL_NAMES = {"news": "live_news", "onchain": "live_onchain", "derivatives": "live_derivatives"}
ALL_LIVE_SOURCES = tuple(LIVE_TOOL_CLASSES)


def build_live_tools(sources: tuple[str, ...] | list[str], mode: str, replay_path: str | None = None,
                     fetcher: LiveFetcher | None = None) -> list[Tool]:
    """Register only explicitly selected sources. Unknown names are refused."""
    unknown = [name for name in sources if name not in LIVE_TOOL_CLASSES]
    if unknown:
        raise ValidationError(f"Unknown live sources: {unknown}; available: {list(ALL_LIVE_SOURCES)}")
    if not sources:
        return []
    transport = fetcher or LiveFetcher(mode=mode, replay_path=replay_path)
    tools: list[Tool] = []
    for name in sources:
        tool = LIVE_TOOL_CLASSES[name](transport)
        if mode == "replay":
            # Replay is not live. The manifest must say so, or a recorded run
            # looks fresh. ``spec`` is a frozen dataclass; replace it per
            # instance instead of mutating the class-level default.
            from dataclasses import replace

            tool.spec = replace(tool.spec, mode="replay", network=False)
        tools.append(tool)
    return tools

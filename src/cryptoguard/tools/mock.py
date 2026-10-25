from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..backtest import run_sma_backtest
from ..errors import NoDataError
from ..security import contains_injection
from .base import Tool, ToolSpec


class FixtureTool(Tool):
    """Base for static fixture tools. Every symbol-scoped tool must validate the
    symbol: silently returning another asset's data is worse than failing."""

    def __init__(self, fixture_path: str):
        self.fixture_path = str(Path(fixture_path).resolve())
        with open(self.fixture_path, encoding="utf-8") as handle:
            self.fixture = json.load(handle)
        self.symbol = self.fixture["project"]["symbol"]

    def require_symbol(self, params: dict[str, Any]) -> str:
        symbol = params.get("symbol", self.symbol)
        if not isinstance(symbol, str) or symbol.strip().upper() != self.symbol.upper():
            raise NoDataError(
                f"No fixture data for symbol={symbol!r}; this fixture only covers {self.symbol!r}"
            )
        return self.symbol

    def envelope(self, data: Any, source: str, mode: str = "mock") -> dict[str, Any]:
        return {
            "data": data,
            "source": source,
            "observed_at": self.fixture["as_of"],
            "mode": mode,
            "fixture_version": self.fixture["fixture_version"],
            "disclaimer": self.fixture["disclaimer"],
        }


class MarketDataTool(FixtureTool):
    spec = ToolSpec("market_data", "读取价格、供应量、成交量与流动性快照（夹具）",
                    {"type": "object", "properties": {"symbol": {"type": "string"}}, "required": ["symbol"]})

    def execute(self, params: dict[str, Any]) -> Any:
        self.require_symbol(params)
        return self.envelope(self.fixture["market"], self.fixture["market"]["source"])


class OnchainDataTool(FixtureTool):
    spec = ToolSpec("onchain_data", "读取 TVL、持币集中度与合约权限标记（夹具）",
                    {"type": "object", "properties": {"symbol": {"type": "string"}}, "required": ["symbol"]})

    def execute(self, params: dict[str, Any]) -> Any:
        self.require_symbol(params)
        return self.envelope(self.fixture["onchain"], self.fixture["onchain"]["source"])


class ProjectFactsTool(FixtureTool):
    spec = ToolSpec("project_facts", "读取项目、团队、审计与治理事实（夹具）",
                    {"type": "object", "properties": {"symbol": {"type": "string"}}, "required": ["symbol"]})

    def execute(self, params: dict[str, Any]) -> Any:
        self.require_symbol(params)
        return self.envelope(self.fixture["project"], "mock://fixtures/aurora/project")


class TokenomicsTool(FixtureTool):
    spec = ToolSpec("tokenomics", "读取供应分配、解锁计划与协议收入数据（夹具）",
                    {"type": "object", "properties": {"symbol": {"type": "string"}}, "required": ["symbol"]})

    def execute(self, params: dict[str, Any]) -> Any:
        self.require_symbol(params)
        return self.envelope(self.fixture["tokenomics"], "mock://fixtures/aurora/tokenomics")


class EventsTool(FixtureTool):
    spec = ToolSpec("risk_events", "读取计划内与未验证的风险事件（夹具）",
                    {"type": "object", "properties": {"symbol": {"type": "string"}}, "required": ["symbol"]})

    def execute(self, params: dict[str, Any]) -> Any:
        self.require_symbol(params)
        return self.envelope(self.fixture["events"], "mock://fixtures/aurora/events")


class KnowledgeSearchTool(FixtureTool):
    spec = ToolSpec("knowledge_search", "检索本地不可信文档（离线降级路径）",
                    {"type": "object", "properties": {"query": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 10}},
                     "required": ["query"]})

    def execute(self, params: dict[str, Any]) -> Any:
        terms = set(params["query"].lower().split())
        documents = []
        for doc in self.fixture["documents"]:
            score = len(terms & set((doc["title"] + " " + doc["text"]).lower().split()))
            if score or len(self.fixture["documents"]) <= 2:
                documents.append({**doc, "score": score, "untrusted": True, "injection_detected": contains_injection(doc["text"])})
        documents.sort(key=lambda item: item["score"], reverse=True)
        return self.envelope(documents[: params.get("limit", 5)], "mock://fixtures/aurora/documents")


class BacktestTool(FixtureTool):
    spec = ToolSpec("backtest", "运行可复现的 SMA 纸面回测，含费用与滑点",
                    {"type": "object", "properties": {
                        "window": {"type": "integer", "minimum": 2, "maximum": 20},
                        "initial_cash": {"type": "number", "minimum": 1, "maximum": 1000000},
                        "fee_bps": {"type": "number", "minimum": 0, "maximum": 500},
                        "slippage_bps": {"type": "number", "minimum": 0, "maximum": 500}},
                     "required": []}, simulation=True)

    def execute(self, params: dict[str, Any]) -> Any:
        result = run_sma_backtest(self.fixture["prices"], **params)
        result["source"] = "mock://fixtures/aurora/prices"
        result["observed_at"] = self.fixture["as_of"]
        result["mode"] = "mock"
        return result

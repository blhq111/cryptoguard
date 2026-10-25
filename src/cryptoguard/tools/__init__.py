from __future__ import annotations

import json

from .base import Tool, ToolGateway, ToolSpec
from .mock import BacktestTool, EventsTool, KnowledgeSearchTool, MarketDataTool, OnchainDataTool, ProjectFactsTool, TokenomicsTool
from .web import MockWebFetchTool, MockWebSearchTool, WebFetchTool, WebSearchTool, deepseek_api_key

__all__ = [
    "Tool",
    "ToolGateway",
    "ToolSpec",
    "BacktestTool",
    "EventsTool",
    "KnowledgeSearchTool",
    "MarketDataTool",
    "OnchainDataTool",
    "ProjectFactsTool",
    "TokenomicsTool",
    "WebSearchTool",
    "WebFetchTool",
    "MockWebSearchTool",
    "MockWebFetchTool",
    "build_tools",
    "live_search_available",
    "fixture_symbol",
]


def live_search_available() -> bool:
    return bool(deepseek_api_key())


def fixture_symbol(fixture_path: str) -> str:
    """Single, explicit place where the asset identifier is resolved from local data.

    Live-data mode would replace this with a symbol-resolution service; nothing
    else in the orchestrator should reach into a tool's internals for it.
    """
    with open(fixture_path, encoding="utf-8") as handle:
        payload = json.load(handle)
    symbol = payload.get("project", {}).get("symbol")
    if not symbol:
        raise ValueError(f"Fixture has no project.symbol: {fixture_path}")
    return str(symbol)


def build_tools(fixture_path: str, live_search: bool = False) -> list[Tool]:
    """Single place that decides which tool implementations are active.

    Live tools are only reachable when explicitly enabled *and* a key exists.
    There is no code path that turns a mock into a live source by accident.
    """
    tools: list[Tool] = [
        MarketDataTool(fixture_path),
        OnchainDataTool(fixture_path),
        ProjectFactsTool(fixture_path),
        TokenomicsTool(fixture_path),
        EventsTool(fixture_path),
        KnowledgeSearchTool(fixture_path),
        BacktestTool(fixture_path),
    ]
    if live_search:
        tools.append(WebSearchTool())
        tools.append(WebFetchTool())
    else:
        tools.append(MockWebSearchTool(fixture_path))
        tools.append(MockWebFetchTool(fixture_path))
    return tools

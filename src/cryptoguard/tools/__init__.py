from __future__ import annotations

import json

from .base import Tool, ToolGateway, ToolSpec
from .live import ALL_LIVE_SOURCES, LIVE_TOOL_NAMES, build_live_tools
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
    "ALL_LIVE_SOURCES",
    "LIVE_TOOL_NAMES",
    "build_live_tools",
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


def build_tools(
    fixture_path: str,
    live_search: bool = False,
    live_sources: tuple[str, ...] | list[str] = (),
    live_mode: str = "live",
    replay_path: str | None = None,
) -> list[Tool]:
    """Single place that decides which tool implementations are active.

    Paid search still needs a key. The public structured sources do not, but
    they are registered **only** when ``live_sources`` is non-empty — which the
    orchestrator sets exclusively from ``--enable-live-data``. There is no code
    path that turns a fixture into a network call by accident.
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
    if live_sources:
        tools.extend(build_live_tools(live_sources, live_mode, replay_path))
    return tools

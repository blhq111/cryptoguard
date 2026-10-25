from __future__ import annotations

import hashlib
import json
from typing import Any

from .errors import ValidationError


def run_sma_backtest(
    prices: list[dict[str, Any]], window: int = 3, initial_cash: float = 10_000.0,
    fee_bps: float = 10.0, slippage_bps: float = 20.0,
) -> dict[str, Any]:
    """Long-only SMA demo. A close on day t-1 can only trade at day t open."""
    if not 2 <= window <= 20:
        raise ValidationError("window must be between 2 and 20")
    if len(prices) <= window:
        raise ValidationError("not enough price observations")
    if min(initial_cash, fee_bps, slippage_bps) < 0 or initial_cash <= 0:
        raise ValidationError("invalid cash or cost parameters")
    dates = [row["date"] for row in prices]
    if len(set(dates)) != len(dates) or dates != sorted(dates):
        raise ValidationError("prices must have unique, ascending dates")
    for row in prices:
        if min(float(row["open"]), float(row["close"])) <= 0:
            raise ValidationError("prices must be positive")

    cash = float(initial_cash)
    units = 0.0
    trades: list[dict[str, Any]] = []
    equity_curve: list[dict[str, Any]] = []
    total_costs = 0.0
    for index, row in enumerate(prices):
        if index >= window:
            previous_closes = [float(prices[i]["close"]) for i in range(index - window, index)]
            signal_close = float(prices[index - 1]["close"])
            sma = sum(previous_closes) / window
            target_long = signal_close > sma
            open_price = float(row["open"])
            if target_long and units == 0:
                execution_price = open_price * (1 + slippage_bps / 10_000)
                units_before = cash / (execution_price * (1 + fee_bps / 10_000))
                gross = units_before * execution_price
                fee = gross * fee_bps / 10_000
                units = units_before
                cash -= gross + fee
                total_costs += fee + units * (execution_price - open_price)
                trades.append({"side": "BUY", "signal_date": prices[index - 1]["date"], "execution_date": row["date"], "execution_price": round(execution_price, 8), "units": round(units, 8), "fee": round(fee, 8), "simulation": True})
            elif not target_long and units > 0:
                execution_price = open_price * (1 - slippage_bps / 10_000)
                gross = units * execution_price
                fee = gross * fee_bps / 10_000
                cash += gross - fee
                total_costs += fee + units * (open_price - execution_price)
                trades.append({"side": "SELL", "signal_date": prices[index - 1]["date"], "execution_date": row["date"], "execution_price": round(execution_price, 8), "units": round(units, 8), "fee": round(fee, 8), "simulation": True})
                units = 0.0
        equity_curve.append({"date": row["date"], "equity": round(cash + units * float(row["close"]), 8)})

    final_equity = equity_curve[-1]["equity"]
    peak = float(initial_cash)
    max_drawdown = 0.0
    for point in equity_curve:
        peak = max(peak, point["equity"])
        max_drawdown = min(max_drawdown, point["equity"] / peak - 1)
    result = {
        "strategy": "sma_long_only_v1", "simulation": True,
        "parameters": {"window": window, "initial_cash": initial_cash, "fee_bps": fee_bps, "slippage_bps": slippage_bps},
        "data_range": {"start": dates[0], "end": dates[-1], "observations": len(prices)},
        "execution_rule": "Signal uses closes through t-1; execution occurs at t open. No same-close execution.",
        "total_return_pct": round((final_equity / initial_cash - 1) * 100, 6),
        "max_drawdown_pct": round(max_drawdown * 100, 6),
        "total_estimated_costs": round(total_costs, 6),
        "trade_count": len(trades), "trades": trades, "equity_curve": equity_curve,
        "limitations": ["Static fictional fixture; no statistical significance or future performance claim.", "Long-only all-in strategy omits taxes, funding rates, spreads beyond configured slippage, and market impact.", "Small in-sample demonstration is not an optimized or validated strategy."],
    }
    canonical = json.dumps({"prices": prices, "result": result}, sort_keys=True, separators=(",", ":"))
    result["reproducibility_sha256"] = hashlib.sha256(canonical.encode()).hexdigest()
    return result

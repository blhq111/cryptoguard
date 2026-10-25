import json
import unittest
from pathlib import Path

from cryptoguard.backtest import run_sma_backtest
from cryptoguard.errors import ValidationError

ROOT = Path(__file__).resolve().parents[1]


class BacktestTests(unittest.TestCase):
    def setUp(self):
        self.prices = json.loads((ROOT / "examples" / "aurora_fixture.json").read_text())["prices"]

    def test_no_lookahead_and_simulation_flag(self):
        result = run_sma_backtest(self.prices)
        self.assertTrue(result["trades"])
        self.assertTrue(all(t["signal_date"] < t["execution_date"] for t in result["trades"]))
        self.assertTrue(all(t["simulation"] for t in result["trades"]))

    def test_reproducible_and_costs_change_result(self):
        first = run_sma_backtest(self.prices)
        second = run_sma_backtest(self.prices)
        costly = run_sma_backtest(self.prices, fee_bps=100, slippage_bps=100)
        self.assertEqual(first, second)
        self.assertGreater(costly["total_estimated_costs"], first["total_estimated_costs"])
        self.assertNotEqual(first["reproducibility_sha256"], costly["reproducibility_sha256"])

    def test_reject_unsorted_or_short_data(self):
        with self.assertRaises(ValidationError):
            run_sma_backtest(self.prices[:2])
        reversed_prices = list(reversed(self.prices))
        with self.assertRaises(ValidationError):
            run_sma_backtest(reversed_prices)


if __name__ == "__main__":
    unittest.main()

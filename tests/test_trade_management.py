import unittest
from unittest.mock import Mock, patch

import pandas as pd

from src.agents.trade_manager import TradeManager


class TradeManagementTests(unittest.TestCase):
    def setUp(self):
        with patch.object(TradeManager, "load_managed_positions", return_value={}):
            self.manager = TradeManager()

    def test_m5_indicators_ignore_the_forming_candle(self):
        closed = pd.DataFrame({
            "close": [100.0 + index / 10 for index in range(34)],
            "high": [101.0 + index / 10 for index in range(34)],
            "low": [99.0 + index / 10 for index in range(34)],
        })
        quote = Mock()
        calm = {"close": 103.4, "high": 104.4, "low": 102.4}
        spike = {"close": 400.0, "high": 700.0, "low": 2.0}
        quote.get_ohlcv.side_effect = [
            pd.concat([closed, pd.DataFrame([candle])], ignore_index=True)
            for candle in (calm, spike)
        ]

        first = self.manager._read_m5_structure(quote, "XAUUSD")
        second = self.manager._read_m5_structure(quote, "XAUUSD")
        self.assertIsNotNone(first)
        self.assertEqual(first, second)
        self.assertEqual(first["last_closed_close"], 103.3)
        self.assertEqual(first["atr_m5"], 2.0)

    def test_candado_rounds_toward_profit_and_checks_broker_freeze(self):
        buy = {"digits": 2, "point": 0.01, "trade_tick_size": 0.05, "bid": 102.10, "ask": 102.15}
        self.assertEqual(
            self.manager._compute_progressive_sl("BUY", 100.0, 102.10, 1.05, 2.0, buy, None),
            (101.75, "LOCK_1_2"),
        )
        sell = dict(buy, bid=97.85, ask=97.90)
        self.assertEqual(
            self.manager._compute_progressive_sl("SELL", 100.0, 97.90, 1.05, 2.0, sell, None),
            (98.25, "LOCK_1_2"),
        )
        # Cuando el freeze_level del bróker (0.81) impide llegar a +1.65R, clava el máximo SL legal permitido (98.75) bajo LOCK_1_2
        self.assertEqual(
            self.manager._compute_progressive_sl(
                "SELL", 100.0, 97.90, 1.05, 2.0, dict(sell, trade_freeze_level=80), None
            ),
            (98.75, "LOCK_1_2"),
        )

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from scripts import replay_structure as replay


START = pd.Timestamp("2026-01-01T00:00:00Z")


def candles(count=72):
    return pd.DataFrame({
        "time": pd.date_range(START, periods=count, freq=replay.M5),
        "open": 100.0, "high": 104.0, "low": 98.0, "close": 102.0, "spread": 2,
    })


def fake_detector(schedule, test):
    def analyze(m15, m5, as_of, spread):
        test.assertLessEqual(m15["time"].iat[-1] + replay.M15, as_of)
        test.assertEqual(m5["time"].iat[-1] + replay.M5, as_of)
        slot = (as_of - START) // replay.M5
        if slot not in schedule:
            return {"structure": {"state": "SIN_CAMBIO"}}
        key, direction = schedule[slot]
        return {"structure": {"state": "CONFIRMADO", "break_time": key,
                              "direction": direction, "level": 101}, "spread_atr_pct": 4.5}
    return analyze


class ReplayStructureTest(unittest.TestCase):
    def test_first_confirmation_and_bid_ask_execution(self):
        bars = candles()
        bars.loc[48, "spread"] = 3
        bars.loc[59, "spread"] = 4
        bars.loc[59, "close"] = 98
        schedule = {48: ("a", "BULLISH"), 49: ("a", "BULLISH"),
                    50: ("overlap", "BEARISH"), 54: ("b", "BEARISH")}
        with patch.object(replay, "analyze_structure", side_effect=fake_detector(schedule, self)):
            report = replay.replay(bars, point=0.1, extra_cost_bps=3)
        buy, overlap, sell = report["signals"]
        self.assertEqual(report["confirmations"], 3)
        self.assertEqual(overlap["status"], "SOLAPADA")
        self.assertEqual((buy["entry_price"], buy["exit_price"]), (100.3, 102))
        self.assertEqual((sell["entry_price"], sell["exit_price"]), (100, 98.4))
        self.assertAlmostEqual(buy["net_bps"], 10_000 * 1.7 / 100.3 - 3, places=5)
        self.assertEqual(sell["net_bps"], 157)
        self.assertEqual(buy["exit_time"], sell["entry_time"])

    def test_missing_bars_and_truncated_horizon(self):
        bars = candles().drop([48, 57])
        schedule = {48: ("no_entry", "BULLISH"), 54: ("gap", "BEARISH"),
                    68: ("short_data", "BULLISH"), 72: ("final", "BULLISH")}
        with patch.object(replay, "analyze_structure", side_effect=fake_detector(schedule, self)):
            report = replay.replay(bars, point=0.1)
        self.assertEqual([s["status"] for s in report["signals"]],
                         ["HUECO_ENTRADA", "HUECO_HORIZONTE", "SIN_HORIZONTE", "SOLAPADA"])
        self.assertIsNone(report["mean_net_bps"])
        self.assertNotIn(bars.loc[57:59, "time"].iloc[0].floor("15min"), list(replay.aggregate_m15(bars)["time"]))

    def test_final_confirmation_without_entry(self):
        with patch.object(replay, "analyze_structure",
                          side_effect=fake_detector({72: ("last", "BULLISH")}, self)):
            report = replay.replay(candles(), point=0.1)
        self.assertEqual(report["counts"]["SIN_ENTRADA"], 1)

    def test_csv_validates_timestamps_and_accepts_epoch_seconds(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "m5.csv"
            bars = candles(5)
            bars.assign(time=bars["time"].map(lambda value: int(value.timestamp()))).to_csv(path, index=False)
            self.assertEqual(replay.load_bars(path)["time"].iat[0], START)
            bars.loc[1, "time"] = bars.loc[0, "time"]
            bars.to_csv(path, index=False)
            with self.assertRaisesRegex(ValueError, "duplicados"):
                replay.load_bars(path)

    def test_real_detector_from_completed_m15_and_m5(self):
        bars = candles(75)
        bars.loc[:, replay.PRICE_COLUMNS] = [94, 99, 90, 95]
        bars.loc[[9, 30], "high"] = [110, 105]
        bars.loc[[18, 39], "low"] = [87, 84]
        bars.loc[50, replay.PRICE_COLUMNS] = [95, 108, 94, 106]
        bars.loc[51:, replay.PRICE_COLUMNS] = [106, 109, 105, 107]
        report = replay.replay(bars, point=0.1)
        self.assertEqual(report["confirmations"], 1)
        signal = report["signals"][0]
        self.assertEqual(signal["break_time"], (START + 51 * replay.M5).isoformat())
        self.assertEqual(signal["signal_time"], (START + 52 * replay.M5).isoformat())
        self.assertEqual(signal["status"], "MEDIDA")


if __name__ == "__main__":
    unittest.main()

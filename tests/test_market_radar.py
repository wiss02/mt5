from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import pandas as pd

from src.core.structure_change import analyze_structure
from src.web.mt5_service import MT5ReadService, feed_offset, rank_catalog


class MarketRadarTests(unittest.TestCase):
    def test_ranks_executable_quotes_per_unit_of_price_and_counts_exclusions(self):
        now = datetime(2026, 11, 26, 4, tzinfo=timezone.utc)
        offset = feed_offset("Vantage", now)
        self.assertEqual(offset, timedelta(hours=2))
        self.assertEqual(feed_offset("Vantage", now.replace(month=7)), timedelta(hours=3))
        self.assertEqual(feed_offset("Exness", now), timedelta())
        stamp = int((now + offset).timestamp())

        def quote(name, bid, ask, age=0, mode=4):
            return SimpleNamespace(name=name, bid=bid, ask=ask, time=stamp-age, trade_mode=mode)

        quotes = [quote("A", 1000, 1000.1), quote("B", 1, 1.001), quote("C", 1, 1),
                  quote("STALE", 1, 2, age=75), quote("FUTURE", 1, 2, age=-30),
                  quote("CLOSED", 1, 2, mode=3), quote("NO_QUOTE", 0, 0), quote("CROSSED", 2, 1)]
        report = rank_catalog(quotes, now, offset)
        self.assertEqual([r["symbol"] for r in report["rows"]], ["C", "A", "B"])
        self.assertAlmostEqual(report["rows"][1]["spread_bps"], 0.99995, places=5)
        self.assertEqual(report["excluded"], {"stale": 2, "untradable": 1, "invalid_quote": 2})
        self.assertEqual(report["total"], 8)

    def test_market_watch_cache_changes_with_account_on_same_terminal(self):
        service = MT5ReadService()
        service.connector.is_connected = True
        acct = SimpleNamespace(login=1, server="s", trade_mode=0, currency="USD", leverage=100,
                               balance=100, equity=100, margin_free=100, margin=0, margin_level=0, profit=0)
        with patch("src.web.mt5_service.mt5.terminal_info", return_value=SimpleNamespace(connected=True)), \
             patch("src.web.mt5_service.mt5.account_info", return_value=acct), \
             patch("src.web.mt5_service.mt5.symbols_get", side_effect=[
                 [SimpleNamespace(name="EURUSD")], [SimpleNamespace(name="EURUSD.sc")],
             ]):
            first = service.status()["account_context"]
            self.assertEqual(service.symbols(), ["EURUSD"])
            acct.login = 2
            self.assertNotEqual(first, service.status()["account_context"])
            self.assertEqual(service.symbols(), ["EURUSD.sc"])

    def test_requires_a_closed_retest_and_invalidates_a_lost_level(self):
        base = pd.Timestamp("2026-11-26T00:00Z")
        def frame(n, period):
            return pd.DataFrame({"time": pd.date_range(base, periods=n, freq=period),
                                 "open": 94., "high": 99., "low": 90., "close": 95.})
        m15 = frame(19, "15min")
        m15.loc[[3, 10], "high"] = [110, 105]
        m15.loc[[6, 13], "low"] = [87, 84]
        cols = ["open", "high", "low", "close"]
        m15.loc[16, cols] = [95, 108, 94, 106]
        m5 = frame(56, "5min")
        m5.loc[51:, cols] = [106, 109, 105, 107]
        def structure(minutes):
            t = (base + pd.Timedelta(minutes=minutes)).to_pydatetime()
            return analyze_structure(m15, m5, t, 0.1)["structure"]
        self.assertEqual(structure(254)["state"], "SIN_CAMBIO")
        self.assertEqual(structure(259)["state"], "RUPTURA")
        self.assertEqual(structure(260)["state"], "CONFIRMADO")
        m5.loc[52, cols] = [107, 108, 103, 104]
        self.assertEqual(structure(265)["state"], "SIN_CAMBIO")
        self.assertEqual(structure(600)["state"], "SIN_DATOS")

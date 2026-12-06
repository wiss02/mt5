"""
Pruebas unitarias completas del Bot Francotirador Macro Lead-Lag (`Nexus Gold Macro Sniper` · Puerto 8030):
1. Construcción de Canasta DXY Sintética ICE desde pares MT5 (`EURUSD`, `USDJPY`, `GBPUSD`).
2. Detección de Brecha Lead-Lag (`BULLISH_LEAD_LAG`, `BEARISH_TRAP_SPIKE`, `SAFE_HAVEN_BULL_FLOW`).
3. Jerarquía de Refugio Seguro VIX (`VIX >= 22` + caída de tasas bloquea ventas contra tendencia alcista limpia).
4. Doble Cerradura <= 2.0% en USD (DEMO) y USC Centavo (REAL) + SL >= 12x Spread + Magic #998910 aislado.
5. Aislamiento completo de `GoldMacroSniperEngine` y cierre exclusivo de posiciones de Oro.
"""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from src.core.mt5_connector import MAGIC_NUMBER_MACRO_SNIPER
from src.macro_sniper.engine import GoldMacroSniperEngine, handle_sniper_chat
from src.macro_sniper.lead_lag_engine import (
    CrossAssetLeadLagRadar,
    MacroSniperArchitect,
    MacroSniperCommittee,
)


def _series_to_ohlcv(closes: list[float], spread_wick: float = 0.35, decimals: int = 2) -> pd.DataFrame:
    t0 = int(datetime(2026, 12, 4, 13, 0, tzinfo=timezone.utc).timestamp())
    rows = []
    for i, c in enumerate(closes):
        o = closes[i - 1] if i > 0 else c
        rows.append({
            "time": t0 + i * 60,
            "open": round(o, decimals),
            "high": round(max(o, c) + spread_wick, decimals),
            "low": round(min(o, c) - spread_wick, decimals),
            "close": round(c, decimals),
            "volume": 200.0,
        })
    return pd.DataFrame(rows)


class _DummyMacroConnector:
    def __init__(self, currency: str = "USD", balance: float = 6000.0):
        self.is_connected = True
        self.active_mode = "REAL" if currency == "USC" else "DEMO"
        self.currency = currency
        self.balance = balance
        self.frames = {}
        self.ticks = {}
        self.positions = []
        self.orders_sent = []
        self.closed_tickets = []

    def get_account_summary(self):
        return {
            "login": 36465514 if self.currency == "USC" else 83132842,
            "mode": self.active_mode,
            "currency": self.currency,
            "balance": self.balance,
            "equity": self.balance,
            "free_margin": self.balance,
            "leverage": 1000,
            "server": "Vantage" if self.currency == "USC" else "Exness-Trial",
            "algo_trading_enabled": True,
        }

    def get_open_positions(self):
        return list(self.positions)

    def get_symbol_tick(self, symbol: str):
        return self.ticks.get(symbol)

    def get_recent_ticks(self, symbol: str, count: int = 100, lookback_sec: int = 60):
        return []

    def get_ohlcv(self, symbol: str, timeframe: str = "M1", count: int = 90):
        df = self.frames.get((symbol, timeframe))
        return df.tail(count).reset_index(drop=True) if df is not None else None

    def open_order(self, **kwargs):
        self.orders_sent.append(kwargs)
        return {
            "success": True,
            "ticket": 77001 + len(self.orders_sent),
            "price": kwargs.get("sl", 3750.0) + 6.0,
            "volume": kwargs.get("volume", 0.05),
        }

    def close_position(self, ticket: int, **kwargs):
        self.closed_tickets.append(ticket)
        self.positions = [p for p in self.positions if int(p["ticket"]) != int(ticket)]
        return True


class TestGoldMacroSniperBot(unittest.TestCase):
    def test_synthetic_ice_dxy_and_bullish_lead_lag_detection(self):
        radar = CrossAssetLeadLagRadar()
        # 55 barras tranquilas + en las últimas 4 barras EURUSD y GBPUSD saltan arriba y USDJPY cae fuerte,
        # mientras XAUUSD permanece rezagado plano en ~3750.0
        eur = list(np.linspace(1.0500, 1.0505, 56)) + [1.0518, 1.0532, 1.0548, 1.0562]
        gbp = list(np.linspace(1.2700, 1.2704, 56)) + [1.2720, 1.2738, 1.2755, 1.2772]
        jpy = list(np.linspace(150.50, 150.45, 56)) + [150.15, 149.85, 149.50, 149.20]
        gold = list(np.linspace(3749.5, 3750.2, 56)) + [3750.1, 3750.2, 3750.3, 3750.5]

        res = radar.compute_lead_lag(
            None,
            "XAUUSD",
            _series_to_ohlcv(gold, 0.25, 2),
            macro_snapshot={
                "dxy": {"price": 104.8, "change_pct": -0.35},
                "us10y": {"yield_pct": 4.18, "change_pct": -0.55},
                "vix": {"level": 17.2, "change_pct": 1.0, "regime": "NORMAL"},
            },
            preloaded_basket_m1={
                "EURUSD": _series_to_ohlcv(eur, 0.0001, 5),
                "GBPUSD": _series_to_ohlcv(gbp, 0.0001, 5),
                "USDJPY": _series_to_ohlcv(jpy, 0.02, 3),
            },
        )
        self.assertTrue(res["success"])
        self.assertIn("MT5_ICE_SYNTH", res["dxy_source"])
        self.assertLess(res["dxy_z_3m"], -1.2)
        self.assertLess(res["yield_z_3m"], -1.2)
        self.assertGreater(res["lead_lag_gap_sigma"], 1.10)
        self.assertGreater(res["macro_fair_pressure"], 40.0)
        self.assertEqual(res["divergence_state"], "BULLISH_LEAD_LAG")

    def test_safe_haven_vix_shield_blocks_sell_against_clean_bull_gold_trend(self):
        arch = MacroSniperArchitect(risk_pct=2.0, profile="balanced")
        comm = MacroSniperCommittee(risk_pct=2.0)
        now = datetime.now(timezone.utc)
        tick = {
            "symbol": "XAUUSD",
            "bid": 3780.00,
            "ask": 3780.20,
            "spread_pips": 2.0,
            "digits": 2,
            "point": 0.01,
            "pip_size": 0.10,
            "time": now,
            "time_utc": now,
            "trade_tick_size": 0.01,
            "trade_tick_value": 1.0,
            "trade_tick_value_loss": 1.0,
            "volume_min": 0.01,
            "volume_max": 100.0,
            "volume_step": 0.01,
        }
        acct = {"login": 83132842, "mode": "DEMO", "currency": "USD", "balance": 5800.0, "equity": 5800.0, "free_margin": 5800.0, "leverage": 2000}
        liq = {
            "success": True,
            "symbol": "XAUUSD",
            "digits": 2,
            "point": 0.01,
            "pip_size": 0.10,
            "current_price": 3780.0,
            "m1_last_close": 3780.0,
            "m1_closed_bull": True,
            "m1_closed_bear": False,
            "ema9_m1": 3779.2,
            "ema21_m1": 3778.0,
            "ema21_m5": 3775.0,
            "m5_trend": "BULLISH",
            "macro_bias": "BULLISH",
            "eff_adx": 29.0,
            "atr_m1": 2.5,
            "atr_m5": 6.0,
            "swing_low_m1": 3774.5,
            "swing_low_m5": 3772.5,
            "swing_high_m1": 3784.0,
            "swing_high_m5": 3786.0,
            "pdh": 3798.0,
            "pdl": 3755.0,
            "range_pos_pct": 64.0,
            "micro_sweep": "NONE",
            "upper_magnets": [(3798.0, "PDH")],
            "lower_magnets": [(3755.0, "PDL")],
            "price_a": 3774.5,
            "price_b": 3798.0,
            "magnet_label": "PDH",
        }
        lead_lag_safe_haven = {
            "success": True,
            "dxy_source": "MT5_ICE_SYNTH (EURUSD+USDJPY)",
            "dxy_z_3m": 0.25,
            "dxy_z_5m": 0.20,
            "yield_z_3m": -1.10,
            "us10y_yield_pct": 4.05,
            "us10y_change_pct": -0.80,
            "vix_level": 27.5,
            "vix_regime": "FEAR_SAFE_HAVEN",
            "safe_haven_active": True,
            "gold_z_3m": 0.40,
            "gold_z_5m": 0.55,
            "lead_lag_gap_sigma": 0.70,
            "macro_fair_pressure": 38.0,
            "divergence_state": "SAFE_HAVEN_BULL_FLOW",
            "narrative_es": "Flujo refugio activo.",
        }
        flow = {"tick_delta_pct": 14.0, "current_spread_pips": 2.0}

        # Intentar forzar SELL debe ser bloqueado por SAFE_HAVEN_SHIELD
        sell_blk = arch.design_macro_entry("XAUUSD", tick, flow, liq, lead_lag_safe_haven, acct, action="SELL")
        self.assertFalse(sell_blk["success"])
        self.assertEqual(sell_blk["setup_name"], "SAFE_HAVEN_SHIELD")

        # En modo automático detecta SAFE_HAVEN_FLOW_BREAKOUT BUY con riesgo <= 2.0%
        buy_ok = arch.design_macro_entry("XAUUSD", tick, flow, liq, lead_lag_safe_haven, acct)
        self.assertTrue(buy_ok["success"], buy_ok.get("error"))
        self.assertEqual(buy_ok["action"], "BUY")
        self.assertEqual(buy_ok["setup_name"], "SAFE_HAVEN_FLOW_BREAKOUT")
        self.assertLessEqual(buy_ok["lot_details"]["actual_risk_pct"], 2.0)

        verdict = comm.evaluate("XAUUSD", tick, lead_lag_safe_haven, liq, buy_ok, acct, [])
        self.assertTrue(verdict["approved"])
        self.assertEqual(verdict["verdict"], "BUY")

    def test_engine_execution_magic_998910_cent_sl_and_gold_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = _DummyMacroConnector(currency="USC", balance=15000.0)
            now = datetime.now(timezone.utc)
            eur = list(np.linspace(1.0500, 1.0504, 86)) + [1.0520, 1.0538, 1.0556, 1.0575]
            jpy = list(np.linspace(150.20, 150.15, 86)) + [149.85, 149.50, 149.15, 148.80]
            gold = list(np.linspace(3740.0, 3746.0, 86)) + [3745.8, 3746.0, 3746.2, 3746.9]

            for sym, s_vals, w, dec in (
                ("XAUUSD", gold, 0.45, 2),
                ("EURUSD", eur, 0.00015, 5),
                ("USDJPY", jpy, 0.02, 3),
            ):
                conn.frames[(sym, "M1")] = _series_to_ohlcv(s_vals, w, dec)
            conn.frames[("XAUUSD", "M5")] = _series_to_ohlcv(list(np.linspace(3732.0, 3746.9, 80)), 0.9, 2)
            conn.frames[("XAUUSD", "M15")] = _series_to_ohlcv(list(np.linspace(3720.0, 3755.0, 60)), 1.5, 2)
            conn.frames[("XAUUSD", "H1")] = _series_to_ohlcv(list(np.linspace(3705.0, 3758.0, 60)), 2.5, 2)

            conn.ticks["XAUUSD"] = {
                "symbol": "XAUUSD",
                "bid": 3746.80,
                "ask": 3747.15,  # $0.35 Cent spread -> SL >= $4.20 (>= 12x spread, piso 48 pips = $4.80)
                "spread_pips": 3.5,
                "digits": 2,
                "point": 0.01,
                "pip_size": 0.10,
                "time": now,
                "time_utc": now,
                "trade_tick_size": 0.01,
                "trade_tick_value": 1.0,
                "trade_tick_value_loss": 1.0,
                "volume_min": 0.01,
                "volume_max": 100.0,
                "volume_step": 0.01,
            }
            conn.positions = [
                {"ticket": 501, "symbol": "BTCUSD", "type": "SELL", "volume": 0.02, "profit": -10.0, "magic": 998877}
            ]

            eng = GoldMacroSniperEngine(
                connector=conn,
                risk_pct=2.0,
                profile="balanced",
                state_file=Path(tmp) / "sniper_state.json",
                journal_db_path=Path(tmp) / "sniper.duckdb",
                managed_file=Path(tmp) / "sniper_managed.json",
            )

            # Ejecución envía MAGIC_NUMBER_MACRO_SNIPER (998910) y respeta riesgo <= 2.0% en USC (aislado del reloj NY rollover)
            with patch("src.macro_sniper.engine._is_daily_rollover_blackout", return_value=(False, "")):
                exec_res = eng.execute_sniper(action="BUY", risk_pct=2.0)
            self.assertTrue(exec_res["success"], exec_res.get("error"))
            self.assertEqual(conn.orders_sent[-1]["magic"], MAGIC_NUMBER_MACRO_SNIPER)
            self.assertGreaterEqual(round(exec_res["entry_price"] - exec_res["sl"], 2), 4.80)

            # Cierre jamás cierra BTCUSD
            blk_btc = eng.close_gold_positions(ticket=501)
            self.assertFalse(blk_btc["success"])
            self.assertIn("ORO", blk_btc["message"].upper())

            # Chat bloquea órdenes sobre otros activos pero responde consultas de DXY/US10Y/Oro
            chat_file = Path(tmp) / "sniper_chat.json"
            r_blk = handle_sniper_chat(eng, "compra petroleo USOIL ahora", chat_file=chat_file)
            self.assertIn("Exclusivo ORO", r_blk)
            r_ok = handle_sniper_chat(eng, "como va la divergencia DXY y US10Y con el oro", chat_file=chat_file)
            self.assertIn("Lead-Lag XAUUSD", r_ok)


if __name__ == "__main__":
    unittest.main()

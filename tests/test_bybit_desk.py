import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pandas as pd

from src.bybit_desk.ambush_swarm_ai import AmbushSwarmAI
from src.bybit_desk.connector_v5 import quantize_step
from src.bybit_desk.quantum_orderbook_engine import (
    QuantumOrderBookEngine,
    kolmogorov_barrier_win_prob,
)
from src.bybit_desk.risk_and_trade_manager import (
    BybitCleanTradeManager,
    BybitRiskGuardian,
)


class BybitQuantumDeskTests(unittest.TestCase):
    def test_quantize_step_and_micro_account_40_and_100_usdt_sizing(self):
        guardian = BybitRiskGuardian(max_risk_pct=2.0, max_leverage=4.0)

        sol_spec = {
            "symbol": "SOLUSDT",
            "qty_step": "0.1",
            "qty_step_f": 0.1,
            "min_qty": 0.1,
            "min_notional": 5.0,
            "tick_size": "0.01",
            "tick_size_f": 0.01,
        }
        # Cuenta espejo de $40 USDT -> riesgo máximo estricto = $0.80 USDT incluyendo comisiones
        res_40 = guardian.size_and_validate(
            symbol="SOLUSDT",
            action="LONG",
            entry_price=60.00,
            sl_price=59.25,
            tp_price=61.60,
            spec=sol_spec,
            wallet_equity=100.0,
            mirror_capital_usdt=40.0,
            open_positions=[],
        )
        self.assertTrue(res_40["approved"], res_40)
        self.assertLessEqual(res_40["actual_risk_usdt"], 0.8001)
        self.assertLessEqual(res_40["actual_risk_pct"], 2.0001)
        self.assertLessEqual(res_40["effective_leverage"], 4.0001)
        self.assertGreaterEqual(res_40["notional_usd"], 5.0)

        # En $40 USDT, BTCUSDT con salto mínimo 0.001 ($47.43) y SL 2.5% ($1.18 + fee > $0.80) se bloquea solo
        btc_spec = {
            "symbol": "BTCUSDT",
            "qty_step": "0.001",
            "qty_step_f": 0.001,
            "min_qty": 0.001,
            "min_notional": 5.0,
            "tick_size": "0.1",
            "tick_size_f": 0.1,
        }
        btc_40 = guardian.size_and_validate(
            symbol="BTCUSDT",
            action="LONG",
            entry_price=47500.0,
            sl_price=46300.0,
            tp_price=50100.0,
            spec=btc_spec,
            wallet_equity=100.0,
            mirror_capital_usdt=40.0,
            open_positions=[],
        )
        self.assertFalse(btc_40["approved"])

        # Pero en cuenta de $100 USDT (1R = $2.00), BTCUSDT 0.001 SÍ entra respetando <= 2.0%
        btc_100 = guardian.size_and_validate(
            symbol="BTCUSDT",
            action="LONG",
            entry_price=47500.0,
            sl_price=46300.0,
            tp_price=50100.0,
            spec=btc_spec,
            wallet_equity=100.0,
            mirror_capital_usdt=100.0,
            open_positions=[],
        )
        self.assertTrue(btc_100["approved"], btc_100)
        self.assertEqual(btc_100["qty"], 0.001)
        self.assertLessEqual(btc_100["actual_risk_usdt"], 2.0001)

    def test_crypto_beta_shield_blocks_third_same_direction_position(self):
        guardian = BybitRiskGuardian(max_risk_pct=2.0, max_same_direction=2)
        spec = {"qty_step": "1", "min_qty": 1.0, "min_notional": 5.0, "tick_size": "0.0001"}
        open_pos = [
            {"symbol": "SOLUSDT", "action": "LONG"},
            {"symbol": "ETHUSDT", "action": "LONG"},
        ]
        blocked = guardian.size_and_validate(
            symbol="XRPUSDT",
            action="LONG",
            entry_price=0.80,
            sl_price=0.79,
            tp_price=0.822,
            spec=spec,
            wallet_equity=100.0,
            open_positions=open_pos,
        )
        self.assertFalse(blocked["approved"])
        self.assertIn("Escudo Correlación Beta", blocked["reason"])

    def test_quantum_orderbook_engine_approves_clean_trend_and_blocks_accumulation(self):
        engine = QuantumOrderBookEngine()
        # Tendencia limpia persistente con apoyo de ballenas L2
        n = 90
        px = np.linspace(55.0, 61.5, n) + np.sin(np.arange(n) * 0.3) * 0.06
        df_trend = pd.DataFrame({
            "open": px - 0.08,
            "high": px + 0.16,
            "low": px - 0.14,
            "close": px,
            "volume": np.full(n, 5000.0),
            "turnover": np.full(n, 300_000.0),
        })
        # Ajuste para no quedar pegado en extremo >88% sin retroceso suave
        df_trend.loc[df_trend.index[-4:], "high"] = 62.4
        res = engine.analyze_market(
            symbol="SOLUSDT",
            ticker={"last_price": 61.4, "spread_bps": 1.2, "funding_rate_bps": -1.1, "open_interest_usd": 2e8},
            df_m5=df_trend,
            df_m15=df_trend,
            df_h1=df_trend,
            orderbook={"mid_price": 61.4, "obi_5_pct": 38.0, "obi_25_pct": 42.0, "micro_shift_bps": 1.4, "spread_bps": 1.2},
            trade_flow={"aggressor_delta_pct": 35.0},
        )
        self.assertTrue(res["success"])
        self.assertEqual(res["candidate_action"], "LONG")
        self.assertTrue(res["math_approved"], res)
        self.assertGreater(res["expected_net_r"], 0.30)
        self.assertIn("ofi_pct", res)
        self.assertIn("vpin", res)
        self.assertIn("kyle_lambda", res)
        self.assertIn("hawkes_intensity", res)
        self.assertIn("ou_theta", res)
        self.assertLessEqual(res["kelly_risk_pct"], 2.0)
        self.assertGreater(res["kelly_risk_pct"], 0.0)
        self.assertGreater(kolmogorov_barrier_win_prob(drift_bps_per_bar=8.0, sigma_bps_per_bar=15.0, sl_dist_bps=80.0, tp_dist_bps=165.0), 0.34)

    def test_ambush_swarm_enforces_strict_85_floor_and_bear_high_veto(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_bridge = MagicMock()
            # Caso 1: BearCritic marca HIGH -> VETO obligatorio aunque Commander intente aprobar con 90
            fake_bridge.invoke_with_fallback.side_effect = [
                {"success": True, "model_label": "Claude Opus 5.5", "tokens": 500, "elapsed_sec": 2.0,
                 "text": '{"trap_detected": true, "severity": "HIGH", "critique": "Muro ballena en 62.0 a 0.4R"}'},
                {"success": True, "model_label": "Gemini 4 Neon", "tokens": 500, "elapsed_sec": 2.0,
                 "text": '{"verdict": "ARM_AMBUSH", "confidence": 90, "ambush_zone_low": 60.5, "ambush_zone_high": 61.5, "optimal_tp_ratio": 2.08, "commander_thesis": "Intento"}'},
            ]
            swarm = AmbushSwarmAI(ambush_file=Path(tmp) / "amb.json", bridge=fake_bridge)
            dossier = {"symbol": "SOLUSDT", "candidate_action": "LONG", "live_price": 61.0, "atr_m5": 0.4, "math_approved": True, "quant_score": 84, "tp_ratio": 2.08}
            card_veto = swarm.run_synchronous_audit(dossier)
            self.assertEqual(card_veto["status"], "VETOED")
            self.assertFalse(swarm.check_instant_execution_authorization(dossier)["authorized"])

            # Caso 2: BearCritic LOW + Commander 89% -> AMBUSH_ARMED y disparo instantáneo en < 1ms
            fake_bridge.invoke_with_fallback.side_effect = [
                {"success": True, "model_label": "Claude Opus 5.5", "tokens": 500, "elapsed_sec": 2.0,
                 "text": '{"trap_detected": false, "severity": "LOW", "critique": "Pista limpia sin muros L2"}'},
                {"success": True, "model_label": "Gemini 4 Neon", "tokens": 500, "elapsed_sec": 2.0,
                 "text": '{"verdict": "ARM_AMBUSH", "confidence": 89, "ambush_zone_low": 60.5, "ambush_zone_high": 61.5, "optimal_tp_ratio": 2.1, "commander_thesis": "Emboscada limpia"}'},
            ]
            card_ok = swarm.run_synchronous_audit(dossier)
            self.assertEqual(card_ok["status"], "AMBUSH_ARMED")
            auth = swarm.check_instant_execution_authorization(dossier)
            self.assertTrue(auth["authorized"])
            self.assertEqual(auth["source"], "AI_AMBUSH_INSTANT")

    def test_clean_trade_manager_breakeven_and_direct_1_to_2_cashout(self):
        with tempfile.TemporaryDirectory() as tmp:
            mgr = BybitCleanTradeManager(managed_file=Path(tmp) / "mgr.json")
            conn = MagicMock()
            conn.active_mode = "DEMO"
            conn.get_symbol_spec.return_value = {"tick_size": "0.01", "tick_size_f": 0.01}
            conn.modify_position_stops.return_value = (True, "OK")
            conn.close_position_market.return_value = (True, "ORD-1")

            mgr.register_entry(
                mode="DEMO", symbol="SOLUSDT", action="LONG",
                entry_price=60.00, sl_price=59.00, tp_price=62.08, trade_style="DIRECT_1_TO_2",
            )
            # +1.45R -> mueve SL a Break-Even limpio (> 60.00)
            acts_be = mgr.monitor_and_manage(
                conn,
                [{"symbol": "SOLUSDT", "action": "LONG", "size": 1.5, "entry_price": 60.00, "sl": 59.00, "tp": 62.08, "position_idx": 0}],
                tickers={"SOLUSDT": {"bid": 61.45, "ask": 61.46}},
            )
            self.assertEqual(len(acts_be), 1)
            self.assertIn("BREAK-EVEN", acts_be[0])

            # +2.08R -> cobra 100% directo
            acts_tp = mgr.monitor_and_manage(
                conn,
                [{"symbol": "SOLUSDT", "action": "LONG", "size": 1.5, "entry_price": 60.00, "sl": 60.16, "tp": 62.08, "position_idx": 0}],
                tickers={"SOLUSDT": {"bid": 62.08, "ask": 62.09}},
            )
            self.assertEqual(len(acts_tp), 1)
            self.assertIn("COBRO DIRECTO 1:2", acts_tp[0])


if __name__ == "__main__":
    unittest.main()

"""
Pruebas unitarias de `Nexus Gold v4+ Institutional Pro` (Puerto 8040 · Magic #998920):
1. Flujo Agresor Bid/Ask + Aceleración 2da Derivada (aprueba aceleración real, rechaza frenado).
2. Muros Psicológicos de $10 y $50 (bloquea entrada pegada al muro, aprueba ruptura confirmada).
3. Seguridad en cuentas Centavo USC (Vantage REAL) con SL >= 12x Spread y riesgo <= 2.0% exacto (cero bug x100).
4. Pirámide de Riesgo Cero (Free-Roll): bloquea Capa 2 si Capa 1 aún arriesga capital y la habilita solo cuando SL de Capa 1 ya está en ganancia.
"""

from __future__ import annotations

import tempfile
import unittest
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from src.core.mt5_connector import MAGIC_NUMBER_V4_PRO
from src.v4_pro.orchestrator import GoldV4ProOrchestrator
from src.v4_pro.smart_v4_engine import (
    SmartV4Architect,
    SmartV4OrderFlowSensor,
    V4MicroTick,
    V4PlusConfig,
    check_round_number_walls,
    first_passage_tp_probability,
    fractional_kelly_risk_pct,
    hurst_and_ou_speed,
    kalman_kinematic_filter,
)


class TestV4PlusInstitutionalPro(unittest.TestCase):
    def test_orderflow_acceleration_and_round_walls(self):
        cfg = V4PlusConfig()
        sensor = SmartV4OrderFlowSensor(cfg)

        # 1. Impulso real que acelera en la segunda mitad subiendo el Bid con spread de $0.24 (funciona en Exness/Vantage!)
        ring_ok = deque()
        for i in range(10):
            b = 3742.00 + sum(0.05 if k < 5 else 0.09 for k in range(i))
            ring_ok.append(V4MicroTick(ts=1000.0 + i * 0.30, bid=b, ask=b + 0.24))
        res_ok = sensor.analyze(ring_ok, {"bid": ring_ok[-1].bid, "ask": ring_ok[-1].ask})
        self.assertEqual(res_ok["direction"], 1)
        self.assertEqual(res_ok["reason"], "OK")
        self.assertGreaterEqual(res_ok["accel_ratio"], 1.0)

        # 2. Impulso que se frena en la punta -> rechazado con explicación clara
        ring_exh = deque()
        for i in range(10):
            b = 3742.00 + sum(0.12 if k < 5 else 0.01 for k in range(i))
            ring_exh.append(V4MicroTick(ts=1000.0 + i * 0.30, bid=b, ask=b + 0.24))
        res_exh = sensor.analyze(ring_exh, {"bid": ring_exh[-1].bid, "ask": ring_exh[-1].ask})
        self.assertEqual(res_exh["direction"], 0)
        self.assertEqual(res_exh["reason"], "desaceleracion_agotamiento")

        # 3. Muro de $50 en $3750.00 bloquea compra a $3748.50 (a solo $1.50 < $2.10), pero aprueba en $3750.80 tras romperlo
        ok_blocked, w_blk = check_round_number_walls(1, 3748.50, 22.0, cfg)
        self.assertFalse(ok_blocked)
        self.assertTrue(w_blk["is_major_50_wall"])

        ok_broke, w_brk = check_round_number_walls(1, 3750.80, 24.0, cfg)
        self.assertTrue(ok_broke)
        self.assertTrue(w_brk["just_broke_prev_wall"])

    def test_cent_account_usc_safe_lot_and_free_roll_pyramid_rule(self):
        arch = SmartV4Architect(risk_pct=2.0)
        now = datetime.now(timezone.utc)
        tick_usc = {
            "symbol": "XAUUSD.sc",
            "bid": 3751.00,
            "ask": 3751.32,  # Spread Cent $0.32 (el v4 viejo se bloqueaba en $0.16 y tenía bug x100 de lotes!)
            "spread_pips": 3.2,
            "digits": 2,
            "point": 0.01,
            "pip_size": 0.10,
            "time": now,
            "time_utc": now,
            "trade_tick_size": 0.01,
            "trade_tick_value": 1.0,       # En USC Centavo: 1 tick ($0.01) en 1.0 lote = 1 USC (no $1 USD!)
            "trade_tick_value_loss": 1.0,
            "volume_min": 0.01,
            "volume_max": 100.0,
            "volume_step": 0.01,
        }
        acct_usc = {
            "login": 36465514,
            "mode": "REAL",
            "currency": "USC",
            "balance": 10000.0,  # 10,000 USC = $100 USD -> 2% riesgo = 200 USC ($2.00 USD)
            "equity": 10000.0,
            "free_margin": 10000.0,
            "leverage": 1000,
        }
        liq = {
            "success": True,
            "symbol": "XAUUSD.sc",
            "digits": 2,
            "point": 0.01,
            "pip_size": 0.10,
            "m5_trend": "BULLISH",
            "macro_bias": "BULLISH",
            "eff_adx": 26.0,
            "range_pos_pct": 58.0,
            "micro_sweep": "NONE",
            "ema9_m1": 3750.6,
            "ema21_m1": 3749.4,
            "vwap_m1": 3748.8,
            "atr_m1": 2.2,
            "atr_m5": 5.5,
            "micro_swing_low_5m1": 3747.0,
            "swing_low_m1": 3746.5,
            "micro_swing_high_5m1": 3753.0,
            "swing_high_m1": 3754.0,
        }
        orderflow = {"direction": 1, "move_usd": 0.95, "efficiency": 0.78, "aggressor_ratio": 0.72, "accel_ratio": 1.25, "spread_usd": 0.32, "reason": "OK"}

        dec = arch.evaluate_v4_opportunity("XAUUSD.sc", tick_usc, orderflow, liq, acct_usc, [])
        self.assertTrue(dec["approved"], dec.get("plain_es"))
        self.assertGreaterEqual(dec["sl_usd"], 4.00)  # Jamás el SL roto de $1.20
        self.assertLessEqual(dec["lot_details"]["actual_risk_amount"], 200.0)  # <= 200 USC (2% exacto de 10,000 USC!)

        # Verificar regla de Pirámide de Riesgo Cero en GoldV4ProOrchestrator
        with tempfile.TemporaryDirectory() as tmp:
            orch = GoldV4ProOrchestrator(state_file=Path(tmp) / "s.json", managed_file=Path(tmp) / "m.json")
            # Si Capa 1 tiene SL todavía debajo de la entrada (en riesgo), NO permite Capa 2
            pos_at_risk = [{"ticket": 1, "symbol": "XAUUSD.sc", "type": "BUY", "price_open": 3745.0, "sl": 3740.0, "magic": MAGIC_NUMBER_V4_PRO}]
            can_l2_no, _, _ = orch._compute_pyramid_eligibility(pos_at_risk, {"bid": 3752.0, "ask": 3752.3})
            self.assertFalse(can_l2_no)

            # Cuando Capa 1 YA subió su SL por encima de su entrada (3745.8 > 3745.0) y lleva >= $5.50 a favor -> HABILITA Capa 2 Free-Roll!
            pos_locked = [{"ticket": 1, "symbol": "XAUUSD.sc", "type": "BUY", "price_open": 3745.0, "sl": 3745.8, "magic": MAGIC_NUMBER_V4_PRO}]
            can_l2_yes, l_idx, _ = orch._compute_pyramid_eligibility(pos_locked, {"bid": 3751.5, "ask": 3751.8})
            self.assertTrue(can_l2_yes)
            self.assertEqual(l_idx, 1)

    def test_stochastic_math_kalman_hurst_kolmogorov_and_kelly(self):
        import numpy as np

        # 1. Filtro de Kalman 2D detecta velocidad positiva en tendencia alcista
        trend_px = np.linspace(3750.0, 3768.0, 35)
        kf = kalman_kinematic_filter(trend_px, obs_noise_std=0.30)
        self.assertGreater(kf["kalman_vel"], 0.40)
        self.assertGreater(kf["kalman_vel_z"], 1.5)

        # 2. Exponente de Hurst distingue tendencia persistente (H > 0.55) vs serrucho alternante (H < 0.45)
        h_trend = hurst_and_ou_speed(trend_px, eq_mean=3759.0)
        osc_px = np.array([3750.0 + (1.8 if i % 2 == 0 else -1.8) for i in range(40)], dtype=float)
        h_osc = hurst_and_ou_speed(osc_px, eq_mean=3750.0)
        self.assertGreater(h_trend["hurst"], 0.55)
        self.assertLess(h_osc["hurst"], 0.45)

        # 3. Probabilidad exacta de Primera Pasada de Kolmogorov para barreras 1:2 (SL=5, TP=10)
        p_zero = first_passage_tp_probability(drift_per_min=0.0, sigma_per_min=1.5, sl_dist=5.0, tp_dist=10.0)
        p_pos = first_passage_tp_probability(drift_per_min=0.35, sigma_per_min=1.2, sl_dist=5.0, tp_dist=10.0)
        p_neg = first_passage_tp_probability(drift_per_min=-0.35, sigma_per_min=1.2, sl_dist=5.0, tp_dist=10.0)
        self.assertAlmostEqual(p_zero, 1.0 / 3.0, places=2)
        self.assertGreater(p_pos, 0.65)
        self.assertLess(p_neg, 0.15)

        # 4. Kelly Fraccional jamás supera 2.0% incluso con p=90%
        alloc_high, kelly_raw = fractional_kelly_risk_pct(win_prob=0.90, net_reward_r=2.0, max_risk_pct=2.0)
        alloc_bad, _ = fractional_kelly_risk_pct(win_prob=0.25, net_reward_r=2.0, max_risk_pct=2.0)
        self.assertEqual(alloc_high, 2.0)
        self.assertGreater(kelly_raw, 70.0)
        self.assertEqual(alloc_bad, 0.0)

    def test_v4_math_precision_unlocks_immediately_on_confirmed_kalman_reversal_after_sl(self):
        arch = SmartV4Architect(risk_pct=2.0)
        now = datetime.now(timezone.utc)
        tick_usc = {
            "symbol": "XAUUSD.pc",
            "bid": 3751.40,
            "ask": 3751.52,
            "spread_pips": 1.2,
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
        acct_usc = {"login": 22779230, "mode": "REAL", "currency": "USC", "balance": 2580.0, "equity": 2580.0, "free_margin": 2580.0, "leverage": 1000}
        liq_base = {
            "success": True,
            "symbol": "XAUUSD.pc",
            "digits": 2,
            "point": 0.01,
            "pip_size": 0.10,
            "m5_trend": "BULLISH",
            "macro_bias": "BULLISH",
            "eff_adx": 25.5,
            "range_pos_pct": 48.0,
            "micro_sweep": "BULLISH_SWEEP",
            "m1_closed_bull": False,
            "ema9_m1": 3752.10,  # Precio aún debajo de EMA9 y sin vela alcista cerrada ni agresor suficiente
            "ema21_m1": 3752.80,
            "vwap_m1": 3750.0,
            "atr_m1": 2.0,
            "atr_m5": 5.0,
            "micro_swing_low_5m1": 3746.8,
            "swing_low_m1": 3746.5,
            "micro_swing_high_5m1": 3754.0,
            "swing_high_m1": 3755.0,
        }
        # 1) A los 25s de un SL, si Kalman aún cae (ema9 < ema21) y agresor es débil -> BLOQUEA cuchillo
        dec_knife = arch.evaluate_v4_opportunity(
            "XAUUSD.pc",
            tick_usc,
            {"direction": 1, "move_usd": 0.60, "efficiency": 0.60, "aggressor_ratio": 0.57, "accel_ratio": 0.90, "spread_usd": 0.12, "reason": "OK"},
            dict(liq_base, micro_sweep="NONE"),
            acct_usc,
            [],
            last_exit_context={"action": "BUY", "exit_price": 3748.0, "age_sec": 25.0, "outcome": "LOSS"},
        )
        self.assertFalse(dec_knife["approved"])
        self.assertEqual(dec_knife["reason_code"], "anti_cuchillo_matematico_post_sl")

        # 2) A los mismos 25s (SIN esperar 5m ni 30m), cuando Kalman vira positivo + cierra M1 sobre EMA9 + agresor >= 60% + Kolmogorov positivo -> APRUEBA ENTRADA PRECISA!
        liq_confirmed = dict(liq_base, m1_closed_bull=True, ema9_m1=3750.90, ema21_m1=3749.70)
        dec_precise = arch.evaluate_v4_opportunity(
            "XAUUSD.pc",
            tick_usc,
            {"direction": 1, "move_usd": 0.95, "efficiency": 0.78, "aggressor_ratio": 0.72, "accel_ratio": 1.25, "spread_usd": 0.12, "reason": "OK"},
            liq_confirmed,
            acct_usc,
            [],
            last_exit_context={"action": "BUY", "exit_price": 3748.0, "age_sec": 25.0, "outcome": "LOSS"},
        )
        self.assertTrue(dec_precise["approved"], dec_precise.get("plain_es"))
        self.assertGreaterEqual(dec_precise["math_telemetry"]["expected_value_r"], 0.42)

        # 3) Escudo FOMC de 0ms en GoldV4ProOrchestrator: bloquea 1 min antes del impacto, destraba a los +2.5m con spread limpio
        with tempfile.TemporaryDirectory() as tmp:
            orch = GoldV4ProOrchestrator(state_file=Path(tmp) / "s2.json", managed_file=Path(tmp) / "m2.json")
            orch.macro_snapshot = {"news": {"high_impact_events": [{"title": "Federal Funds Rate", "minutes_to_event": 1.2}]}}
            blk_pre, msg_pre, prot_title = orch.check_macro_shock_gate({"bid": 3780.00, "ask": 3780.12})
            self.assertTrue(blk_pre)
            self.assertIn("Federal Funds Rate", msg_pre)
            self.assertEqual(prot_title, "Federal Funds Rate")

            orch.macro_snapshot = {"news": {"high_impact_events": [{"title": "Federal Funds Rate", "minutes_to_event": -2.5}]}}
            blk_post_clean, _, _ = orch.check_macro_shock_gate({"bid": 3780.00, "ask": 3780.15})
            self.assertFalse(blk_post_clean)

            blk_post_wide, _, _ = orch.check_macro_shock_gate({"bid": 3780.00, "ask": 3780.40})
            self.assertTrue(blk_post_wide)


if __name__ == "__main__":
    unittest.main()

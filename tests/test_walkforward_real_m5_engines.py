"""
Pruebas deterministas de los motores Walk-Forward M5 de Producción para Cuenta REAL (USC / REAL):
1. 8040 v4+ Quantum Math Pro (`V4M_4H_TRAP_KOLMOGOROV` & `V4M_HTF_RIBBON_PULLBACK`, SL >= $5.50, BE 1.35R, 1 tiro por vela M5).
2. 8020 HFT Killzone (`HFT_KILLZONE_BREAKOUT_RUNNER` & `HFT_6H_LIQUIDITY_SWEEP` + aprobación de 5 nodos `HFTCommittee`).
3. 8030 Macro DXY Sniper (`MACRO_DXY_CONFIRMED_TRAP` con DXY Z15 + EMA20 bps, incluso con alerta pre-evento fuera de bloqueo).
4. 8000 Sala Multi-Activo (`SupremeDirector` bloqueo FX contra-H1 en GBPUSD/USDJPY/EURUSD medio rango en REAL).
"""

from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from src.agents.supreme_director import SupremeDirector
from src.hft.hft_committee import HFTCommittee
from src.hft.microstructure_engine import HFTEntryArchitect
from src.macro_sniper.lead_lag_engine import MacroSniperArchitect, MacroSniperCommittee
from src.v4_pro.smart_v4_engine import SmartV4Architect


def _gold_tick_usc(bid: float, spread: float = 0.12, broker_time: int = 1796825100) -> dict:
    return {
        "symbol": "XAUUSD.pc",
        "bid": bid,
        "ask": round(bid + spread, 2),
        "broker_time": broker_time,
        "spread_pips": round(spread / 0.10, 2),
        "pip_size": 0.10,
        "digits": 2,
        "point": 0.01,
        "volume_min": 0.01,
        "volume_max": 500.0,
        "volume_step": 0.01,
        "trade_tick_size": 0.01,
        "trade_tick_value": 1.0,
        "trade_tick_value_loss": 1.0,
        "trade_contract_size": 1.0,
        "trade_stops_level": 15,
        "trade_freeze_level": 0,
    }


def _base_m5_liq(
    *,
    c_closed: float = 3762.40,
    m5_closed_ts: int = 1796825100,
    m5_age_sec: int = 4,
    m5_broker_min: int = 840,
) -> dict:
    return {
        "success": True,
        "symbol": "XAUUSD.pc",
        "digits": 2,
        "point": 0.01,
        "pip_size": 0.10,
        "current_price": c_closed,
        "vwap_m1": c_closed + 3.0,
        "atr_m1": 1.8,
        "atr_m5": 5.4,
        "adx_m5": 23.0,
        "adx_m15": 24.0,
        "adx_m15_closed": 24.0,
        "eff_adx": 24.0,
        "range_pos_pct": 18.0,
        "m5_trend": "BULLISH",
        "macro_bias": "BULLISH",
        "h4_bias": "BULLISH",
        "h4_closed_bias": "BULLISH",
        "h1_strong_bull": True,
        "h1_strong_bear": False,
        "kaufman_er_m15": 0.42,
        "m5_box_ready": True,
        "m5_closed_ts": m5_closed_ts,
        "m5_age_sec": m5_age_sec,
        "m5_broker_min": m5_broker_min,
        "m5_c_closed": c_closed,
        "m5_o_closed": c_closed - 2.20,
        "m5_h_closed": c_closed + 0.40,
        "m5_l_closed": c_closed - 3.60,
        "m5_rng_closed": 4.00,
        "m5_bull_disp": True,
        "m5_bear_disp": False,
        "m5_sw_lo2": 3758.80,
        "m5_sw_hi2": 3763.20,
        "m5_rsi_closed": 41.0,
        "m5_atr_closed": 5.40,
        "m5_ema9_closed": 3761.90,
        "m5_ema21_closed": 3761.20,
        "m5_ema50_closed": 3760.10,
        "m5_hi_24": 3774.00,
        "m5_lo_24": 3760.00,
        "m5_hi_48": 3782.00,
        "m5_lo_48": 3760.00,
        "m5_hi_72": 3785.00,
        "m5_lo_72": 3760.00,
        "price_a": 3760.00,
        "price_b": 3782.00,
        "magnet_label": "Techo Caja 4H",
    }


class WalkForwardRealM5EnginesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.acct_real = {
            "login": 22779230,
            "mode": "REAL",
            "currency": "USC",
            "balance": 2500.0,
            "equity": 2500.0,
            "free_margin": 2400.0,
            "leverage": 500,
            "trade_allowed": True,
            "terminal_trade_allowed": True,
            "server": "VantageMarkets-Live 5",
            "name": "ProCent",
        }
        xs = np.linspace(3760.0, 3762.4, 40)
        self.df_m1 = pd.DataFrame({
            "time": [1796825100 - (40 - i) * 60 for i in range(40)],
            "open": xs - 0.1,
            "high": xs + 0.3,
            "low": xs - 0.3,
            "close": xs,
            "volume": [100.0] * 40,
        })

    def test_v4_pro_real_approves_4h_trap_and_enforces_single_shot_m5(self):
        arch = SmartV4Architect(risk_pct=1.8)
        liq = _base_m5_liq()
        tick = _gold_tick_usc(3762.40)
        of = {"direction": 0, "spread_usd": 0.12, "reason": "OK"}

        dec = arch.evaluate_v4_opportunity(
            symbol="XAUUSD.pc",
            tick=tick,
            orderflow=of,
            liq=liq,
            account=self.acct_real,
            open_positions=[],
            df_m1=self.df_m1,
            risk_pct=1.8,
        )
        self.assertTrue(dec["approved"], msg=dec)
        self.assertEqual(dec["action"], "BUY")
        self.assertEqual(dec["setup_name"], "V4M_4H_TRAP_KOLMOGOROV")
        self.assertGreaterEqual(dec["sl_usd"], 5.50)
        self.assertEqual(dec["breakeven_trigger_r"], 1.35)
        self.assertFalse(dec["is_counter_trend"])
        self.assertLessEqual(dec["lot_details"]["actual_risk_pct"], 2.0)

        # La misma vela M5 no puede disparar una segunda orden
        dup = arch.evaluate_v4_opportunity(
            symbol="XAUUSD.pc",
            tick=tick,
            orderflow=of,
            liq=liq,
            account=self.acct_real,
            open_positions=[],
            df_m1=self.df_m1,
            risk_pct=1.8,
            last_exit_context={"m5_closed_ts": liq["m5_closed_ts"]},
        )
        self.assertFalse(dup["approved"])
        self.assertEqual(dup["reason_code"], "vela_m5_ya_operada")

        # Una vela M5 vieja (> 95s) no se persigue
        stale_liq = dict(liq, m5_age_sec=140)
        stale = arch.evaluate_v4_opportunity(
            symbol="XAUUSD.pc",
            tick=tick,
            orderflow=of,
            liq=stale_liq,
            account=self.acct_real,
            open_positions=[],
            df_m1=self.df_m1,
            risk_pct=1.8,
        )
        self.assertFalse(stale["approved"])
        self.assertEqual(stale["reason_code"], "esperando_cierre_vela_m5")

    def test_hft_real_approves_killzone_breakout_and_6h_sweep_via_committee(self):
        hft_arch = HFTEntryArchitect(risk_pct=1.8, strategy_version="v3")
        hft_comm = HFTCommittee(risk_pct=1.8, min_approve_score=80)
        flow = {"ticks_per_sec": 4.0, "velocity_ratio": 1.25, "tick_delta_pct": 4.0, "absorption_state": "ACTIVE_FLOW", "current_spread_pips": 1.2}

        # 1) 6H Liquidity Sweep
        liq_sw = _base_m5_liq()
        tick_sw = _gold_tick_usc(3762.40)
        plan_sw = hft_arch.design_entry("XAUUSD.pc", tick_sw, flow, liq_sw, self.acct_real, risk_pct=1.8, strategy_version="v3")
        self.assertTrue(plan_sw["success"], msg=plan_sw)
        self.assertEqual(plan_sw["setup_name"], "HFT_6H_LIQUIDITY_SWEEP")
        comm_sw = hft_comm.evaluate("XAUUSD.pc", tick_sw, flow, liq_sw, plan_sw, self.acct_real, [], session_info={"session": "NY"})
        self.assertTrue(comm_sw["approved"], msg=comm_sw)

        # 2) Killzone 2H Breakout Runner
        liq_bo = _base_m5_liq(c_closed=3775.10)
        liq_bo.update({
            "m5_hi_24": 3774.00,
            "m5_lo_48": 3755.00,
            "m5_hi_48": 3788.00,
            "m5_sw_lo2": 3771.50,
            "m5_l_closed": 3771.80,
            "m5_h_closed": 3775.40,
            "m5_rng_closed": 3.60,
            "range_pos_pct": 79.0,
        })
        tick_bo = _gold_tick_usc(3775.10)
        plan_bo = hft_arch.design_entry("XAUUSD.pc", tick_bo, flow, liq_bo, self.acct_real, risk_pct=1.8, strategy_version="v3")
        self.assertTrue(plan_bo["success"], msg=plan_bo)
        self.assertEqual(plan_bo["setup_name"], "HFT_KILLZONE_BREAKOUT_RUNNER")
        self.assertEqual(plan_bo["trade_style"], "TREND_RUNNER")
        comm_bo = hft_comm.evaluate("XAUUSD.pc", tick_bo, flow, liq_bo, plan_bo, self.acct_real, [], session_info={"session": "NY"})
        self.assertTrue(comm_bo["approved"], msg=comm_bo)

    def test_macro_sniper_real_approves_dxy_confirmed_4h_trap_and_rejects_unconfirmed(self):
        mac_arch = MacroSniperArchitect(risk_pct=1.8, profile="balanced")
        mac_comm = MacroSniperCommittee(risk_pct=1.8)
        liq = _base_m5_liq()
        tick = _gold_tick_usc(3762.40)
        flow = {"current_spread_pips": 1.2}

        ll_ok = {
            "success": True,
            "dxy_source": "MT5_DIRECT_DXY",
            "dxy_z_3m": -0.10,
            "dxy_z_5m": -0.15,
            "dxy_z_15m": -0.25,
            "dxy_vs_ema20_bps": -3.2,
            "yield_z_3m": 0.1,
            "vix_level": 17.2,
            "vix_regime": "NORMAL",
            "lead_lag_gap_sigma": 0.65,
            "macro_fair_pressure": 12.0,
            "divergence_state": "BULLISH_TRAP_SWEEP",
        }
        # Incluso con event_mode_active=True pero block_standard_entries=False (mañana Pre-FOMC), usa el motor Walk-Forward M5
        ev_pre = {"event_mode_active": True, "block_standard_entries": False}
        plan = mac_arch.design_macro_entry(
            "XAUUSD.pc", tick, flow, liq, ll_ok, self.acct_real, risk_pct=1.8, event_context=ev_pre
        )
        self.assertTrue(plan["success"], msg=plan)
        self.assertEqual(plan["setup_name"], "MACRO_DXY_CONFIRMED_TRAP")
        comm = mac_comm.evaluate("XAUUSD.pc", tick, ll_ok, liq, plan, self.acct_real, [])
        self.assertTrue(comm["approved"], msg=comm)

        # Si DXY sigue rompiendo fuerte al alza (dxy_z_15m = +1.40, +18 bps sobre EMA20), veta la compra en Oro
        ll_bad = dict(ll_ok, dxy_z_15m=1.40, dxy_vs_ema20_bps=18.0)
        plan_bad = mac_arch.design_macro_entry("XAUUSD.pc", tick, flow, liq, ll_bad, self.acct_real, risk_pct=1.8)
        self.assertFalse(plan_bad["success"])

    def test_supreme_director_blocks_counter_h1_fx_in_real_mode(self):
        director = SupremeDirector(min_consensus_score=70)
        verdict = director.audit_dossier(
            connector=None,
            symbol="GBPUSD",
            account=self.acct_real,
            open_positions=[],
            market_scan={
                "broker_symbol": "GBPUSD.pc",
                "score": 78,
                "current_price": 1.2750,
                "macro_trend": "BULLISH",
                "ema_respect": True,
                "acceleration_ratio": 0.65,
                "range_pos_pct": 58.0,
                "range_pos_pct_24h": 56.0,
                "dist_ema21_atr": 0.25,
                "liquidity_sweep": "NONE",
                "skill_heatmap": {"regime": "FLUJO_INTRADIA", "adx": 23.0},
            },
            macro_snap={"news": {"status": "CLEAR"}, "macro_score_for_gold": 0},
            entry_plan={
                "success": True,
                "symbol": "GBPUSD.pc",
                "action": "SELL",
                "entry_price": 1.2750,
                "optimal_sl": 1.2775,
                "optimal_tp": 1.2698,
                "target_1_to_2": 1.2700,
                "recommended_lot": 0.15,
            },
            debate_res={"verdict": "SELL", "consensus_score": 80, "risk_approved": True},
            execute_if_approved=False,
            persist_immediately=False,
        )
        self.assertFalse(verdict["approved"])
        self.assertTrue(any("Rigor Cuenta REAL FX" in r for r in verdict["veto_reasons"]), msg=verdict)

    def test_opus_high_cfd_profile_coordinator_and_l2_confluence_risk(self):
        from src.core.ai_profiles import PROFILES, cli_model_id, resolve_role_model
        from src.core.cfd_opus_coordinator import CFDOpusHighCoordinator
        from src.core.gold_l2_sensor import compute_real_confluence_risk_pct

        cfg = {"active_profile": "francotirador", "anthropic_quota_status": "AVAILABLE", "model_cooldowns": {}}
        for role_k in ("cfd_coordinator", "bear_critic", "supreme_director"):
            res_role = resolve_role_model(role_k, config=cfg)
            self.assertEqual(cli_model_id(res_role["model"]), "claude-opus-5-5-high", msg=(role_k, res_role))
        self.assertIn("cfd_coordinator", PROFILES["institucional"]["roles"])

        # Escudo Nivel 2 XAUTUSDT: muro ballena opuesto recorta el riesgo por 0.62x; alineado con DXY + 6H sube a TIER_S <= 2.0%
        liq = _base_m5_liq()
        tier_s = compute_real_confluence_risk_pct(
            action="BUY",
            user_max_risk_pct=1.90,
            engine_source="V4_8040",
            liq=liq,
            kalman_vel=0.12,
            dxy_context={"has_dxy": True, "dxy_z_15m": -0.35, "dxy_vs_ema20_bps": -4.0},
            l2_snapshot={"available": True, "obi_25_pct": 24.0, "micro_shift_bps": 0.15},
        )
        self.assertEqual(tier_s["tier"], "TIER_S_CONFLUENCE")
        self.assertEqual(tier_s["allocated_risk_pct"], 1.90)

        l2_trimmed = compute_real_confluence_risk_pct(
            action="BUY",
            user_max_risk_pct=1.90,
            engine_source="V4_8040",
            liq=dict(liq, m5_sw_lo2=3761.0, h4_closed_bias="NEUTRAL", h1_strong_bull=False),
            kalman_vel=0.0,
            dxy_context={"has_dxy": True, "dxy_z_15m": 0.65, "dxy_vs_ema20_bps": 8.0},
            l2_snapshot={"available": True, "obi_25_pct": -38.0, "micro_shift_bps": -0.30},
        )
        self.assertTrue(l2_trimmed["l2_opposing_wall"])
        self.assertLess(l2_trimmed["allocated_risk_pct"], 1.00)

        # Coordinador Opus High: veto vinculante cuando Opus marca trampa en esa dirección
        coord = CFDOpusHighCoordinator()
        veto_eval = coord.evaluate_signal_with_opus_directive(
            symbol="XAUUSD.pc",
            action="BUY",
            base_risk_pct=1.80,
            max_cap_pct=2.0,
            directive={
                "bias": "BEARISH",
                "regime_mode": "RANGE_TRAP",
                "veto_buy": True,
                "veto_sell": False,
                "confidence": 90,
                "risk_multiplier": 1.0,
                "model_label": "Claude Opus 5.5 (High)",
                "reasoning_es": "Desplome H4 activo con DXY rompiendo al alza.",
            },
        )
        self.assertTrue(veto_eval["vetoed"])

        # Filtro Opus f1: barrido con desplome profundo (> 0.78 ATR_M5) se descarta como ruptura estructural y NO trampa
        arch = SmartV4Architect(risk_pct=1.8)
        deep_crash_liq = dict(liq, m5_sw_lo2=3751.00)  # (3760 - 3751) / 5.4 = 1.67 ATR > 0.78 ATR
        dec_crash = arch.evaluate_v4_opportunity(
            symbol="XAUUSD.pc",
            tick=_gold_tick_usc(3762.40),
            orderflow={"direction": 0, "spread_usd": 0.12, "reason": "OK"},
            liq=deep_crash_liq,
            account=self.acct_real,
            open_positions=[],
            df_m1=self.df_m1,
            risk_pct=1.8,
        )
        self.assertFalse(dec_crash["approved"])

    def test_opus_round2_round3_dead_volume_climax_and_strong_h1_guard(self):
        arch_v4 = SmartV4Architect(risk_pct=1.85)
        arch_hft = HFTEntryArchitect(risk_pct=1.85, strategy_version="v3")
        arch_mac = MacroSniperArchitect(risk_pct=1.85, profile="balanced")
        liq = _base_m5_liq()
        tick = _gold_tick_usc(3762.40)
        flow = {"ticks_per_sec": 4.0, "velocity_ratio": 1.25, "tick_delta_pct": 4.0, "absorption_state": "ACTIVE_FLOW", "current_spread_pips": 1.2}
        of = {"direction": 0, "spread_usd": 0.12, "reason": "OK"}
        ll_ok = {
            "success": True,
            "dxy_source": "MT5_DIRECT_DXY",
            "dxy_z_3m": -0.10,
            "dxy_z_5m": -0.15,
            "dxy_z_15m": -0.25,
            "dxy_vs_ema20_bps": -3.2,
            "yield_z_3m": 0.1,
            "vix_level": 17.2,
            "vix_regime": "NORMAL",
            "lead_lag_gap_sigma": 0.65,
            "macro_fair_pressure": 12.0,
            "divergence_state": "BULLISH_TRAP_SWEEP",
        }

        # 1) Opus r1: Barrido fantasma sin volumen (m5_vol_rel_closed = 0.55 < 0.82) es vetado en 8040, 8020 y 8030
        low_vol_liq = dict(liq, m5_vol_rel_closed=0.55)
        self.assertFalse(
            arch_v4.evaluate_v4_opportunity("XAUUSD.pc", tick, of, low_vol_liq, self.acct_real, [], df_m1=self.df_m1, risk_pct=1.85)["approved"]
        )
        self.assertFalse(
            arch_hft.design_entry("XAUUSD.pc", tick, flow, low_vol_liq, self.acct_real, risk_pct=1.85, strategy_version="v3")["success"]
        )
        self.assertFalse(
            arch_mac.design_macro_entry("XAUUSD.pc", tick, flow, low_vol_liq, ll_ok, self.acct_real, risk_pct=1.85)["success"]
        )

        # 2) Opus r1: Vela M5 climática (> 1.40 - 1.45 * ATR_M5) es vetada para no entrar tarde tras agotarse el rango
        climax_liq = dict(liq, m5_rng_closed=8.50, m5_vol_rel_closed=1.20)  # 8.50 > 1.42 * 5.40 (7.67)
        self.assertFalse(
            arch_v4.evaluate_v4_opportunity("XAUUSD.pc", tick, of, climax_liq, self.acct_real, [], df_m1=self.df_m1, risk_pct=1.85)["approved"]
        )
        self.assertFalse(
            arch_hft.design_entry("XAUUSD.pc", tick, flow, climax_liq, self.acct_real, risk_pct=1.85, strategy_version="v3")["success"]
        )
        self.assertFalse(
            arch_mac.design_macro_entry("XAUUSD.pc", tick, flow, climax_liq, ll_ok, self.acct_real, risk_pct=1.85)["success"]
        )

        # 3) Opus r2: Trampa 4H peleando contra H1_fuerte bajista SIN extremo de 6H es bloqueada
        mid_vs_h1_liq = dict(
            liq,
            h1_strong_bull=False,
            h1_strong_bear=True,
            m5_lo_72=3740.00,  # sw_lo2=3758.80 > 3740.00 y rpos72 = (3762.40 - 3740) / (3785 - 3740) = 49.8% (> 28%)
        )
        self.assertFalse(
            arch_v4.evaluate_v4_opportunity("XAUUSD.pc", tick, of, mid_vs_h1_liq, self.acct_real, [], df_m1=self.df_m1, risk_pct=1.85)["approved"]
        )
        self.assertFalse(
            arch_mac.design_macro_entry("XAUUSD.pc", tick, flow, mid_vs_h1_liq, ll_ok, self.acct_real, risk_pct=1.85)["success"]
        )

        # 4) Opus r2 Excepción Institucional: Con extremo real de 6H + confirmación DXY sí aprueba pero recorta riesgo a ~1.0% (0.54x)
        ext6h_vs_h1_liq = dict(
            liq,
            h1_strong_bull=False,
            h1_strong_bear=True,
            m5_lo_72=3760.00,  # sw_lo2=3758.80 <= 3760.00 (extremo real de 6H)
            m5_vol_rel_closed=1.18,
        )
        tick_dxy = dict(tick, dxy_context={"has_dxy": True, "dxy_z_15m": -0.35, "dxy_vs_ema20_bps": -4.0})
        dec_exc = arch_v4.evaluate_v4_opportunity("XAUUSD.pc", tick_dxy, of, ext6h_vs_h1_liq, self.acct_real, [], df_m1=self.df_m1, risk_pct=1.85)
        self.assertTrue(dec_exc["approved"], msg=dec_exc)
        self.assertLessEqual(dec_exc["effective_risk_pct"], 1.05)

    def test_opus_round5_debate_consensus_8000_wf_gate_win32_shm_and_circuit_breaker(self):
        from pathlib import Path
        import tempfile
        from src.agents.risk_guardian import gold_or_duplicate_symbol_veto
        from src.core.cfd_gold_arbitrator import (
            confirm_gold_m5_fill,
            evaluate_opus_circuit_breaker,
            release_gold_m5_claim,
            try_claim_gold_m5_slot,
        )

        # P2: En Cuenta REAL, 8000 (SupremeDirector) veta cualquier señal sin walkforward_m15_sweep=True
        director = SupremeDirector(min_consensus_score=70)
        base_scan = {
            "broker_symbol": "USOUSD.pc",
            "score": 88,
            "current_price": 68.50,
            "macro_trend": "BEARISH",
            "ema_respect": True,
            "acceleration_ratio": 0.65,
            "range_pos_pct": 72.0,
            "range_pos_pct_24h": 70.0,
            "dist_ema21_atr": 0.30,
            "liquidity_sweep": "BEAR_SWEEP",
            "skill_heatmap": {"regime": "FLUJO_INTRADIA", "adx": 24.0},
            "walkforward_m15_sweep": False,
        }
        oil_plan = {
            "success": True,
            "symbol": "USOUSD.pc",
            "action": "SELL",
            "entry_price": 68.50,
            "optimal_sl": 69.10,
            "optimal_tp": 67.25,
            "target_1_to_2": 67.30,
            "recommended_lot": 0.10,
        }
        v_legacy = director.audit_dossier(
            connector=None,
            symbol="USOUSD",
            account=self.acct_real,
            open_positions=[],
            market_scan=base_scan,
            macro_snap={"news": {"status": "CLEAR"}, "macro_score_for_gold": 0},
            entry_plan=oil_plan,
            debate_res={"verdict": "SELL", "consensus_score": 85, "risk_approved": True},
            execute_if_approved=False,
            persist_immediately=False,
        )
        self.assertFalse(v_legacy["approved"])
        self.assertTrue(any("Rigor Walk-Forward Cuenta REAL (8000" in r for r in v_legacy["veto_reasons"]), msg=v_legacy)

        v_wf_ok = director.audit_dossier(
            connector=None,
            symbol="USOUSD",
            account=self.acct_real,
            open_positions=[],
            market_scan=dict(base_scan, walkforward_m15_sweep=True),
            macro_snap={"news": {"status": "CLEAR"}, "macro_score_for_gold": 0},
            entry_plan=oil_plan,
            debate_res={"verdict": "SELL", "consensus_score": 85, "risk_approved": True},
            execute_if_approved=False,
            persist_immediately=False,
        )
        self.assertTrue(v_wf_ok["approved"], msg=v_wf_ok)

        # P3-A: En Cuenta REAL, +$1.80 flotante SIN SL en Break-Even NO abre 2.º cupo desprotegido en Oro
        unprotected_gold = [{"symbol": "XAUUSD.pc", "type": "BUY", "price_open": 3760.00, "sl": 3753.50, "profit": 18.0, "magic": 998920}]
        veto_real = gold_or_duplicate_symbol_veto(
            "XAUUSD.pc", "BUY", unprotected_gold, current_price=3761.80, caller_magic=998899, require_risk_free=True
        )
        self.assertIsNotNone(veto_real)
        self.assertIn("Break-Even real", veto_real)

        protected_gold = [{"symbol": "XAUUSD.pc", "type": "BUY", "price_open": 3760.00, "sl": 3760.80, "profit": 95.0, "magic": 998920}]
        self.assertIsNone(
            gold_or_duplicate_symbol_veto(
                "XAUUSD.pc", "BUY", protected_gold, current_price=3769.50, caller_magic=998899, require_risk_free=True
            )
        )

        # P3-B: Mutex Nativo Win32 + Memoria Compartida en RAM impide doble disparo en el mismo cierre M5
        test_login = 99227799
        m5_ts = 1796830500
        c1 = try_claim_gold_m5_slot(account_login=test_login, m5_closed_ts=m5_ts, bot_id="V4_8040", apply_priority_stagger=False)
        self.assertTrue(c1["allowed"])
        c2 = try_claim_gold_m5_slot(account_login=test_login, m5_closed_ts=m5_ts, bot_id="MACRO_8030", apply_priority_stagger=False)
        self.assertFalse(c2["allowed"])
        release_gold_m5_claim(test_login, m5_ts, "V4_8040")
        c3 = try_claim_gold_m5_slot(account_login=test_login, m5_closed_ts=m5_ts, bot_id="HFT_8020", apply_priority_stagger=False)
        self.assertTrue(c3["allowed"])
        confirm_gold_m5_fill(test_login, m5_ts, "HFT_8020")
        c4 = try_claim_gold_m5_slot(account_login=test_login, m5_closed_ts=m5_ts, bot_id="MACRO_8030", apply_priority_stagger=False)
        self.assertFalse(c4["allowed"])

        # P4: Cortacircuitos calibrado empíricamente (Freno Suave 4.5% -> 0.50x, Apagado Duro 6.0% y Modo Sombra PF_20 < 0.78 -> 6 virtuales PF >= 1.20)
        with tempfile.TemporaryDirectory() as tmpdir:
            sf = Path(tmpdir) / "guard.json"
            # Seed HWM = 2500.0
            cb0 = evaluate_opus_circuit_breaker(account=dict(self.acct_real, balance=2500.0, equity=2500.0), state_file=sf)
            self.assertFalse(cb0["blocked"])
            self.assertEqual(cb0["risk_multiplier"], 1.0)

            # DD = 4.8% (>= 4.5%) -> Freno Suave 0.50x
            cb_soft = evaluate_opus_circuit_breaker(account=dict(self.acct_real, balance=2380.0, equity=2380.0), state_file=sf)
            self.assertFalse(cb_soft["blocked"])
            self.assertEqual(cb_soft["risk_multiplier"], 0.50)

            # DD = 6.4% (>= 6.0%) -> Apagado Duro REAL
            cb_hard = evaluate_opus_circuit_breaker(account=dict(self.acct_real, balance=2340.0, equity=2340.0), state_file=sf)
            self.assertTrue(cb_hard["blocked"])
            self.assertFalse(cb_hard["shadow_only"])

            # PF_20 < 0.78 -> Activa Modo Sombra Virtual y exige 6 virtuales con PF >= 1.20 para desbloquear sin perder 2 semanas OOS
            sf_sh = Path(tmpdir) / "guard_sh.json"
            bad_20 = [-45.0] * 15 + [80.0] * 5  # wins=400, losses=675 -> PF = 0.593 < 0.78
            cb_sh = evaluate_opus_circuit_breaker(
                account=self.acct_real,
                tick={"bid": 3760.0, "ask": 3760.12},
                recent_real_pnls=bad_20,
                candidate_signal={"action": "BUY", "entry_price": 3760.12, "optimal_sl": 3754.0, "optimal_tp": 3773.1, "m5_closed_ts": 1001},
                state_file=sf_sh,
            )
            self.assertTrue(cb_sh["blocked"])
            self.assertTrue(cb_sh["shadow_only"])

            # Simular 6 victorias virtuales consecutivas -> desbloquea Modo Sombra automáticamente
            for idx in range(1, 8):
                px = 3760.0 + (idx * 20.0)
                res_loop = evaluate_opus_circuit_breaker(
                    account=self.acct_real,
                    tick={"bid": px, "ask": px + 0.12},
                    candidate_signal={
                        "action": "BUY",
                        "entry_price": px + 0.12,
                        "optimal_sl": px - 6.0,
                        "optimal_tp": px + 13.0,
                        "m5_closed_ts": 1000 + idx,
                    },
                    state_file=sf_sh,
                )
            self.assertFalse(res_loop["blocked"], msg=res_loop)
            self.assertEqual(res_loop["risk_multiplier"], 1.0)

    def test_hft_8020_m1_quantum_ou_kalman_vr_fires_between_m5_closes_and_guards_spread_and_post_sl(self):
        hft_arch = HFTEntryArchitect(risk_pct=1.85, strategy_version="v3")
        hft_comm = HFTCommittee(risk_pct=1.85, min_approve_score=80)
        flow = {"ticks_per_sec": 4.5, "velocity_ratio": 1.30, "tick_delta_pct": 5.0, "absorption_state": "ACTIVE_FLOW", "current_spread_pips": 1.2}

        # Estamos en minuto 3 entre dos velas M5 (m5_age_sec = 180s > 95s), pero acaba de cerrar una vela M1 con dislocación OU + VR6<=0.95 + aceleración Kalman
        liq_m1 = _base_m5_liq(c_closed=3762.40, m5_age_sec=180)
        liq_m1.update({
            "m1_quantum_ready": True,
            "m1_closed_ts": 1796825280,
            "m1_age_sec": 3,
            "m1_broker_min": 843,
            "m1_c_closed": 3758.20,
            "m1_rng_closed": 2.10,
            "m1_atr_closed": 1.60,
            "m1_rsi_closed": 36.5,
            "m1_vol_rel_closed": 1.32,
            "m1_bull_disp": True,
            "m1_bear_disp": False,
            "m1_sw_lo3": 3755.10,
            "m1_sw_hi3": 3759.00,
            "m1_vwap45": 3764.80,
            "m1_hi_45": 3771.50,
            "m1_lo_45": 3755.10,
            "m1_ou_z_low": -2.65,
            "m1_ou_z_high": -1.10,
            "m1_vr6": 0.84,
            "m1_kalman_vel": -0.10,
            "m1_kalman_accel": 0.14,
            "range_pos_pct": 24.0,
        })
        tick_m1 = _gold_tick_usc(3758.20, spread=0.12, broker_time=1796825283)

        plan_m1 = hft_arch.design_entry("XAUUSD.pc", tick_m1, flow, liq_m1, self.acct_real, risk_pct=1.85, strategy_version="v3")
        self.assertTrue(plan_m1["success"], msg=plan_m1)
        self.assertEqual(plan_m1["setup_name"], "HFT_M1_OU_KALMAN_SNAPBACK")
        self.assertEqual(plan_m1["action"], "BUY")
        self.assertLessEqual(plan_m1["effective_risk_pct"], 1.50)
        self.assertEqual(plan_m1["m1_closed_ts"], 1796825280)

        comm_m1 = hft_comm.evaluate("XAUUSD.pc", tick_m1, flow, liq_m1, plan_m1, self.acct_real, [], session_info={"session": "NY"})
        self.assertTrue(comm_m1["approved"], msg=comm_m1)

        # Fuera de Sesión Nueva York (ej. 04:00 broker = 240 min), el Turbo M1 se mantiene apagado y deja solo modo selectivo M5
        outside_ny_liq = dict(liq_m1, m1_broker_min=500)
        outside_ny_res = hft_arch.design_entry("XAUUSD.pc", tick_m1, flow, outside_ny_liq, self.acct_real, risk_pct=1.85, strategy_version="v3")
        self.assertFalse(outside_ny_res["success"])
        self.assertEqual(outside_ny_res["setup_name"], "WAIT_NY_MORNING_TURBO_SESSION")

        # Deduplicación 1 tiro por vela M1
        dup_m1 = hft_arch.design_entry(
            "XAUUSD.pc", tick_m1, flow, liq_m1, self.acct_real, risk_pct=1.85, strategy_version="v3",
            last_exit_context={"m1_closed_ts": 1796825280},
        )
        self.assertFalse(dup_m1["success"])
        self.assertEqual(dup_m1["setup_name"], "M1_BAR_ALREADY_TRADED")

        # Escudo Spread > $0.25 bloquea tiros M1
        wide_tick = _gold_tick_usc(3758.20, spread=0.32, broker_time=1796825283)
        wide_res = hft_arch.design_entry("XAUUSD.pc", wide_tick, flow, liq_m1, self.acct_real, risk_pct=1.85, strategy_version="v3")
        self.assertFalse(wide_res["success"])
        self.assertEqual(wide_res["setup_name"], "M1_SPREAD_SHIELD")

        # Escudo VR(6) > 0.96 (proceso persistente, NO Ornstein-Uhlenbeck) bloquea reversión M1
        trend_crash_liq = dict(liq_m1, m1_vr6=1.18)
        vr_res = hft_arch.design_entry("XAUUSD.pc", tick_m1, flow, trend_crash_liq, self.acct_real, risk_pct=1.85, strategy_version="v3")
        self.assertFalse(vr_res["success"])

        # Seguro técnico anti-doble-clic post-SL (< 120s) en la misma dirección
        knife_res = hft_arch.design_entry(
            "XAUUSD.pc", tick_m1, flow, liq_m1, self.acct_real, risk_pct=1.85, strategy_version="v3",
            last_exit_context={"action": "BUY", "outcome": "LOSS", "exit_price": 3759.00, "age_sec": 60.0},
        )
        self.assertFalse(knife_res["success"])
        self.assertEqual(knife_res["setup_name"], "M1_POST_SL_COOLDOWN")


if __name__ == "__main__":
    unittest.main()

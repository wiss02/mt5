"""
Pruebas deterministas del Motor Cazador FOMC / CPI (`MacroEventSniperReactor`)
y de los 4 blindajes forenses derivados de la auditoría en cuenta REAL:
1. FOMC/CPI: Caja Pre-Noticia (-15m), Escudo Anti-Spread (+0..2m), Trampa de Judas,
   Segunda Ola con Micro-Pullback (sin perseguir vela climática) y Escudo 2.º Acto (Rueda de Prensa 3:30 PM).
2. HFT 8020 (v2): Bloqueo de recompra en techo 2s post-TP, bloqueo post-SL contra cuchillo y filtro Anti-Licuadora ADX < 17.5.
3. Sala 8000 (SupremeDirector): Veto de piso de 24h (H1), anti-persecución de 4-5 velas M15 seguidas y muro PDL < 1.30R.
4. TradeManager: Ventana de cosecha Pre-Rollover Bancario NY (16:42–16:59 NY) para FX/Metales (eximiendo Cripto 24/7).
"""

from __future__ import annotations

from datetime import datetime, timezone
import unittest

import numpy as np
import pandas as pd

from src.agents.supreme_director import SupremeDirector
from src.agents.trade_manager import TradeManager
from src.hft.microstructure_engine import HFTEntryArchitect
from src.macro_sniper.lead_lag_engine import MacroSniperArchitect
from src.macro_sniper.news_event_reactor import MacroEventSniperReactor


def _build_m1_box_df(n: int = 50, low_base: float = 3768.0, high_base: float = 3774.0) -> pd.DataFrame:
    rows = []
    for i in range(n):
        mid = (low_base + high_base) * 0.5 + 0.6 * np.sin(i * 0.4)
        rows.append({
            "time": f"2026-12-09 14:{i % 60:02d}:00",
            "open": round(mid - 0.3, 2),
            "high": round(min(high_base, mid + 1.2), 2),
            "low": round(max(low_base, mid - 1.2), 2),
            "close": round(mid + 0.2, 2),
            "volume": 120.0,
        })
    return pd.DataFrame(rows)


def _sample_gold_tick(bid: float = 3772.0, spread: float = 0.11) -> dict:
    return {
        "symbol": "XAUUSD.pc",
        "bid": bid,
        "ask": round(bid + spread, 2),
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
        "trade_stops_level": 20,
        "trade_freeze_level": 0,
    }


class FomcEventReactorAndRealShieldsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.reactor = MacroEventSniperReactor()
        self.macro_arch = MacroSniperArchitect(risk_pct=2.0, profile="balanced")
        self.hft_arch = HFTEntryArchitect(risk_pct=2.0, strategy_version="v2")
        self.acct_usc = {"login": 22779230, "mode": "REAL", "currency": "USC", "balance": 2580.0}

    def test_fomc_pre_news_15m_freezes_entries_and_captures_box(self):
        df_m1 = _build_m1_box_df(48, 3768.0, 3774.0)
        snap = {"news": {"high_impact_events": [{"title": "Federal Funds Rate", "minutes_to_event": 8.0}]}}
        ev = self.reactor.evaluate_event_window(
            macro_snapshot=snap,
            gold_m1=df_m1,
            tick=_sample_gold_tick(3771.0, 0.10),
            tick_flow={"tick_delta_pct": 25.0},
            liq={"success": True, "current_price": 3771.0, "eff_adx": 24.0},
            lead_lag={"success": True, "macro_fair_pressure": 55.0, "lead_lag_gap_sigma": 1.8},
        )
        self.assertTrue(ev["active"])
        self.assertEqual(ev["phase"], "LIQUIDITY_BOX_LOCK")
        self.assertTrue(ev["block_standard_entries"])
        self.assertIsNotNone(ev["box"])

        plan = self.macro_arch.design_macro_entry(
            symbol="XAUUSD.pc",
            tick=_sample_gold_tick(3771.0, 0.10),
            tick_flow={"tick_delta_pct": 25.0},
            liq={"success": True, "current_price": 3771.0, "eff_adx": 24.0, "range_pos_pct": 50.0},
            lead_lag={"success": True, "macro_fair_pressure": 55.0, "lead_lag_gap_sigma": 1.8},
            account_summary=self.acct_usc,
            event_context=ev,
        )
        self.assertFalse(plan["success"])
        self.assertEqual(plan["action"], "HOLD")

    def test_fomc_first_120s_and_wide_spread_blocked(self):
        df_m1 = _build_m1_box_df(48, 3768.0, 3774.0)
        snap_fast = {"news": {"high_impact_events": [{"title": "FOMC Statement", "minutes_to_event": -0.8}]}}
        ev_fast = self.reactor.evaluate_event_window(
            macro_snapshot=snap_fast,
            gold_m1=df_m1,
            tick=_sample_gold_tick(3778.0, 0.12),
            tick_flow={},
            liq={"current_price": 3778.0},
            lead_lag={},
        )
        self.assertEqual(ev_fast["phase"], "IMPACT_SPREAD_SHOCK_SHIELD")

        snap_wide = {"news": {"high_impact_events": [{"title": "FOMC Statement", "minutes_to_event": -4.0}]}}
        ev_wide = self.reactor.evaluate_event_window(
            macro_snapshot=snap_wide,
            gold_m1=df_m1,
            tick=_sample_gold_tick(3778.0, 0.45),  # 4.5 pips > 2.25 pips max
            tick_flow={},
            liq={"current_price": 3778.0},
            lead_lag={},
        )
        self.assertEqual(ev_wide["phase"], "IMPACT_SPREAD_SHOCK_SHIELD")
        self.assertFalse(ev_wide["spread_ok"])

    def test_fomc_judas_trap_reversal_fires_high_certainty_sell_runner(self):
        df_m1 = _build_m1_box_df(46, 3768.0, 3774.0)
        # Añadir mechazo falso sobre 3774 hasta 3781.5 y cierre bajista de regreso dentro de la caja en 3772.4
        spike_rows = pd.DataFrame([
            {"time": "15:01", "open": 3773.2, "high": 3781.5, "low": 3773.0, "close": 3777.0, "volume": 600.0},
            {"time": "15:02", "open": 3777.0, "high": 3779.2, "low": 3772.0, "close": 3772.4, "volume": 580.0},
            {"time": "15:03", "open": 3772.4, "high": 3772.8, "low": 3771.9, "close": 3772.1, "volume": 300.0},
        ])
        df_all = pd.concat([df_m1, spike_rows], ignore_index=True)
        snap = {"news": {"high_impact_events": [{"title": "Federal Funds Rate", "minutes_to_event": -3.5}]}}
        tick = _sample_gold_tick(3772.1, 0.12)
        liq = {
            "success": True,
            "current_price": 3772.1,
            "m1_last_close": 3772.4,
            "ema9_m1": 3773.5,
            "ema21_m1": 3772.8,
            "ema21_m5": 3772.0,
            "atr_m1": 2.2,
            "atr_m5": 5.5,
            "kaufman_er_m1": 0.40,
            "eff_adx": 26.0,
            "m5_trend": "BEARISH",
            "macro_bias": "BEARISH",
            "range_pos_pct": 55.0,
            "swing_high_m1": 3781.5,
            "swing_high_m5": 3781.5,
        }
        lead_lag = {
            "success": True,
            "dxy_z_3m": 1.15,
            "yield_z_3m": 0.90,
            "macro_fair_pressure": -48.0,
            "lead_lag_gap_sigma": -1.45,
        }
        flow = {"tick_delta_pct": -18.5, "current_spread_pips": 1.2}
        ev = self.reactor.evaluate_event_window(
            macro_snapshot=snap, gold_m1=df_all, tick=tick, tick_flow=flow, liq=liq, lead_lag=lead_lag
        )
        self.assertEqual(ev["phase"], "POST_NEWS_SNIPER_WINDOW")
        self.assertTrue(ev["signal"]["approved"])
        self.assertEqual(ev["signal"]["action"], "SELL")
        self.assertEqual(ev["signal"]["setup_name"], "FOMC_JUDAS_TRAP_REVERSAL")
        self.assertGreaterEqual(ev["signal"]["certainty_score"], 88)

        plan = self.macro_arch.design_macro_entry(
            symbol="XAUUSD.pc",
            tick=tick,
            tick_flow=flow,
            liq=liq,
            lead_lag=lead_lag,
            account_summary=self.acct_usc,
            event_context=ev,
        )
        self.assertTrue(plan["success"], plan.get("error"))
        self.assertEqual(plan["action"], "SELL")
        self.assertEqual(plan["trade_style"], "TREND_RUNNER")
        self.assertTrue(plan["runner_potential"])
        self.assertLessEqual(plan["lot_details"]["actual_risk_pct"], 2.0)

    def test_fomc_second_wave_waits_for_micro_pullback_then_fires(self):
        df_m1 = _build_m1_box_df(46, 3768.0, 3774.0)
        breakout_rows = pd.DataFrame([
            {"time": "15:01", "open": 3773.5, "high": 3779.0, "low": 3773.2, "close": 3778.5, "volume": 500.0},
            {"time": "15:02", "open": 3776.2, "high": 3777.8, "low": 3775.6, "close": 3777.4, "volume": 420.0},
            {"time": "15:03", "open": 3777.4, "high": 3777.9, "low": 3777.1, "close": 3777.6, "volume": 300.0},
        ])
        df_all = pd.concat([df_m1, breakout_rows], ignore_index=True)
        snap = {"news": {"high_impact_events": [{"title": "FOMC Statement", "minutes_to_event": -5.0}]}}
        lead_lag = {"success": True, "dxy_z_3m": -1.10, "yield_z_3m": -0.85, "macro_fair_pressure": 52.0}

        # 1) Demasiado extendido lejos de EMA9 M1 -> NO persigue la punta
        ev_ext = self.reactor.evaluate_event_window(
            macro_snapshot=snap,
            gold_m1=df_all,
            tick=_sample_gold_tick(3784.0, 0.11),
            tick_flow={"tick_delta_pct": 20.0},
            liq={"current_price": 3784.0, "ema9_m1": 3776.0, "ema21_m1": 3774.0, "atr_m1": 2.0, "atr_m5": 5.0, "kaufman_er_m1": 0.45},
            lead_lag=lead_lag,
        )
        self.assertFalse(ev_ext["signal"]["approved"])

        # 2) En micro-pullback controlado cerca de EMA9 M1 -> Dispara BUY Runner con certeza >= 89%
        ev_pb = self.reactor.evaluate_event_window(
            macro_snapshot=snap,
            gold_m1=df_all,
            tick=_sample_gold_tick(3777.5, 0.11),
            tick_flow={"tick_delta_pct": 16.0},
            liq={"current_price": 3777.5, "ema9_m1": 3776.6, "ema21_m1": 3774.8, "atr_m1": 2.0, "atr_m5": 5.0, "kaufman_er_m1": 0.44},
            lead_lag=lead_lag,
        )
        self.assertTrue(ev_pb["signal"]["approved"])
        self.assertEqual(ev_pb["signal"]["action"], "BUY")
        self.assertEqual(ev_pb["signal"]["setup_name"], "FOMC_SECOND_WAVE_PULLBACK")

    def test_fomc_second_act_press_conference_activates_profit_shield(self):
        df_m1 = _build_m1_box_df(45, 3768.0, 3774.0)
        snap = {
            "news": {
                "high_impact_events": [
                    {"title": "Federal Funds Rate", "minutes_to_event": -27.5},
                    {"title": "FOMC Press Conference", "minutes_to_event": 2.5},
                ]
            }
        }
        ev = self.reactor.evaluate_event_window(
            macro_snapshot=snap,
            gold_m1=df_m1,
            tick=_sample_gold_tick(3782.0, 0.11),
            tick_flow={},
            liq={"current_price": 3782.0},
            lead_lag={},
        )
        self.assertEqual(ev["phase"], "SECOND_ACT_IMMINENT_SHIELD")
        self.assertTrue(ev["protect_open_profits_now"])
        self.assertTrue(ev["block_standard_entries"])

    def test_hft_v2_blocks_post_tp_roof_rebuy_and_low_adx_chop(self):
        tick = _sample_gold_tick(3781.61, 0.10)
        base_liq = {
            "success": True,
            "digits": 2,
            "point": 0.01,
            "current_price": 3781.61,
            "m1_last_close": 3781.61,
            "m1_closed_bull": True,
            "ema9_m1": 3781.30,
            "ema21_m1": 3779.10,
            "ema21_m5": 3777.50,
            "vwap_m1": 3778.20,
            "atr_m1": 1.6,
            "atr_m5": 4.2,
            "m5_trend": "BULLISH",
            "m5_fan_bull": True,
            "h4_bias": "BULLISH",
            "macro_bias": "BULLISH",
            "eff_adx": 24.0,
            "adx_m5": 24.0,
            "kaufman_er_m1": 0.35,
            "range_pos_pct": 62.0,
            "swing_low_m1": 3778.0,
            "swing_low_m5": 3776.5,
            "micro_sweep": "NONE",
            "micro_fvgs": [],
        }
        flow = {"tick_delta_pct": 18.0, "velocity_ratio": 1.2, "sustained_bull_pulses": 2}

        # 1) 2 segundos después de cobrar TP en 3781.22, intentar comprar arriba en 3781.61 -> BLOQUEADO
        res_roof = self.hft_arch.design_entry(
            symbol="XAUUSD.pc",
            tick=tick,
            tick_flow=flow,
            liq=base_liq,
            account_summary=self.acct_usc,
            strategy_version="v2",
            last_exit_context={"action": "BUY", "exit_price": 3781.22, "age_sec": 2.0, "outcome": "WIN"},
        )
        self.assertFalse(res_roof["success"])
        self.assertIn("Anti-Punta Post-TP", res_roof["error"])

        # 2) En Modo Licuadora (ADX 12.5 y ER 0.12 en centro del rango 50%) -> BLOQUEADO
        chop_liq = dict(base_liq, eff_adx=12.5, kaufman_er_m1=0.12, range_pos_pct=50.0)
        res_chop = self.hft_arch.design_entry(
            symbol="XAUUSD.pc",
            tick=tick,
            tick_flow=flow,
            liq=chop_liq,
            account_summary=self.acct_usc,
            strategy_version="v2",
        )
        self.assertFalse(res_chop["success"])
        self.assertIn("Anti-Licuadora", res_chop["error"])

    def test_director_8000_blocks_eurusd_sell_at_24h_floor_5th_candle_and_pdl_wall(self):
        director = SupremeDirector(auto_execute=False)
        market_scan = {
            "symbol": "EURUSD",
            "broker_symbol": "EURUSD.pc",
            "status": "SCANNED",
            "signal": "SELL",
            "score": 100,
            "current_price": 1.08465,
            "ema_respect": True,
            "acceleration_ratio": 0.16,
            "range_pos_pct": 35.8,       # Apenas 0.8% sobre el viejo piso 6h
            "range_pos_pct_24h": 25.5,   # Pleno suelo del día completo H1 (24h)
            "dist_ema21_atr": -0.64,
            "bear_m15_streak": 5,        # 5 velas rojas seguidas
            "skill_heatmap": {
                "regime": "TENDENCIA_BAJISTA",
                "adx": 18.7,
                "pdl": 1.08375,          # PDL a solo 9 pips = 0.71R
                "asia_low": 1.08356,
            },
        }
        entry_plan = {
            "success": True,
            "symbol": "EURUSD.pc",
            "action": "SELL",
            "entry_price": 1.08465,
            "optimal_sl": 1.08592,
            "optimal_tp": 1.08201,
            "recommended_lot": 0.41,
        }
        debate_res = {"verdict": "SELL", "consensus_score": 80, "risk_approved": True}
        macro_snap = {"news": {"status": "CLEAR"}, "macro_score_for_gold": 0}
        res = director.audit_dossier(
            connector=None,
            symbol="EURUSD",
            account=self.acct_usc,
            open_positions=[],
            market_scan=market_scan,
            macro_snap=macro_snap,
            entry_plan=entry_plan,
            debate_res=debate_res,
            execute_if_approved=False,
            persist_immediately=False,
        )
        self.assertFalse(res["approved"])
        joined_vetos = " | ".join(res["veto_reasons"])
        self.assertIn("Anti-Piso", joined_vetos)
        self.assertIn("Anti-Persecución", joined_vetos)
        self.assertIn("PDL", joined_vetos)

    def test_pre_ny_rollover_harvest_window_detects_1645_ny_for_fx_not_crypto(self):
        # 2026-12-08 21:50 UTC = 16:50 EST (invierno Nueva York, 10 min antes del Rollover 17:00 NY)
        dt_1650_ny = datetime(2026, 12, 8, 21, 50, tzinfo=timezone.utc)
        self.assertTrue(TradeManager._is_pre_ny_rollover_harvest_window("GBPUSD.pc", None, now_utc=dt_1650_ny))
        self.assertTrue(TradeManager._is_pre_ny_rollover_harvest_window("USDJPY.pc", None, now_utc=dt_1650_ny))
        self.assertFalse(TradeManager._is_pre_ny_rollover_harvest_window("BTCUSD.sc", None, now_utc=dt_1650_ny))

        # A las 14:30 NY (19:30 UTC) NO es ventana pre-rollover
        dt_1430_ny = datetime(2026, 12, 8, 19, 30, tzinfo=timezone.utc)
        self.assertFalse(TradeManager._is_pre_ny_rollover_harvest_window("GBPUSD.pc", None, now_utc=dt_1430_ny))

    def test_global_mt5_cross_bot_discipline_blocks_post_tp_roof_post_sl_and_2_loss_streak(self):
        from src.agents.risk_guardian import global_mt5_cross_bot_discipline_veto

        # 1) Otro bot cobró TP en 3781.22 hace 10s -> bloquea que cualquier otro bot compre arriba en 3781.10
        veto_tp = global_mt5_cross_bot_discipline_veto(
            "XAUUSD.pc",
            "BUY",
            3781.10,
            account_currency="USC",
            closed_episodes=[
                {"position_id": 1, "action": "BUY", "open_price": 3772.69, "close_price": 3781.22, "age_sec": 10.0, "outcome": "WIN", "close_ts": 100}
            ],
        )
        self.assertIsNotNone(veto_tp)
        self.assertIn("Disciplina Global Post-TP", veto_tp)

        # Pero si ya hizo un pullback real debajo de 3778.0 -> PERMITIDO
        ok_pb = global_mt5_cross_bot_discipline_veto(
            "XAUUSD.pc",
            "BUY",
            3777.50,
            account_currency="USC",
            closed_episodes=[
                {"position_id": 1, "action": "BUY", "open_price": 3772.69, "close_price": 3781.22, "age_sec": 120.0, "outcome": "WIN", "close_ts": 100}
            ],
        )
        self.assertIsNone(ok_pb)

        # 2) 2 Stop Loss seguidos en BUY:
        #    a) Sin confirmación (precio aún abajo en 3768.0 < 3772.0) -> BLOQUEADO (evita 3.er cuchillo)
        veto_streak = global_mt5_cross_bot_discipline_veto(
            "XAUUSD.pc",
            "BUY",
            3768.0,
            account_currency="USC",
            closed_episodes=[
                {"position_id": 2, "action": "BUY", "open_price": 3775.0, "close_price": 3770.0, "age_sec": 900.0, "outcome": "LOSS", "close_ts": 200},
                {"position_id": 3, "action": "BUY", "open_price": 3772.0, "close_price": 3767.0, "age_sec": 45.0, "outcome": "LOSS", "close_ts": 700},
            ],
        )
        self.assertIsNotNone(veto_streak)
        self.assertIn("Freno Global Anti-Racha", veto_streak)

        #    b) Con confirmación matemática/estructural verificada (ej. 8040 v4+ o barrido + reclaim en 3769.20, a solo 45s) -> DESTRABA AL INSTANTE sin esperar 30m!
        ok_confirmed_turn = global_mt5_cross_bot_discipline_veto(
            "XAUUSD.pc",
            "BUY",
            3769.20,
            account_currency="USC",
            confirmation_verified=True,
            closed_episodes=[
                {"position_id": 2, "action": "BUY", "open_price": 3775.0, "close_price": 3770.0, "age_sec": 900.0, "outcome": "LOSS", "close_ts": 200},
                {"position_id": 3, "action": "BUY", "open_price": 3772.0, "close_price": 3767.0, "age_sec": 45.0, "outcome": "LOSS", "close_ts": 700},
            ],
        )
        self.assertIsNone(ok_confirmed_turn)

        # 3) En HFT v2 (8020): tras un SL hace solo 35 segundos, si YA recuperó EMA21 M1 con vela cerrada y flujo >= 16%, destraba SIN esperar 4 minutos!
        tick_reclaim = _sample_gold_tick(3779.80, 0.10)
        liq_reclaim = {
            "success": True,
            "digits": 2,
            "point": 0.01,
            "current_price": 3779.80,
            "m1_last_close": 3779.80,
            "m1_closed_bull": True,
            "ema9_m1": 3779.50,
            "ema21_m1": 3779.00,
            "ema21_m5": 3778.00,
            "vwap_m1": 3778.40,
            "atr_m1": 1.6,
            "atr_m5": 4.2,
            "m5_trend": "BULLISH",
            "m5_fan_bull": True,
            "h4_bias": "BULLISH",
            "macro_bias": "BULLISH",
            "eff_adx": 24.0,
            "adx_m5": 24.0,
            "kaufman_er_m1": 0.36,
            "range_pos_pct": 52.0,
            "swing_low_m1": 3776.2,
            "swing_low_m5": 3775.8,
            "micro_sweep": "BULLISH_SWEEP",
            "micro_fvgs": [],
        }
        res_fast_unlock = self.hft_arch.design_entry(
            symbol="XAUUSD.pc",
            tick=tick_reclaim,
            tick_flow={"tick_delta_pct": 20.0, "velocity_ratio": 1.3, "sustained_bull_pulses": 2},
            liq=liq_reclaim,
            account_summary=self.acct_usc,
            strategy_version="v2",
            last_exit_context={"action": "BUY", "exit_price": 3776.50, "age_sec": 35.0, "outcome": "LOSS"},
        )
        self.assertTrue(res_fast_unlock["success"], res_fast_unlock.get("error"))

    def test_cli_bridge_real_requires_86_conviction_and_enforces_claude_medium_pullback_veto(self):
        from unittest.mock import patch
        from src.core.agy_bridge import AgyCLIBridge

        bridge = AgyCLIBridge()
        # Caso A: En REAL, convicción 82% raspando -> VETO automático (< 86%)
        with patch.object(
            bridge,
            "invoke_with_fallback",
            side_effect=[
                {"success": True, "text": '{"trap_detected": false, "severity": "LOW", "critique": "Limpio"}', "model_label": "Claude Opus 5.5", "tokens": 50, "elapsed_sec": 2.0},
                {"success": True, "text": '{"verdict": "APPROVE", "confidence": 82, "optimal_tp_ratio": 2.05, "reasoning": "Pasó raspando", "risk_warning": "N/A"}', "model_label": "Gemini 4", "tokens": 50, "elapsed_sec": 2.0},
            ],
        ), patch.object(bridge, "_record_audit"):
            res_low_conf = bridge.audit_trade_trigger("GBPUSD", "BUY", {"account_mode": "REAL"})
        self.assertEqual(res_low_conf["verdict"], "VETO")
        self.assertIn("86%", res_low_conf["reasoning"])

        # Caso B: Claude marca MEDIUM advirtiendo "conviene vender un retroceso... antes que entrar en el piso" -> VETO aunque Gemini ponga 87%
        with patch.object(
            bridge,
            "invoke_with_fallback",
            side_effect=[
                {
                    "success": True,
                    "text": '{"trap_detected": false, "severity": "MEDIUM", "critique": "PDL a 0.81R, conviene vender un retroceso hacia 1.08510 antes que entrar en el piso"}',
                    "model_label": "Claude Opus 5.5",
                    "tokens": 60,
                    "elapsed_sec": 2.0,
                },
                {
                    "success": True,
                    "text": '{"verdict": "APPROVE", "confidence": 87, "optimal_tp_ratio": 2.08, "reasoning": "Intento aprobar", "risk_warning": "PDL"}',
                    "model_label": "Gemini 4",
                    "tokens": 60,
                    "elapsed_sec": 2.0,
                },
            ],
        ), patch.object(bridge, "_record_audit"):
            res_bear_veto = bridge.audit_trade_trigger("EURUSD", "SELL", {"account_mode": "REAL"})
        self.assertEqual(res_bear_veto["verdict"], "VETO")
        self.assertIn("BearCritic", res_bear_veto["reasoning"])

    def test_director_v4_kaufman_efficiency_vetoes_whipsaw_chop(self):
        director = SupremeDirector(auto_execute=False)
        market_scan = {
            "symbol": "XAUUSD",
            "broker_symbol": "XAUUSD.pc",
            "status": "SCANNED",
            "signal": "BUY",
            "score": 88,
            "current_price": 3775.0,
            "ema_respect": True,
            "acceleration_ratio": 0.55,
            "range_pos_pct": 50.0,
            "range_pos_pct_24h": 50.0,
            "dist_ema21_atr": 0.10,
            "kaufman_er_m15": 0.08,      # 8% eficiencia = pura licuadora lateral
            "ema21_whipsaws_12": 6,      # 6 latigazos cruzando EMA21 en 12 velas
            "liquidity_sweep": "NONE",
            "skill_heatmap": {"regime": "TRANSICION", "adx": 14.5},
        }
        entry_plan = {
            "success": True,
            "symbol": "XAUUSD.pc",
            "action": "BUY",
            "entry_price": 3775.0,
            "optimal_sl": 3770.0,
            "optimal_tp": 3785.5,
            "recommended_lot": 0.10,
        }
        res = director.audit_dossier(
            connector=None,
            symbol="XAUUSD",
            account=self.acct_usc,
            open_positions=[],
            market_scan=market_scan,
            macro_snap={"news": {"status": "CLEAR"}, "macro_score_for_gold": 10},
            entry_plan=entry_plan,
            debate_res={"verdict": "BUY", "consensus_score": 85, "risk_approved": True},
            execute_if_approved=False,
            persist_immediately=False,
        )
        self.assertFalse(res["approved"])
        self.assertIn("Anti-Serrucho", " | ".join(res["veto_reasons"]))

    def test_interprocess_20hz_collision_guard_and_v3_post_tp_anti_roof(self):
        import tempfile
        from pathlib import Path
        from src.core.mt5_connector import (
            MAGIC_NUMBER_HFT,
            MAGIC_NUMBER_V4_PRO,
            check_interprocess_same_tick_collision,
            record_interprocess_fill,
        )

        # 1) Sincronización atómica 20 Hz entre procesos separados (8020 y 8040):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "mt5_last_fill.json"
            record_interprocess_fill(
                login=22779230,
                clean_symbol="XAUUSD",
                action="BUY",
                price=3780.50,
                magic=MAGIC_NUMBER_HFT,
                ledger_path=ledger,
                now_epoch=1000.0,
            )
            # 50 ms después al mismo precio (3780.55 < +$1.20), 8040 NO dispara duplicado en el mismo tick
            blk_same_tick = check_interprocess_same_tick_collision(
                login=22779230,
                clean_symbol="XAUUSD",
                action="BUY",
                live_price=3780.55,
                caller_magic=MAGIC_NUMBER_V4_PRO,
                ledger_path=ledger,
                now_epoch=1000.05,
            )
            self.assertIsNotNone(blk_same_tick)
            self.assertIn("Sincronización Multi-Proceso 20Hz", blk_same_tick)

            # Pero si ya avanzó >= +$1.20 a favor (3781.80), el 2.º Cupo VIP Oro de otro especialista queda libre
            ok_second_vip = check_interprocess_same_tick_collision(
                login=22779230,
                clean_symbol="XAUUSD",
                action="BUY",
                live_price=3781.80,
                caller_magic=MAGIC_NUMBER_V4_PRO,
                ledger_path=ledger,
                now_epoch=1001.5,
            )
            self.assertIsNone(ok_second_vip)

        # 2) Modo v3 (20 Hz) de 8020: bloquea recomprar techo 2s después del TP incluso si el precio está 4 centavos abajo
        hft_v3 = HFTEntryArchitect(risk_pct=2.0, strategy_version="v3")
        tick_v3 = _sample_gold_tick(3781.08, 0.10)  # Ask = 3781.18 (< 3781.22 cobrado, pero aún en el techo!)
        liq_v3 = {
            "success": True,
            "digits": 2,
            "point": 0.01,
            "current_price": 3781.08,
            "m1_last_close": 3781.08,
            "m1_closed_bull": True,
            "m1_squeeze_bull": True,
            "ema9_m1": 3780.85,
            "ema21_m1": 3778.90,
            "ema21_m5": 3777.50,
            "vwap_m1": 3778.20,
            "micro_vwap_30": 3778.60,
            "vwap_zscore": 1.10,
            "atr_m1": 1.6,
            "atr_m5": 4.2,
            "m5_trend": "BULLISH",
            "m5_fan_bull": True,
            "h4_bias": "BULLISH",
            "macro_bias": "BULLISH",
            "eff_adx": 25.0,
            "adx_m5": 25.0,
            "kaufman_er_m1": 0.38,
            "range_pos_pct": 65.0,
            "swing_low_m1": 3778.0,
            "micro_swing_low_5m1": 3778.2,
            "swing_low_m5": 3776.5,
            "micro_sweep": "NONE",
            "micro_fvgs": [],
        }
        res_v3_roof = hft_v3.design_entry(
            symbol="XAUUSD.pc",
            tick=tick_v3,
            tick_flow={"tick_delta_pct": 18.0, "velocity_ratio": 1.3, "sustained_bull_pulses": 2},
            liq=liq_v3,
            account_summary=self.acct_usc,
            strategy_version="v3",
            last_exit_context={"action": "BUY", "exit_price": 3781.22, "age_sec": 2.0, "outcome": "WIN"},
        )
        self.assertFalse(res_v3_roof["success"])
        self.assertIn("Anti-Punta Post-TP", res_v3_roof["error"])


if __name__ == "__main__":
    unittest.main()

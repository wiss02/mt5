"""
Suite de pruebas unitarias para la arquitectura Nexus v2:
- 3 Perfiles Multi-Modelo (francotirador / institucional / ahorro) + Cadena Fallback Anthropic -> Gemini
- Escudo de Correlación USD en RiskGuardian
- Mapa de Calor de Liquidez & Régimen de Mercado (PDH/PDL, POC, FVG, ADX)
- Diario Evolutivo DuckDB (TradeJournal) y regeneración de learned_lessons.md
- Cola de Gatillos por Evento con enfriamiento (AlertQueueManager)
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from src.core.ai_profiles import (
    get_resolved_roster,
    load_profile_config,
    mark_anthropic_quota_exhausted,
    resolve_role_model,
    restore_anthropic_quota,
    save_profile_config,
)
from src.core.alert_queue import AlertQueueManager
from src.core.market_heatmap import compute_liquidity_and_regime, detect_market_session
from src.core.trade_journal import TradeJournal
from src.agents.risk_guardian import RiskGuardian, usd_exposure_direction


class NexusV2ArchitectureTests(unittest.TestCase):
    def test_profiles_and_anthropic_fallback_chain(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "ai_profile_config.json"
            save_profile_config({"active_profile": "francotirador"}, path=cfg_path)

            cfg = load_profile_config(cfg_path)
            bear_primary = resolve_role_model("bear_critic", config=cfg)
            self.assertIn("Claude Opus 5.5", bear_primary["model"])
            self.assertFalse(bear_primary["is_fallback"])

            # Simular agotamiento de cuota Anthropic: debe sustituir automáticamente por Gemini adversarial
            mark_anthropic_quota_exhausted(cooldown_minutes=120, path=cfg_path)
            cfg_exh = load_profile_config(cfg_path)
            bear_fb = resolve_role_model("bear_critic", config=cfg_exh)
            coach_fb = resolve_role_model("quant_coach", config=cfg_exh)
            self.assertTrue(bear_fb["is_fallback"])
            self.assertIn("Gemini", bear_fb["model"])
            self.assertNotIn("Claude", bear_fb["model"])
            self.assertNotIn("Claude", coach_fb["model"])
            self.assertIn("Gemini", coach_fb["model"])

            # Al restaurar cuota, vuelve a Claude Opus 5.5 automáticamente
            restore_anthropic_quota(path=cfg_path)
            roster = get_resolved_roster(load_profile_config(cfg_path))
            self.assertEqual(len(roster["available_profiles"]), 3)
            self.assertIn("Claude Opus 5.5", roster["resolved_roles"]["bear_critic"]["model"])

    def test_usd_correlation_shield_blocks_third_same_usd_bet(self):
        self.assertEqual(usd_exposure_direction("XAUUSD", "SELL"), "LONG_USD")
        self.assertEqual(usd_exposure_direction("EURUSD", "SELL"), "LONG_USD")
        self.assertEqual(usd_exposure_direction("USDJPY", "BUY"), "LONG_USD")
        self.assertEqual(usd_exposure_direction("USDJPY", "SELL"), "SHORT_USD")
        self.assertIsNone(usd_exposure_direction("BTCUSD", "BUY"))

        rg = RiskGuardian(risk_per_trade_pct=2.0)
        open_pos = [
            {"symbol": "XAUUSD", "type": "SELL"},
            {"symbol": "EURUSD", "type": "SELL"},
        ]
        ok, reason, lot = rg.validate_opportunity(
            symbol="GBPUSD",
            signal_type="SELL",
            entry_price=1.3000,
            sl_price=1.3050,
            tp_price=1.2850,
            account_summary={"balance": 5000.0, "equity": 5000.0, "currency": "USD"},
            open_positions=open_pos,
            current_spread_pips=1.2,
            tick_info={"point": 0.00001, "trade_tick_size": 0.00001, "trade_tick_value_loss": 1.0, "volume_min": 0.01, "volume_max": 100.0, "volume_step": 0.01},
        )
        self.assertFalse(ok)
        self.assertIn("Correlación USD", reason)
        self.assertEqual(lot, 0.0)

    def test_liquidity_and_regime_heatmap_detects_levels_and_trend(self):
        n = 80
        base = np.linspace(3500.0, 3620.0, n)
        df = pd.DataFrame({
            "open": base - 1.0,
            "high": base + 3.0,
            "low": base - 2.5,
            "close": base + 1.5,
            "tick_volume": np.full(n, 250.0),
        })
        res = compute_liquidity_and_regime("XAUUSD", df, df, digits=2)
        self.assertEqual(res["symbol"], "XAUUSD")
        self.assertIsNotNone(res["pdh"])
        self.assertIsNotNone(res["pdl"])
        self.assertIsNotNone(res["poc"])
        self.assertIn(res["regime"], ("TENDENCIA_ALCISTA_LIMPIA", "EXPANSION_VOLATIL", "TRANSICION_ESTRUCTURAL"))
        sess = detect_market_session()
        self.assertIn("session", sess)

    def test_trade_journal_duckdb_and_lessons_generation(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "journal.duckdb"
            lessons_path = Path(tmp) / "learned_lessons.md"
            journal = TradeJournal(db_path=db_path, lessons_path=lessons_path)
            journal.record_entry_snapshot(
                position_id=999001,
                account_login=83132842,
                symbol="USTEC",
                action="SELL",
                volume=0.5,
                entry_price=26400.0,
                executor_tag="Director-90",
                regime="TENDENCIA_BAJISTA_LIMPIA",
            )
            journal.save_coach_lesson(
                rule_id="ustec-vix",
                symbol="USTEC",
                regime="EXPANSION_VOLATIL",
                severity="HIGH",
                lesson_text="Vender USTEC bajo EMA21 M15 con VIX > 25 dio +324 USD en 1:3.",
                source_trades=1,
            )
            summary = journal.get_summary("USTEC")
            self.assertEqual(len(summary["coach_lessons"]), 1)
            self.assertTrue(lessons_path.exists())
            self.assertIn("Vender USTEC bajo EMA21 M15", lessons_path.read_text(encoding="utf-8"))
            cal = journal.get_calendar_data(year=2026, month=11, scope="nexus")
            self.assertEqual(cal["month"], 11)
            self.assertTrue(len(cal["weeks"]) >= 4)
            self.assertIn("month_summary", cal)

    def test_alert_queue_cooldown_and_postmortem_bypass(self):
        with tempfile.TemporaryDirectory() as tmp:
            q = AlertQueueManager(path=Path(tmp) / "alerts.json")
            a1 = q.push_alert("REGIME_SHIFT", "BTCUSD", "Cambio de régimen a expansión", priority="HIGH")
            a2 = q.push_alert("REGIME_SHIFT", "BTCUSD", "Duplicado dentro del cooldown", priority="HIGH")
            pm = q.push_alert("POST_MORTEM", "USTEC", "Cierre TP +324 USD", priority="HIGH", bypass_cooldown=True)
            self.assertIsNotNone(a1)
            self.assertIsNone(a2)
            self.assertIsNotNone(pm)
            self.assertEqual(len(q.get_pending_alerts()), 2)
            q.mark_processed(a1["id"], "PROCESSED")
            self.assertEqual(len(q.get_pending_alerts()), 1)

    def test_agy_cli_model_mapping_and_json_extractor(self):
        from src.core.ai_profiles import cli_model_id, resolve_cli_model_chain
        from src.core.agy_bridge import _extract_json_object, AgyCLIBridge

        self.assertEqual(cli_model_id("Gemini 4 Neon (Extra)"), "gemini-4-neon-xhigh")
        self.assertEqual(cli_model_id("Gemini 4 Carbon (High)"), "gemini-4-carbon-high")
        self.assertEqual(cli_model_id("Orchestrator (Carbon)"), "gemini-pro-orchestrator")
        self.assertEqual(cli_model_id("Orchestrator (Argon)"), "gemini-pro-orchestrator-argon")
        self.assertEqual(cli_model_id("Claude Opus 5.5 (High)"), "claude-opus-5-5-high")
        self.assertEqual(cli_model_id("Claude Sonnet 5.5 (Medium)"), "claude-sonnet-5-5-medium")
        self.assertEqual(cli_model_id("Gemini 4 Hydrogen (Low)"), "gemini-4-hydrogen-low")
        self.assertEqual(cli_model_id("Gemini 3.8 Flash (Low)"), "gemini-4-hydrogen-low")

        chain_avail = resolve_cli_model_chain("bear_critic", config={"active_profile": "francotirador", "anthropic_quota_status": "AVAILABLE"})
        self.assertEqual(chain_avail[0]["model_id"], "claude-opus-5-5-high")

        chain_fb = resolve_cli_model_chain("bear_critic", config={"active_profile": "francotirador", "anthropic_quota_status": "EXHAUSTED"})
        self.assertTrue(all(c["provider"] == "google" for c in chain_fb))
        self.assertEqual(chain_fb[-1]["model_id"], "gemini-4-hydrogen-medium")

        # Si solo Claude Opus 5.5 entra en enfriamiento individual, salta directo a Claude Sonnet 5.5 (sin desperdiciar 3h de Sonnet)
        from datetime import datetime, timedelta
        exp_future = (datetime.now() + timedelta(minutes=60)).isoformat(timespec="seconds")
        chain_opus_cd = resolve_cli_model_chain(
            "bear_critic",
            config={"active_profile": "francotirador", "anthropic_quota_status": "AVAILABLE", "model_cooldowns": {"claude-opus-5-5-high": exp_future}},
        )
        self.assertEqual(chain_opus_cd[0]["model_id"], "claude-sonnet-5-5-high")

        from src.core.agy_bridge import _extract_reset_minutes
        self.assertEqual(_extract_reset_minutes("Individual quota reached. Resets in 1h44m."), 106)
        self.assertEqual(_extract_reset_minutes("Resets in 58m3s."), 60)

        parsed = _extract_json_object('Texto previo\n```json\n{"verdict": "VETO", "confidence": 92}\n```\nFin')
        self.assertEqual(parsed, {"verdict": "VETO", "confidence": 92})

        with tempfile.TemporaryDirectory() as tmp:
            bridge = AgyCLIBridge(audits_path=Path(tmp) / "audits.json")
            oil_res = bridge.audit_trade_trigger("USOIL", "BUY", {"price": 83.4})
            self.assertEqual(oil_res["verdict"], "VETO")
            self.assertEqual(oil_res["confidence"], 100)

            # Verificar que un veredicto APPROVE consumido no cause re-entradas fantasma
            bridge._verdict_cache["EURUSD:BUY"] = {"verdict": "APPROVE", "_epoch": 9999999999.0, "_executed": False}
            self.assertIsNotNone(bridge.get_cached_verdict("EURUSD", "BUY"))
            bridge.mark_verdict_executed("EURUSD", "BUY")
            self.assertIsNone(bridge.get_cached_verdict("EURUSD", "BUY", allow_executed=False))

    def test_separate_demo_usd_and_real_usc_profiles_in_journal(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal = TradeJournal(
                db_path=Path(tmp) / "profiles.duckdb",
                lessons_path=Path(tmp) / "lessons.md",
            )
            with journal._connect() as con:
                con.execute("""
                    INSERT INTO trade_episodes (
                        position_id, account_login, account_mode, currency, symbol, action,
                        volume, entry_price, exit_price, profit, outcome, regime, session, executor_tag
                    ) VALUES
                    (1001, 83132842, 'DEMO', 'USD', 'XAUUSD', 'BUY', 0.08, 3600.0, 3630.0, 240.0, 'WIN_TP', 'TREND', 'NY', 'CLI-90'),
                    (2001, 99881122, 'REAL', 'USC', 'XAUUSD.sc', 'BUY', 0.10, 3600.0, 3630.0, 3000.0, 'WIN_TP', 'TREND', 'NY', 'CLI-92')
                """)

            demo_sum = journal.get_summary(account_login=83132842, account_mode="DEMO", currency="USD")
            real_sum = journal.get_summary(account_login=99881122, account_mode="REAL", currency="USC")

            self.assertEqual(demo_sum["currency"], "USD")
            self.assertEqual(demo_sum["total_closed"], 1)
            self.assertEqual(demo_sum["net_closed_profit"], 240.0)

            self.assertEqual(real_sum["currency"], "USC")
            self.assertEqual(real_sum["total_closed"], 1)
            self.assertEqual(real_sum["net_closed_profit"], 3000.0)
            self.assertEqual(len(demo_sum["profiles_overview"]), 2)

    def test_counter_trend_early_breakeven_and_runner_tp_extension(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock, patch
        from src.agents.trade_manager import TradeManager

        tm = TradeManager()
        tm.managed_positions = {
            "501": {
                "account_login": 11111,
                "symbol": "USOIL",
                "type": "SELL",
                "initial_sl": 84.00,
                "initial_tp": 81.80,
                "price_open": 83.00,
                "is_counter_trend": True,
                "breakeven_trigger_r": 0.75,
                "breakeven_locked": False,
                "partial_locked": False,
                "protected_at_1_to_2": False,
                "trailing_active": False,
            }
        }
        mock_conn = MagicMock()
        mock_conn.is_connected = True
        mock_conn.get_open_positions.return_value = [{
            "ticket": 501,
            "symbol": "USOIL",
            "type": "SELL",
            "price_open": 83.00,
            "current_price": 82.20,  # +0.80R (>= 0.75R contra-tendencia, < 0.85R normal)
            "sl": 84.00,
            "tp": 80.85,
        }]
        mock_conn.get_symbol_tick.return_value = {"digits": 2, "point": 0.01, "bid": 82.19, "ask": 82.20}
        mock_conn.get_ohlcv.return_value = None
        mock_conn.modify_position.return_value = True

        with patch("src.agents.trade_manager.mt5.positions_get", return_value=[SimpleNamespace(ticket=501)]), \
             patch("src.agents.trade_manager.mt5.account_info", return_value=SimpleNamespace(login=11111)), \
             patch.object(tm, "load_managed_positions", return_value=tm.managed_positions), \
             patch.object(tm, "save_managed_positions"):
            acts = tm.monitor_and_manage(mock_conn)

        self.assertEqual(len(acts), 1)
        self.assertIn("BREAK-EVEN", acts[0])

        # Probar también alargamiento automático de TP (Runner) cuando se acerca al TP con M5 a favor
        tm.managed_positions["502"] = {
            "account_login": 11111,
            "symbol": "XAUUSD",
            "type": "BUY",
            "initial_sl": 3590.0,
            "initial_tp": 3625.0,
            "price_open": 3600.0,
            "protected_at_1_to_2": True,
        }
        mock_conn.modify_position.reset_mock()
        mock_conn.get_open_positions.return_value = [{
            "ticket": 502,
            "symbol": "XAUUSD",
            "type": "BUY",
            "price_open": 3600.0,
            "current_price": 3622.0,  # +2.2R y a solo 3.0 (0.3R) del TP 3625.0
            "sl": 3612.0,
            "tp": 3625.0,
        }]
        mock_conn.get_symbol_tick.return_value = {"digits": 2, "point": 0.01, "bid": 3622.0, "ask": 3622.2}
        with patch("src.agents.trade_manager.mt5.positions_get", return_value=[SimpleNamespace(ticket=502)]), \
             patch("src.agents.trade_manager.mt5.account_info", return_value=SimpleNamespace(login=11111)), \
             patch.object(tm, "_read_m5_structure", return_value={
                 "atr_m5": 4.0, "ema9_m5": 3620.0, "ema21_m5": 3616.0,
                 "last_closed_close": 3621.5, "recent_lows": 3618.0, "recent_highs": 3622.5,
             }), \
             patch.object(tm, "load_managed_positions", return_value=tm.managed_positions), \
             patch.object(tm, "save_managed_positions"):
            acts_run = tm.monitor_and_manage(mock_conn)

        self.assertEqual(len(acts_run), 1)
        # El TP debió alargarse +1.25R (+12.50 -> 3637.50)
        called_kwargs = mock_conn.modify_position.call_args.kwargs
        self.assertEqual(called_kwargs["tp"], 3637.5)

    def test_high_beta_shield_anti_revenge_cooldown_and_anti_squeeze_guards(self):
        from datetime import datetime, timedelta
        from unittest.mock import patch
        from src.agents.risk_guardian import beta_risk_direction, is_position_risk_free
        from src.agents.supreme_director import SupremeDirector
        from src.agents.trade_manager import TradeManager

        # 1. Escudo Alta Beta (NAS100/USTEC + BTCUSD)
        self.assertEqual(beta_risk_direction("BTCUSD", "SELL"), "RISK_OFF_BETA")
        self.assertEqual(beta_risk_direction("USTEC", "SELL"), "RISK_OFF_BETA")
        self.assertFalse(is_position_risk_free({"type": "SELL", "price_open": 59000.0, "sl": 59800.0}))
        self.assertTrue(is_position_risk_free({"type": "SELL", "price_open": 59000.0, "sl": 58950.0}))

        rg = RiskGuardian(risk_per_trade_pct=2.0)
        tick = {"point": 0.01, "trade_tick_size": 0.01, "trade_tick_value_loss": 0.5, "volume_min": 0.01, "volume_max": 100.0, "volume_step": 0.01}
        ok_beta, reason_beta, _ = rg.validate_opportunity(
            symbol="NAS100",
            signal_type="SELL",
            entry_price=25500.0,
            sl_price=25650.0,
            tp_price=25100.0,
            account_summary={"balance": 5000.0, "equity": 5000.0, "currency": "USD"},
            open_positions=[{"symbol": "BTCUSD", "type": "SELL", "price_open": 59000.0, "sl": 59800.0}],
            current_spread_pips=1.5,
            tick_info=tick,
        )
        self.assertTrue(ok_beta, reason_beta)

        # Una vez BTCUSD está en Break-Even (Riesgo Cero), sí permite abrir NAS100
        ok_beta_be, _, _ = rg.validate_opportunity(
            symbol="NAS100",
            signal_type="SELL",
            entry_price=25500.0,
            sl_price=25650.0,
            tp_price=25100.0,
            account_summary={"balance": 5000.0, "equity": 5000.0, "currency": "USD"},
            open_positions=[{"symbol": "BTCUSD", "type": "SELL", "price_open": 59000.0, "sl": 58950.0}],
            current_spread_pips=1.5,
            tick_info=tick,
        )
        self.assertTrue(ok_beta_be)

        # 2. Cortacircuitos Anti-Revancha (1 SL -> 45m, 2 SLs seguidos -> 4h)
        with tempfile.TemporaryDirectory() as tmp:
            journal = TradeJournal(db_path=Path(tmp) / "cd.duckdb", lessons_path=Path(tmp) / "l.md")
            now = datetime(2026, 11, 25, 13, 30, 0)
            with journal._connect() as con:
                con.execute("""
                    INSERT INTO trade_episodes (
                        position_id, account_login, account_mode, currency, symbol, action,
                        volume, entry_price, exit_price, profit, outcome, close_time
                    ) VALUES
                    (1, 83132842, 'DEMO', 'USD', 'BTCUSD', 'SELL', 0.19, 58128.0, 58715.0, -111.54, 'LOSS_SL', ?),
                    (2, 83132842, 'DEMO', 'USD', 'BTCUSD', 'SELL', 0.10, 58067.0, 59074.0, -100.60, 'LOSS_SL', ?)
                """, [now - timedelta(minutes=70), now - timedelta(minutes=23)])

            cd_ok, cd_msg = journal.check_symbol_cooldown("BTCUSD", "SELL", account_login=83132842, now_dt=now)
            self.assertFalse(cd_ok)
            self.assertIn("Cortacircuitos", cd_msg)
            # Pero un BUY (dirección opuesta a favor del impulso real) NO está bloqueado
            cd_buy_ok, _ = journal.check_symbol_cooldown("BTCUSD", "BUY", account_login=83132842, now_dt=now)
            self.assertTrue(cd_buy_ok)

        # 3. Filtro Anti-Squeeze en SupremeDirector
        director = SupremeDirector(min_consensus_score=75)
        with patch.object(director, "_save_history"):
            sq_dec = director.audit_dossier(
                connector=None,
                symbol="USTEC",
                account={"balance": 5000.0},
                open_positions=[],
                market_scan={
                    "broker_symbol": "USTEC",
                    "signal": "SELL",
                    "score": 85,
                    "current_price": 25536.0,
                    "range_pos_pct": 79.0,
                    "dist_ema21_atr": 1.1,
                    "sell_into_train": True,
                    "counter_momentum_trap": "Short Squeeze activo sobre EMA50 M15",
                    "ema_respect": True,
                    "acceleration_ratio": 0.9,
                },
                macro_snap={"news": {"status": "CLEAR"}, "macro_score_for_gold": 0},
                entry_plan={"symbol": "USTEC", "action": "SELL", "entry_price": 25536.0, "optimal_sl": 25688.0, "optimal_tp": 25085.0, "recommended_lot": 0.5},
                debate_res={"verdict": "SELL", "consensus_score": 88},
                execute_if_approved=False,
            )
        self.assertFalse(sq_dec["approved"])
        self.assertTrue(any("Anti-Squeeze" in r for r in sq_dec["veto_reasons"]))

        # 4. TradeManager (AGENTS.md): en +1.50R coloca Break-Even (+0.12R); el escudo 1:1 en +1.65R
        # solo existe si se activa explícitamente; en +2.40R clava >= +2.00R.
        tm = TradeManager(near_target_shield=True)
        tm_default = TradeManager()
        self.assertEqual(tm_default.breakeven_rr_trigger, 1.35)
        self.assertFalse(tm_default.near_target_shield)
        sl_def, stage_def = tm_default._compute_progressive_sl(
            pos_type="BUY",
            price_open=26900.0,
            current_price=27020.0,
            initial_risk=100.0,
            gain_rr=1.20,
            peak_rr=1.75,
            tick_info={"digits": 2, "point": 0.01, "bid": 27020.0, "ask": 27020.5},
            m5=None,
        )
        self.assertEqual(stage_def, "BREAKEVEN")
        self.assertEqual(sl_def, 26912.0)
        sl_be, stage_be = tm._compute_progressive_sl(
            pos_type="SELL",
            price_open=1.30757,
            current_price=1.30607,  # +1.50R sobre 1R=0.00100 (10 pips)
            initial_risk=0.00100,
            gain_rr=1.50,
            tick_info={"digits": 5, "point": 0.00001, "bid": 1.30605, "ask": 1.30607},
            m5={"atr_m5": 0.00110, "ema9_m5": 1.30630, "ema21_m5": 1.30680, "last_closed_close": 1.30610, "recent_lows": 1.30600, "recent_highs": 1.30710},
        )
        self.assertEqual((sl_be, stage_be), (1.30745, "BREAKEVEN"))
        sl_p1, stage_p1 = tm._compute_progressive_sl(
            pos_type="BUY",
            price_open=26900.0,
            current_price=27020.0,  # retrocedió a +1.20R pero su peak_rr fue +1.75R -> asegura +1.00R (27000.0)
            initial_risk=100.0,
            gain_rr=1.20,
            peak_rr=1.75,
            tick_info={"digits": 2, "point": 0.01, "bid": 27020.0, "ask": 27020.5},
            m5=None,
        )
        self.assertEqual((sl_p1, stage_p1), (27000.0, "NEAR_1_2_SHIELD"))
        sl_2r, stage_2r = tm._compute_progressive_sl(
            pos_type="SELL",
            price_open=1.30757,
            current_price=1.30517,  # +2.40R -> clava >= +2.00R (1:2 exacto asegurado)
            initial_risk=0.00100,
            gain_rr=2.40,
            tick_info={"digits": 5, "point": 0.00001, "bid": 1.30515, "ask": 1.30517},
            m5=None,
        )
        self.assertEqual(stage_2r, "LOCK_1_2")
        self.assertLessEqual(sl_2r, 1.30557)

    def test_fallback_conviction_and_ny_rollover_shield(self):
        from datetime import datetime, timezone
        from unittest.mock import patch
        from src.core.agy_bridge import AgyCLIBridge
        from src.web.app import _is_daily_rollover_blackout

        # 1) 76% APPROVE sin trampa fatal pasa limpio (>= 74%); con trampa fatal HIGH se veta (< 85%)
        with patch.object(AgyCLIBridge, "_detect_binary"), patch.object(AgyCLIBridge, "_record_audit"):
            bridge = AgyCLIBridge()
            with patch.object(
                bridge,
                "invoke_with_fallback",
                side_effect=[
                    {"success": True, "text": '{"trap_detected": false, "severity": "MEDIUM", "critique": "Fricción menor"}', "model_label": "Gemini 4 Carbon (Medium)", "tokens": 100, "elapsed_sec": 5.0},
                    {"success": True, "text": '{"verdict": "APPROVE", "confidence": 76, "optimal_tp_ratio": 2.05, "reasoning": "Tendencia limpia", "risk_warning": "Normal"}', "model_label": "Gemini 4 Carbon (Medium)", "tokens": 100, "elapsed_sec": 5.0},
                ],
            ):
                res_ok = bridge.audit_trade_trigger("NAS100", "BUY", {})
                self.assertEqual(res_ok["verdict"], "APPROVE")

            with patch.object(
                bridge,
                "invoke_with_fallback",
                side_effect=[
                    {"success": True, "text": '{"trap_detected": true, "severity": "HIGH", "critique": "Short squeeze activo"}', "model_label": "Gemini 4 Carbon (Medium)", "tokens": 100, "elapsed_sec": 5.0},
                    {"success": True, "text": '{"verdict": "APPROVE", "confidence": 76, "optimal_tp_ratio": 2.05, "reasoning": "Arriesgado", "risk_warning": "Squeeze"}', "model_label": "Gemini 4 Carbon (Medium)", "tokens": 100, "elapsed_sec": 5.0},
                ],
            ):
                res_veto = bridge.audit_trade_trigger("NAS100", "SELL", {})
                self.assertEqual(res_veto["verdict"], "VETO")

        # 2) Escudo Anti-Rollover NY: bloquea USTEC a las 16:48 NY (21:48 UTC invierno = 17:48 UTC-4), permite a las 18:20 NY y nunca bloquea BTCUSD
        t_rollover = datetime(2026, 12, 1, 21, 48, tzinfo=timezone.utc)
        t_open = datetime(2026, 12, 1, 23, 20, tzinfo=timezone.utc)
        self.assertTrue(_is_daily_rollover_blackout("USTEC", now_utc=t_rollover)[0])
        self.assertFalse(_is_daily_rollover_blackout("USTEC", now_utc=t_open)[0])
        self.assertFalse(_is_daily_rollover_blackout("BTCUSD", now_utc=t_rollover)[0])

    def test_gold_m5_precision_spread_filter_and_nfp_whipsaw_guard(self):
        from src.web.app import _check_high_impact_whipsaw_guard

        nfp_now = {"news": {"high_impact_events": [{"title": "Non-Farm Employment Change", "impact": "High", "minutes_to_event": -1}]}}
        nfp_post5 = {"news": {"high_impact_events": [{"title": "Non-Farm Employment Change", "impact": "High", "minutes_to_event": -5}]}}

        # En el minuto -1 del NFP bloquea el latigazo inicial incluso en Oro
        self.assertTrue(_check_high_impact_whipsaw_guard("XAUUSD.sc", 2.9, 0.5, nfp_now)[0])
        # A los 5 min post-NFP, si el spread de Oro normalizó (2.9 pips <= 4.2) y no hay clímax (0.6 ATR), Oro queda LIBRE
        self.assertFalse(_check_high_impact_whipsaw_guard("XAUUSD.sc", 2.9, 0.6, nfp_post5)[0])
        # Pero si el spread sigue abierto (5.5 pips) o persigue vela climática (+2.1 ATR), protege la entrada
        self.assertTrue(_check_high_impact_whipsaw_guard("XAUUSD.sc", 5.5, 0.6, nfp_post5)[0])
        self.assertTrue(_check_high_impact_whipsaw_guard("XAUUSD.sc", 2.9, 2.1, nfp_post5)[0])


if __name__ == "__main__":
    unittest.main()

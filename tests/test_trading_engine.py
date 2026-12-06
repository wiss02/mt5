"""Pruebas unitarias integrales del motor de trading, riesgo 2%, Candado 1:2, Petróleo Solo Venta y Director Supremo."""

from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import MetaTrader5 as mt5

from src.core.mt5_connector import _resolve_filling_modes, get_pip_size
from src.core.risk_calculator import RiskCalculator
from src.core.manual_trader import ManualTrader
from src.agents.risk_guardian import RiskGuardian
from src.agents.trade_manager import TradeManager
from src.agents.consensus_network import ConsensusNetwork
from src.agents.supreme_director import SupremeDirector


class TradingEngineAuditTests(unittest.TestCase):
    def test_filling_mode_bitmask_resolution(self):
        # Bit 1 = FOK (0), Bit 2 = IOC (1), 0 = RETURN (2)
        self.assertEqual(_resolve_filling_modes(SimpleNamespace(filling_mode=2))[0], mt5.ORDER_FILLING_IOC)
        self.assertEqual(_resolve_filling_modes(SimpleNamespace(filling_mode=1))[0], mt5.ORDER_FILLING_FOK)
        self.assertEqual(_resolve_filling_modes(SimpleNamespace(filling_mode=0))[0], mt5.ORDER_FILLING_RETURN)

    def test_pip_size_consistency_across_asset_classes(self):
        self.assertEqual(get_pip_size("XAUUSD", 3, 0.001), 0.10)
        self.assertEqual(get_pip_size("XAUUSD.sc", 2, 0.01), 0.10)
        self.assertEqual(get_pip_size("USOIL", 3, 0.001), 0.01)
        self.assertEqual(get_pip_size("NAS100", 2, 0.01), 1.0)
        self.assertAlmostEqual(get_pip_size("EURUSD", 5, 0.00001), 0.0001)
        self.assertAlmostEqual(get_pip_size("USDJPY", 3, 0.001), 0.01)

    def test_2pct_lot_calculation_never_exceeds_budget(self):
        calc = RiskCalculator(risk_pct=2.0)
        fake_info = SimpleNamespace(
            digits=2,
            point=0.01,
            trade_tick_size=0.01,
            trade_tick_value_loss=1.0,
            volume_min=0.01,
            volume_max=100.0,
            volume_step=0.01,
        )
        with patch.object(calc, "resolve_symbol", return_value="XAUUSD"), \
             patch("src.core.risk_calculator.mt5.symbol_select", return_value=True), \
             patch("src.core.risk_calculator.mt5.symbol_info", return_value=fake_info):
            # Balance $5,000 -> 2% = $100 risk. Entry 3800, SL 3785 ($15 = 1500 ticks * $1 = $1500 per 1.0 lot)
            # Raw lot = 100 / 1500 = 0.0666... -> floored to 0.06 (never 0.07 which would exceed 2%!)
            lot, details = calc.calculate_lot("XAUUSD", 3800.0, 3785.0, 5000.0, risk_pct=2.0)
        self.assertEqual(lot, 0.06)
        self.assertLessEqual(details["actual_risk_pct"], 2.0)

    def test_oil_strictly_enforces_sell_only_everywhere(self):
        self.assertTrue(RiskCalculator.is_oil_symbol("USOIL"))
        self.assertTrue(RiskCalculator.is_oil_symbol("XTIUSD.sc"))

        # 1. ManualTrader blocks BUY on Oil
        mock_conn = MagicMock()
        mock_conn.is_connected = True
        mock_conn.get_account_summary.return_value = {"balance": 1000.0, "currency": "USD"}
        trader = ManualTrader(connector=mock_conn, risk_pct=2.0)
        res = trader.execute_order("USOIL", action="BUY")
        self.assertFalse(res["success"])
        self.assertIn("SOLO EN VENTA", res["error"])

        # 2. RiskGuardian rejects BUY on Oil
        guardian = RiskGuardian(risk_per_trade_pct=2.0)
        ok, reason, _ = guardian.validate_opportunity(
            symbol="USOIL",
            signal_type="BUY",
            entry_price=70.0,
            sl_price=69.0,
            tp_price=73.0,
            account_summary={"balance": 1000.0, "equity": 1000.0},
            open_positions=[],
            current_spread_pips=2.0,
            tick_info={"point": 0.01, "trade_tick_size": 0.01, "trade_tick_value": 10.0},
        )
        self.assertFalse(ok)
        self.assertIn("SOLO EN VENTA", reason)

        # 3. ConsensusNetwork never outputs BUY execution_plan on Oil
        net = ConsensusNetwork()
        with patch.object(net, "save_debate"):
            debate = net.conduct_debate(
                "USOIL",
                {"current_price": 70.0, "macro_trend": "BULLISH", "signal": "BUY", "score": 90, "rsi": 55.0, "atr": 0.5},
                {"balance": 1000.0, "currency": "USD"},
            )
        self.assertNotEqual(debate["verdict"], "BUY")
        self.assertEqual(debate["execution_plan"]["action"], "SELL")

    def test_trade_manager_locks_profit_at_1_to_2_and_preserves_other_account(self):
        tm = TradeManager(target_rr_trigger=2.0, secure_profit_ratio=1.2)
        tm.managed_positions = {
            "999": {"account_login": 22222, "symbol": "EURUSD", "initial_sl": 1.0900, "price_open": 1.1000}
        }
        mock_conn = MagicMock()
        mock_conn.is_connected = True
        # Open BUY at 3800, initial SL 3790 (1R = 10), current price 3821 (2.1R >= 2.0R)
        mock_conn.get_open_positions.return_value = [{
            "ticket": 101,
            "symbol": "XAUUSD",
            "type": "BUY",
            "price_open": 3800.0,
            "current_price": 3821.0,
            "sl": 3790.0,
            "tp": 3830.0,
        }]
        mock_conn.get_symbol_tick.return_value = {"digits": 2, "point": 0.01, "bid": 3821.0, "ask": 3821.2}
        mock_conn.get_ohlcv.return_value = None
        mock_conn.modify_position.return_value = True

        with patch("src.agents.trade_manager.mt5.positions_get", return_value=[SimpleNamespace(ticket=101)]), \
             patch("src.agents.trade_manager.mt5.account_info", return_value=SimpleNamespace(login=11111)), \
             patch.object(tm, "load_managed_positions", return_value={}), \
             patch.object(tm, "save_managed_positions"):
            actions = tm.monitor_and_manage(mock_conn)

        self.assertEqual(len(actions), 1)
        # 3800 + 1.2 * 10 = 3812.0 (+1.2R locked!)
        mock_conn.modify_position.assert_called_once_with(101, sl=3812.0, tp=3830.0)
        # Other account's ticket 999 was NOT deleted
        self.assertIn("999", tm.managed_positions)

    def test_supreme_director_approves_valid_structure_without_rigid_news_prohibition(self):
        director = SupremeDirector(min_consensus_score=75)
        with patch.object(director, "_save_history"):
            dec = director.audit_dossier(
                connector=None,
                symbol="XAUUSD",
                account={"balance": 5000.0},
                open_positions=[],
                market_scan={
                    "broker_symbol": "XAUUSD",
                    "signal": "BUY",
                    "score": 85,
                    "price_a": 3790.0,
                    "price_b": 3840.0,
                    "ema_respect": True,
                    "acceleration_ratio": 0.8,
                },
                macro_snap={"news": {"status": "HIGH_IMPACT_BLOCK"}, "macro_score_for_gold": -50},
                entry_plan={
                    "symbol": "XAUUSD",
                    "recommended_lot": 0.06,
                    "optimal_sl": 3785.0,
                    "target_1_to_2": 3830.0,
                    "locked_profit_sl_at_1_2": 3818.0,
                    "optimal_tp": 3845.0,
                },
                debate_res={"verdict": "BUY", "consensus_score": 82},
                execute_if_approved=False,
            )
        self.assertTrue(dec["approved"])
        self.assertEqual(dec["proposed_action"], "BUY")

    def test_director_mcp_applies_same_range_veto_before_execution(self):
        director = SupremeDirector()
        conn = MagicMock(is_connected=True)
        conn.get_account_summary.return_value = {"balance": 1000}
        conn.get_open_positions.return_value = []
        scan = {"score": 95, "status": "SCANNED", "signal": "BUY", "range_pos_pct": 90}
        plan = {"symbol": "EURUSD", "action": "BUY", "success": True, "entry_price": 1.10,
                "optimal_sl": 1.09, "optimal_tp": 1.12, "recommended_lot": 0.01}
        with patch.object(director, "_save_history"), \
             patch.object(director.calculator, "resolve_symbol", return_value="EURUSD"), \
             patch.object(director.calculator, "analyze_optimal_entry", return_value=plan), \
             patch.object(director.trade_manager, "monitor_and_manage", return_value=[]), \
             patch.object(director.macro_engine, "get_macro_snapshot", return_value={}), \
             patch.object(director.consensus_net, "conduct_debate", return_value={"verdict": "BUY", "consensus_score": 95}), \
             patch("src.agents.supreme_director.ScoutAgent.analyze_symbol", return_value=scan), \
             patch("src.agents.supreme_director.ManualTrader.execute_order") as order:
            report = director.evaluate_and_command(conn, "EURUSD", execute_if_approved=True)
        self.assertFalse(report["approved"])
        self.assertTrue(any("Anti-Techo" in reason for reason in report["veto_reasons"]))
        self.assertIn("manager_actions", report)
        self.assertIn("macro_summary", report)
        order.assert_not_called()

    def test_supreme_director_blocks_inverted_sl_tp_or_weak_tech_score(self):
        director = SupremeDirector(min_consensus_score=75)
        with patch.object(director, "_save_history"):
            dec = director.audit_dossier(
                connector=None,
                symbol="GBPUSD",
                account={"balance": 5000.0},
                open_positions=[],
                market_scan={
                    "broker_symbol": "GBPUSD",
                    "signal": "HOLD",
                    "score": 30,
                    "current_price": 1.3106,
                    "ema_respect": True,
                    "acceleration_ratio": 0.37,
                },
                macro_snap={"news": {"status": "CLEAR"}, "macro_score_for_gold": 0},
                entry_plan={
                    "symbol": "GBPUSD",
                    "action": "SELL",
                    "entry_price": 1.3106,
                    "recommended_lot": 0.1,
                    "optimal_sl": 1.3116,
                    "optimal_tp": 1.3076,
                },
                debate_res={"verdict": "BUY", "consensus_score": 78},
                execute_if_approved=False,
            )
        self.assertFalse(dec["approved"])

    def test_supreme_director_blocks_selling_oil_at_floor_and_buying_at_ceiling(self):
        director = SupremeDirector(min_consensus_score=75)
        with patch.object(director, "_save_history"):
            oil_floor = director.audit_dossier(
                connector=None,
                symbol="USOIL",
                account={"balance": 5000.0},
                open_positions=[],
                market_scan={
                    "broker_symbol": "USOIL",
                    "signal": "SELL",
                    "score": 85,
                    "current_price": 82.66,
                    "range_pos_pct": 17.0,
                    "dist_ema21_atr": -1.8,
                    "ema_respect": True,
                    "acceleration_ratio": 0.9,
                },
                macro_snap={"news": {"status": "CLEAR"}, "macro_score_for_gold": 0},
                entry_plan={
                    "symbol": "USOIL",
                    "action": "SELL",
                    "entry_price": 82.66,
                    "recommended_lot": 0.13,
                    "optimal_sl": 83.50,
                    "optimal_tp": 80.50,
                },
                debate_res={"verdict": "SELL", "consensus_score": 88},
                execute_if_approved=False,
            )
            gold_roof = director.audit_dossier(
                connector=None,
                symbol="XAUUSD",
                account={"balance": 5000.0},
                open_positions=[],
                market_scan={
                    "broker_symbol": "XAUUSD",
                    "signal": "BUY",
                    "score": 85,
                    "current_price": 3650.0,
                    "range_pos_pct": 88.0,
                    "dist_ema21_atr": 1.9,
                    "ema_respect": True,
                    "acceleration_ratio": 0.9,
                },
                macro_snap={"news": {"status": "CLEAR"}, "macro_score_for_gold": 30},
                entry_plan={
                    "symbol": "XAUUSD",
                    "action": "BUY",
                    "entry_price": 3650.0,
                    "recommended_lot": 0.04,
                    "optimal_sl": 3630.0,
                    "optimal_tp": 3695.0,
                },
                debate_res={"verdict": "BUY", "consensus_score": 88},
                execute_if_approved=False,
            )
        self.assertFalse(oil_floor["approved"])
        self.assertTrue(any("Anti-Piso" in r for r in oil_floor["veto_reasons"]))
        self.assertFalse(gold_roof["approved"])
        self.assertTrue(any("Anti-Techo" in r for r in gold_roof["veto_reasons"]))

    def test_trade_manager_progressive_breakeven_and_partial_lock(self):
        tm = TradeManager()
        mock_conn = MagicMock()
        mock_conn.is_connected = True
        mock_conn.get_ohlcv.return_value = None
        mock_conn.modify_position.return_value = True

        # Stage 0: En +0.95R NO mueve a Break-Even prematuro (deja respirar el trade sin parciales ni BE temprano)
        mock_conn.get_open_positions.return_value = [{
            "ticket": 201,
            "symbol": "XAUUSD",
            "type": "BUY",
            "price_open": 3600.0,
            "current_price": 3609.5,
            "sl": 3590.0,
            "tp": 3626.0,
        }]
        mock_conn.get_symbol_tick.return_value = {"digits": 2, "point": 0.01, "bid": 3609.5, "ask": 3609.7}
        with patch("src.agents.trade_manager.mt5.positions_get", return_value=[SimpleNamespace(ticket=201)]), \
             patch("src.agents.trade_manager.mt5.account_info", return_value=SimpleNamespace(login=11111)), \
             patch.object(tm, "load_managed_positions", return_value={}), \
             patch.object(tm, "save_managed_positions"):
            acts0 = tm.monitor_and_manage(mock_conn)
        self.assertEqual(len(acts0), 0)
        mock_conn.modify_position.assert_not_called()

        # Stage 1: En +1.45R (>= +1.35R) coloca únicamente Break-Even limpio (+0.12R = 3601.20), SIN escalón parcial +0.55R
        mock_conn.get_open_positions.return_value = [{
            "ticket": 201,
            "symbol": "XAUUSD",
            "type": "BUY",
            "price_open": 3600.0,
            "current_price": 3614.5,
            "sl": 3590.0,
            "tp": 3626.0,
        }]
        mock_conn.get_symbol_tick.return_value = {"digits": 2, "point": 0.01, "bid": 3614.5, "ask": 3614.7}
        with patch("src.agents.trade_manager.mt5.positions_get", return_value=[SimpleNamespace(ticket=201)]), \
             patch("src.agents.trade_manager.mt5.account_info", return_value=SimpleNamespace(login=11111)), \
             patch.object(tm, "load_managed_positions", return_value=tm.managed_positions), \
             patch.object(tm, "save_managed_positions"):
            acts1 = tm.monitor_and_manage(mock_conn)
        self.assertEqual(len(acts1), 1)
        self.assertIn("BREAK-EVEN", acts1[0])
        mock_conn.modify_position.assert_called_with(201, sl=3601.2, tp=3626.0)

        # Stage 2: En +2.40R (>= +2.35R) clava al menos 1:2.00 exacto (+2.05R = 3620.50)
        mock_conn.modify_position.reset_mock()
        mock_conn.get_open_positions.return_value = [{
            "ticket": 201,
            "symbol": "XAUUSD",
            "type": "BUY",
            "price_open": 3600.0,
            "current_price": 3624.0,
            "sl": 3601.2,
            "tp": 3630.0,
        }]
        mock_conn.get_symbol_tick.return_value = {"digits": 2, "point": 0.01, "bid": 3624.0, "ask": 3624.2}
        with patch("src.agents.trade_manager.mt5.positions_get", return_value=[SimpleNamespace(ticket=201)]), \
             patch("src.agents.trade_manager.mt5.account_info", return_value=SimpleNamespace(login=11111)), \
             patch.object(tm, "load_managed_positions", return_value=tm.managed_positions), \
             patch.object(tm, "save_managed_positions"):
            acts2 = tm.monitor_and_manage(mock_conn)
        self.assertEqual(len(acts2), 1)
        self.assertIn("CANDADO 1:2", acts2[0])
        mock_conn.modify_position.assert_called_with(201, sl=3620.5, tp=3630.0)

        # Rejected SL modification (e.g. Algo Trading OFF 10027) must emit explicit critical alert
        mock_conn.modify_position.return_value = False
        mock_conn.last_modify_error = "retcode=10027 (AutoTrading disabled by client)"
        mock_conn.get_open_positions.return_value = [{
            "ticket": 201,
            "symbol": "XAUUSD",
            "type": "BUY",
            "price_open": 3600.0,
            "current_price": 3626.0,
            "sl": 3620.5,
            "tp": 3630.0,
        }]
        mock_conn.get_symbol_tick.return_value = {"digits": 2, "point": 0.01, "bid": 3626.0, "ask": 3626.2}
        with patch("src.agents.trade_manager.mt5.positions_get", return_value=[SimpleNamespace(ticket=201)]), \
             patch("src.agents.trade_manager.mt5.account_info", return_value=SimpleNamespace(login=11111)), \
             patch.object(tm, "load_managed_positions", return_value=tm.managed_positions), \
             patch.object(tm, "save_managed_positions"):
            acts3 = tm.monitor_and_manage(mock_conn)
        self.assertEqual(len(acts3), 1)
        self.assertIn("ALERTA CRÍTICA SL", acts3[0])
        self.assertIn("10027", acts3[0])


if __name__ == "__main__":
    unittest.main()

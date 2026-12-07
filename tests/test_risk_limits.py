import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, mock_open, patch

from src.agents.brain_agent import BrainAgent
from src.agents.consensus_network import ConsensusNetwork
from src.agents.risk_guardian import RiskGuardian
from src.agents.supreme_director import SupremeDirector
from src.core.ai_profiles import load_profile_config, save_profile_config
from src.core.manual_trader import ManualTrader
from src.core.mt5_connector import MT5Connector, mt5
from src.core.risk_calculator import RiskCalculator


BROKER = {
    "point": 0.01,
    "digits": 2,
    "trade_tick_size": 0.01,
    "trade_tick_value": 1.0,
    "trade_tick_value_loss": 2.0,
    "volume_min": 0.01,
    "volume_max": 10.0,
    "volume_step": 0.01,
}


class RiskLimitTests(unittest.TestCase):
    def setUp(self):
        self.calc = RiskCalculator()
        self.guardian = RiskGuardian(risk_per_trade_pct=5.0)

    def calculate_lot(self, balance, specs, risk_pct=5.0):
        with patch.object(self.calc, "resolve_symbol", return_value="XAUUSD"), \
             patch.object(mt5, "symbol_select", return_value=True), \
             patch.object(mt5, "symbol_info", return_value=SimpleNamespace(**specs)):
            return self.calc.calculate_lot("XAUUSD", 100.0, 90.0, balance, risk_pct)

    def validate(self, balance, currency, specs):
        with patch("src.agents.risk_guardian.load_profile_config", return_value={"max_usd_correlated_positions": 2}):
            return self.guardian.validate_opportunity(
                "XAUUSD", "BUY", 100.0, 90.0, 130.0,
                {"balance": balance, "equity": balance, "currency": currency},
                [], 1.0, specs,
            )

    def test_common_sizing_caps_requested_risk_and_uses_account_currency(self):
        for balance, currency, loss_value in ((2_000.0, "USD", 2.0), (200_000.0, "USC", 200.0)):
            with self.subTest(currency=currency):
                specs = dict(BROKER, trade_tick_value_loss=loss_value)
                lot, details = self.calculate_lot(balance, specs)
                approved, _, guardian_lot = self.validate(balance, currency, specs)
                self.assertTrue(approved)
                self.assertEqual(lot, guardian_lot)
                self.assertEqual(lot, 0.02)
                self.assertEqual(details["actual_risk_pct"], 2.0)
                self.assertEqual(details["actual_risk_amount"], balance / 50)

    def test_minimum_even_slightly_above_limit_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "lote mínimo"):
            self.calculate_lot(999.99999, BROKER)
        approved, reason, lot = self.validate(999.99999, "USD", BROKER)
        self.assertFalse(approved)
        self.assertEqual(lot, 0.0)
        self.assertIn("lote mínimo", reason)
        self.assertEqual(self.calculate_lot(1000.0, BROKER)[0], 0.01)

    def test_no_assumed_value_when_tick_loss_or_tick_size_is_invalid(self):
        for field, value in (("trade_tick_value_loss", 0.0), ("trade_tick_value_loss", float("nan")),
                             ("trade_tick_value_loss", float("inf")), ("trade_tick_size", 0.0)):
            with self.subTest(field=field, value=value):
                specs = dict(BROKER, **{field: value})
                with self.assertRaisesRegex(ValueError, "tick"):
                    self.calculate_lot(5000.0, specs)
                self.assertFalse(self.validate(5000.0, "USD", specs)[0])

        missing = {key: value for key, value in BROKER.items() if key != "trade_tick_value_loss"}
        with self.assertRaisesRegex(ValueError, "Valor de tick"):
            self.calculate_lot(5000.0, missing)

    def test_oil_alias_uses_matching_symbol_with_broker_suffix(self):
        self.assertTrue(RiskCalculator.is_oil_symbol("WTI.sc"))
        self.assertTrue(RiskCalculator.is_oil_symbol("BRENTm"))
        self.assertFalse(RiskCalculator.is_oil_symbol("AXTIUSD"))

    def test_consensus_does_not_invent_lot_when_tick_data_is_missing(self):
        network = ConsensusNetwork()
        market = {"current_price": 100.0, "atr": 1.0}
        account = {"balance": 1000.0}
        plan = {"success": True, "action": "BUY", "entry_price": 100.0, "optimal_sl": 90.0, "recommended_lot": 99.0}
        result = network._build_execution_plan("XAUUSD", "BUY", market, plan, account)
        self.assertIsNone(result["lot_2pct"])
        self.assertIn("tick", result["risk_error"])
        result = network._build_execution_plan("XAUUSD", "BUY", dict(market, tick_info=BROKER), plan, account)
        self.assertEqual(result["lot_2pct"], 0.01)

    def test_risk_budget_preserves_lower_limit_and_floors_small_steps(self):
        specs = dict(BROKER, volume_min=1e-5, volume_step=1e-5)
        lot, details = self.calculate_lot(1000.0, specs, risk_pct=1.25)
        self.assertEqual(lot, 0.00625)
        self.assertEqual(details["actual_risk_pct"], 1.25)
        with self.assertRaisesRegex(ValueError, "Porcentaje de riesgo"):
            self.calculate_lot(1000.0, specs, risk_pct=-1.0)

    def test_caps_legacy_and_saved_usd_correlation_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profiles.json"
            for value, expected in ((6, 2), ("3", 2), (1, 1), (0, 1), ("inválido", 2)):
                with self.subTest(value=value):
                    config = {"max_usd_correlated_positions": value}
                    path.write_text(json.dumps(config), encoding="utf-8")
                    self.assertEqual(load_profile_config(path)["max_usd_correlated_positions"], expected)
                    self.assertEqual(save_profile_config(config, path)["max_usd_correlated_positions"], expected)

    def send_order(self, *, balance=1000.0, ask=100.0, positions=(), volume=0.01,
                   expected_login=123, specs=None, broker_profit=-20.0, bid=None,
                   tick_age=1, server="Exness-MT5", feed_offset_hours=0):
        connector = MT5Connector()
        connector.is_connected = True
        fake_symbol = SimpleNamespace(**(specs or BROKER), filling_mode=1, visible=True)
        fake_result = SimpleNamespace(retcode=mt5.TRADE_RETCODE_DONE, order=7, volume=volume, price=ask)
        now = datetime(2026, 11, 26, 12, tzinfo=timezone.utc)
        tick_time = int((now + timedelta(hours=feed_offset_hours, seconds=-tick_age)).timestamp())
        tick = SimpleNamespace(ask=ask, bid=bid if bid is not None else ask - 0.01, time=tick_time)
        with patch.object(mt5, "symbol_info", return_value=fake_symbol), \
             patch.object(mt5, "symbol_info_tick", return_value=tick), \
             patch.object(mt5, "account_info", return_value=SimpleNamespace(balance=balance, login=123, server=server)), \
             patch.object(mt5, "positions_get", return_value=positions), \
             patch.object(mt5, "order_calc_profit", return_value=broker_profit), \
             patch.object(mt5, "order_send", return_value=fake_result) as send, \
             patch("src.core.mt5_connector.datetime", wraps=datetime) as clock, \
             patch("src.agents.risk_guardian.load_profile_config", return_value={"max_usd_correlated_positions": 2}):
            clock.now.return_value = now
            result = connector.open_order("XAUUSD", "BUY", volume, 90.0, 130.0, expected_login=expected_login)
            return result, send

    def test_send_checks_fresh_price_balance_volume_and_account(self):
        for options in ({"ask": 100.01}, {"balance": 999.99}, {"volume": 0.009},
                        {"volume": 0.02}, {"expected_login": 987}):
            with self.subTest(options=options):
                result, send = self.send_order(**options)
                self.assertFalse(result["success"])
                send.assert_not_called()
        result, send = self.send_order()
        self.assertTrue(result["success"])
        self.assertEqual(result["calculation_details"]["actual_risk_pct"], 2.0)
        send.assert_called_once()

    def test_send_checks_the_broker_calculation_in_account_currency(self):
        for broker_profit in (-20.00001, None, float("nan")):
            with self.subTest(broker_profit=broker_profit):
                result, send = self.send_order(broker_profit=broker_profit)
                self.assertIn("pérdida al sl calculada por mt5", result["error"].casefold())
                send.assert_not_called()

    def test_send_blocks_crossed_quotes_stale_ticks_future_ticks_and_wide_spreads(self):
        max_spread = self.guardian._max_spread_for("XAUUSD") * 0.10
        for options, error in (
            ({"bid": 100.01}, "tick"),
            ({"tick_age": 61}, "desactualizada"),
            ({"tick_age": -6}, "hora no válida"),
            ({"bid": round(100.0 - max_spread - 0.01, 2)}, "Spread elevado"),
        ):
            with self.subTest(options=options):
                result, send = self.send_order(**options)
                self.assertIn(error, result["error"])
                send.assert_not_called()
        result, send = self.send_order(
            bid=round(100.0 - max_spread, 2), tick_age=60, server="VantageInternational-Live", feed_offset_hours=2
        )
        self.assertTrue(result["success"])
        send.assert_called_once()

    def test_symbol_tick_preserves_candle_time_and_reports_normalized_utc(self):
        connector = MT5Connector()
        connector.is_connected = True
        now = datetime(2026, 7, 15, 12, tzinfo=timezone.utc)
        tick_time = int((now + timedelta(hours=3)).timestamp())
        tick = SimpleNamespace(bid=99.99, ask=100.0, time=tick_time)
        symbol = SimpleNamespace(**BROKER, trade_contract_size=100.0)
        with patch.object(mt5, "symbol_info", return_value=symbol), \
             patch.object(mt5, "symbol_select", return_value=True), \
             patch.object(mt5, "symbol_info_tick", return_value=tick), \
             patch.object(mt5, "account_info", return_value=SimpleNamespace(server="VantageInternational-Live")), \
             patch("src.core.mt5_connector.datetime", wraps=datetime) as clock:
            clock.now.return_value = now
            quote = connector.get_symbol_tick("XAUUSD.sc")
        self.assertEqual(quote["time"], datetime.fromtimestamp(tick_time))
        self.assertEqual(quote["time_utc"], now)
        self.assertIs(quote["time_utc"].tzinfo, timezone.utc)

    def test_send_rejects_third_same_direction_position_and_missing_data(self):
        positions = (
            SimpleNamespace(symbol="EURUSD.sc", type=mt5.ORDER_TYPE_BUY),
            SimpleNamespace(symbol="USDJPY.sc", type=mt5.ORDER_TYPE_SELL),
        )
        result, send = self.send_order(positions=positions)
        self.assertIn("Escudo de Correlación USD", result["error"])
        send.assert_not_called()
        result, send = self.send_order(positions=None)
        self.assertFalse(result["success"])
        send.assert_not_called()

    def test_manual_rejects_actual_explicit_stop_when_minimum_exceeds_risk(self):
        connector = Mock()
        connector.get_account_summary.return_value = {"balance": 1000.0, "currency": "USD", "login": 123}
        connector.get_symbol_tick.return_value = {"ask": 100.0, "bid": 99.99, "point": 0.01, "digits": 2}
        trader = ManualTrader.__new__(ManualTrader)
        trader.connector = connector
        trader.calculator = self.calc
        analysis = {"success": True, "symbol": "XAUUSD", "action": "BUY", "optimal_sl": 95.0}
        with patch.object(self.calc, "analyze_optimal_entry", return_value=analysis), \
             patch.object(self.calc, "resolve_symbol", return_value="XAUUSD"), \
             patch.object(mt5, "symbol_select", return_value=True), \
             patch.object(mt5, "symbol_info", return_value=SimpleNamespace(**BROKER)):
            result = trader.execute_order("XAUUSD", action="BUY", sl_price=89.99, risk_pct=5.0)
        self.assertFalse(result["success"])
        self.assertIn("lote mínimo", result["error"])
        connector.open_order.assert_not_called()

    def make_brain(self):
        brain = BrainAgent.__new__(BrainAgent)
        brain.connector = Mock()
        brain.connector.get_account_summary.return_value = {"balance": 2000.0, "equity": 2000.0, "login": 123}
        brain.connector.get_open_positions.return_value = []
        brain.connector.open_order.return_value = {"success": True, "volume": 0.02}
        brain.trade_manager = Mock()
        brain.trade_manager.monitor_and_manage.return_value = []
        brain.scout = Mock()
        brain.scout.scan_all.return_value = [{
            "symbol": "XAUUSD", "broker_symbol": "XAUUSD", "signal": "BUY", "status": "SCANNED",
            "tick_info": BROKER, "structure_change": "BOS", "score": 85, "range_pos_pct": 60.0,
        }]
        brain.risk_calculator = Mock()
        brain.risk_calculator.analyze_optimal_entry.return_value = {
            "success": True, "action": "BUY", "entry_price": 100.0, "optimal_sl": 90.0, "optimal_tp": 130.0,
        }
        brain.consensus_network = Mock()
        brain.consensus_network.conduct_debate.return_value = {
            "verdict": "BUY", "consensus_score": 90, "risk_approved": True,
            "execution_plan": {"action": "BUY", "entry_price": 100.0, "sl": 90.0, "tp": 130.0, "lot_2pct": 5.0},
        }
        brain.supreme_director = Mock()
        brain.supreme_director.audit_dossier.return_value = {"approved": True, "proposed_action": "BUY"}
        brain.risk_guardian = self.guardian
        brain.macro_engine = None
        brain.auto_trade = True
        brain.logs = []
        return brain

    def run_brain(self, brain):
        with patch.object(brain, "log"), patch("src.agents.brain_agent.open", mock_open()), \
             patch("src.agents.brain_agent.os.makedirs"), \
             patch("src.agents.risk_guardian.load_profile_config", return_value={"max_usd_correlated_positions": 2}):
            return brain.run_cycle()

    def test_brain_executes_only_the_guardian_lot(self):
        brain = self.make_brain()
        state = self.run_brain(brain)
        self.assertEqual(brain.connector.open_order.call_args.kwargs["volume"], 0.02)
        self.assertEqual(state["scanned_markets"][0]["structure_change"], "BOS")
        self.assertEqual(state["decision_events"][0]["lot"], 0.02)

    def test_brain_blocks_a_real_anti_ceiling_decree_despite_a_high_consensus(self):
        brain = self.make_brain()
        brain.scout.scan_all.return_value[0]["range_pos_pct"] = 82.0
        director = SupremeDirector.__new__(SupremeDirector)
        director.min_consensus_score = 75
        director.decision_history = []
        director._save_history = Mock()
        brain.supreme_director = director
        brain.scout.scan_all.return_value[0]["_journal_instance"] = Mock(
            **{"check_symbol_cooldown.return_value": (True, "Enfriamiento cumplido")}
        )
        state = self.run_brain(brain)
        event = state["decision_events"][0]
        self.assertFalse(event["approved"])
        self.assertIn("Anti-Techo", event["reason"])
        brain.connector.open_order.assert_not_called()

    def test_brain_blocks_missing_decree_invalid_plan_and_committee_veto(self):
        for scenario in ("no_decree", "audit_failure", "failed_plan", "missing_level", "changed_level", "committee_veto"):
            with self.subTest(scenario=scenario):
                brain = self.make_brain()
                debate = brain.consensus_network.conduct_debate.return_value
                if scenario == "no_decree":
                    brain.supreme_director.audit_dossier.return_value = None
                elif scenario == "audit_failure":
                    brain.supreme_director.audit_dossier.side_effect = RuntimeError("Fallo simulado")
                elif scenario == "failed_plan":
                    brain.risk_calculator.analyze_optimal_entry.return_value = {"success": False}
                elif scenario == "missing_level":
                    debate["execution_plan"].pop("tp")
                    brain.scout.scan_all.return_value[0]["tp_price"] = 130.0
                elif scenario == "changed_level":
                    debate["execution_plan"]["tp"] = 140.0
                elif scenario == "committee_veto":
                    debate["risk_approved"] = False
                state = self.run_brain(brain)
                self.assertFalse(state["decision_events"][0]["approved"])
                brain.connector.open_order.assert_not_called()

    def test_gold_vip_priority_reserves_usd_and_global_slots_for_xauusd(self):
        from src.agents.risk_guardian import (
            gold_or_duplicate_symbol_veto,
            non_gold_capacity_veto,
            usd_correlation_veto,
        )

        with patch("src.agents.risk_guardian.load_profile_config", return_value={"max_usd_correlated_positions": 2}):
            # 1) Con EURUSD BUY abierta (1/2 SHORT_USD), GBPUSD BUY se bloquea, pero XAUUSD BUY SÍ entra
            one_fx = [{"symbol": "EURUSD", "type": "BUY", "price_open": 1.0860, "sl": 1.0845}]
            fx_veto = usd_correlation_veto("GBPUSD", "BUY", one_fx)
            self.assertIsNotNone(fx_veto)
            self.assertIn("Reserva VIP Oro", fx_veto)
            self.assertIsNone(usd_correlation_veto("XAUUSD", "BUY", one_fx))

            # 2) Con 2 activos secundarios abiertos, un 3.º secundario se bloquea dejando 2/4 cupos para XAUUSD
            two_secondary = [
                {"symbol": "EURUSD", "type": "BUY"},
                {"symbol": "USTEC", "type": "SELL"},
            ]
            sec_veto = non_gold_capacity_veto("USOIL", two_secondary, 4)
            self.assertIsNotNone(sec_veto)
            self.assertIn("Prioridad VIP Oro", sec_veto)
            self.assertIsNone(non_gold_capacity_veto("XAUUSD", two_secondary, 4))

            # 3) Doble Cupo Especial en Oro: permite 2.ª entrada en la MISMA dirección tras +$1.20 o Break-Even
            gold_one_flat = [{
                "symbol": "XAUUSD",
                "type": "BUY",
                "price_open": 3760.00,
                "current_price": 3760.30,
                "sl": 3754.00,
                "profit": 3.0,
                "magic": 998899,
            }]
            # Bloquea dirección opuesta y bloquea disparo simultáneo sin avance >= $1.20
            self.assertIn("Conflicto direccional", gold_or_duplicate_symbol_veto("XAUUSD", "SELL", gold_one_flat))
            self.assertIn("2.º Cupo VIP Oro en espera", gold_or_duplicate_symbol_veto("XAUUSD", "BUY", gold_one_flat, caller_magic=998920))

            # Al avanzar >= $1.20 en ganancia con otro especialista (o en Break-Even), aprueba el 2.º tiro VIP
            gold_one_winning = [dict(gold_one_flat[0], current_price=3761.80, profit=18.0)]
            self.assertIsNone(
                gold_or_duplicate_symbol_veto("XAUUSD", "BUY", gold_one_winning, current_price=3761.80, caller_magic=998920)
            )
            self.assertIsNone(usd_correlation_veto("XAUUSD", "BUY", gold_one_winning))

            # Una 3.ª entrada en XAUUSD siempre se bloquea (tope 2/2)
            two_gold = [gold_one_winning[0], dict(gold_one_winning[0], magic=998920)]
            self.assertIn("2/2", gold_or_duplicate_symbol_veto("XAUUSD", "BUY", two_gold, caller_magic=998910))
            self.assertIn("Escudo de Correlación USD", usd_correlation_veto("XAUUSD", "BUY", two_gold))


if __name__ == "__main__":
    unittest.main()

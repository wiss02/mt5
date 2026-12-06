import importlib.util
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from src.core.agy_bridge import AgyCLIBridge


class CLIAccountContextTests(unittest.TestCase):
    def setUp(self):
        with patch.object(AgyCLIBridge, "_detect_binary"):
            self.bridge = AgyCLIBridge()
        self.bridge.is_available = Mock(return_value=True)
        self.bridge.audit_trade_trigger = Mock(return_value={"success": True, "verdict": "APPROVE"})
        self.now = 1000
        self.workers = []
        for attribute, kwargs in (
            ("load_bridge_status", {"return_value": {"enabled": True}}),
            ("load_profile_config", {"return_value": {"alert_cooldown_minutes": 5}}),
            ("time.monotonic", {"side_effect": lambda: self.now}),
            ("threading.Thread", {"side_effect": self.queue_worker}),
        ):
            patcher = patch(f"src.core.agy_bridge.{attribute}", **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)

    def queue_worker(self, *, target, **kwargs):
        return Mock(start=lambda: self.workers.append(target))

    def submit(self, context, broker_symbol, callback=None):
        return self.bridge.submit_trigger_audit_async(
            "BTCUSD", "SELL", {}, callback, account_context=context, broker_symbol=broker_symbol
        )

    def test_scope_isolates_pending_cooldown_and_consumed_approval(self):
        self.assertTrue(self.submit("demo", "BTCUSD.x"))
        self.assertFalse(self.submit("demo", "BTCUSD.x"))
        self.assertTrue(self.submit("real", "BTCUSD.x"))
        self.assertTrue(self.submit("demo", "BTCUSD.X"))
        self.workers.pop(0)()
        approval = self.bridge.get_cached_verdict("BTCUSD.x", "SELL", account_context="demo")
        self.assertIsNotNone(approval)
        self.assertIsNone(self.bridge.get_cached_verdict("BTCUSD.x", "SELL", account_context="real"))
        self.assertIsNone(self.bridge.get_cached_verdict("BTCUSD.X", "SELL", account_context="demo"))
        self.assertFalse(self.submit("demo", "BTCUSD.x"))
        self.assertTrue(self.bridge.claim_trigger("demo", "BTCUSD.x", "SELL", approval))
        self.assertFalse(self.bridge.claim_trigger("demo", "BTCUSD.x", "SELL", approval))

    def test_late_response_does_not_call_back_or_publish(self):
        callback = Mock()

        def late_response(**kwargs):
            self.now += self.bridge.TRIGGER_MAX_AGE_SEC + 1
            return {"success": True, "verdict": "APPROVE"}

        self.bridge.audit_trade_trigger.side_effect = late_response
        self.assertTrue(self.submit("demo", "BTCUSD.x", callback))
        self.workers.pop(0)()
        callback.assert_not_called()
        self.assertIsNone(self.bridge.get_cached_verdict("BTCUSD.x", "SELL", account_context="demo"))

    def test_dispatch_guard_requires_original_connection_and_current_pilot(self):
        path = Path(__file__).resolve().parents[1] / "src" / "web" / "app.py"
        spec = importlib.util.spec_from_file_location("cli_account_context_test_app", path)
        app = importlib.util.module_from_spec(spec)
        with patch("src.core.trade_journal.TradeJournal"), patch("src.core.alert_queue.AlertQueueManager"):
            spec.loader.exec_module(app)
        service = Mock()
        service.status.return_value = {"connected": True, "account_context": "real"}
        service.cli_auto_trade_enabled.return_value = True
        bridge = Mock()
        approval = {"verdict": "APPROVE"}
        with patch.object(app, "load_bridge_status", return_value={"enabled": True}):
            self.assertFalse(app._claim_cli_execution(service, bridge, "demo", "BTCUSD.x", "SELL", approval))
            service.status.return_value["account_context"] = "demo-reconnected"
            self.assertFalse(app._claim_cli_execution(service, bridge, "demo", "BTCUSD.x", "SELL", approval))
            service.status.return_value["account_context"] = "demo"
            service.cli_auto_trade_enabled.return_value = False
            self.assertFalse(app._claim_cli_execution(service, bridge, "demo", "BTCUSD.x", "SELL", approval))
            bridge.claim_trigger.assert_not_called()
            service.cli_auto_trade_enabled.return_value = True
            self.assertTrue(app._claim_cli_execution(service, bridge, "demo", "BTCUSD.x", "SELL", approval))
            bridge.claim_trigger.assert_called_once_with("demo", "BTCUSD.x", "SELL", approval)

"""Pruebas del Guardián de Bots (8090) y de los blindajes de auto-acople DEMO/REAL."""
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.core.mt5_connector import auto_trade_allowed_after_attach, detect_account_mode  # noqa: E402
from src.supervisor import guardian as g  # noqa: E402


class AccountModeDetectionTests(unittest.TestCase):
    def test_trade_mode_real_and_demo(self):
        self.assertEqual(detect_account_mode(SimpleNamespace(trade_mode=2)), "REAL")
        self.assertEqual(detect_account_mode(SimpleNamespace(trade_mode=0)), "DEMO")
        self.assertEqual(detect_account_mode(SimpleNamespace(trade_mode=1)), "DEMO")

    def test_untrusted_values_are_ignored(self):
        self.assertIsNone(detect_account_mode(SimpleNamespace()))
        self.assertIsNone(detect_account_mode(SimpleNamespace(trade_mode=mock.MagicMock())))
        self.assertIsNone(detect_account_mode(SimpleNamespace(trade_mode=True)))
        self.assertIsNone(detect_account_mode(SimpleNamespace(trade_mode=7)))


class AutoAttachSafetyTests(unittest.TestCase):
    def test_same_mode_keeps_auto_trade(self):
        self.assertTrue(auto_trade_allowed_after_attach("REAL", "REAL", True))
        self.assertTrue(auto_trade_allowed_after_attach("demo", "DEMO", True))

    def test_cross_mode_disables_auto_trade(self):
        # Auto-Trade dejado en DEMO nunca se hereda al acoplarse a la ventana REAL.
        self.assertFalse(auto_trade_allowed_after_attach("DEMO", "REAL", True))
        self.assertFalse(auto_trade_allowed_after_attach("REAL", "DEMO", True))

    def test_off_stays_off(self):
        self.assertFalse(auto_trade_allowed_after_attach("DEMO", "DEMO", False))


class GuardianSpecTests(unittest.TestCase):
    def test_six_panels_with_expected_ports(self):
        specs = g.build_bot_specs(bybit_mode="DEMO")
        self.assertEqual([s.port for s in specs], [8000, 8010, 8020, 8030, 8040, 8050])
        self.assertEqual(len({s.key for s in specs}), 6)

    def test_bybit_auto_only_outside_real(self):
        demo = {s.key: s for s in g.build_bot_specs(bybit_mode="DEMO")}["bybit_8050"]
        real = {s.key: s for s in g.build_bot_specs(bybit_mode="REAL")}["bybit_8050"]
        self.assertIn("--auto", demo.args)
        self.assertNotIn("--auto", real.args)

    def test_read_env_value_without_exposing_others(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / ".env"
            env.write_text("# c\nSECRET=xyz\nBYBIT_ACTIVE_MODE = REAL\n", encoding="utf-8")
            with mock.patch.dict("os.environ", {}, clear=False):
                import os
                os.environ.pop("BYBIT_ACTIVE_MODE", None)
                self.assertEqual(g.read_env_value("BYBIT_ACTIVE_MODE", env), "REAL")
                self.assertEqual(g.read_env_value("MISSING", env), "")


class GuardianLogicTests(unittest.TestCase):
    def test_backoff_progression_and_cap(self):
        self.assertEqual(g.compute_backoff(1), 5.0)
        self.assertEqual(g.compute_backoff(2), 10.0)
        self.assertEqual(g.compute_backoff(3), 20.0)
        self.assertEqual(g.compute_backoff(50), g.BACKOFF_MAX_S)

    def test_summarize_bot_state(self):
        s = g.summarize_bot_state({
            "mode": "real", "auto_trade": True, "connected": True,
            "account": {"login": 1, "balance": 10.0, "currency": "USC"},
            "open_positions": [{}, {}],
        })
        self.assertEqual(s["mode"], "REAL")
        self.assertTrue(s["auto_trade"])
        self.assertEqual(s["open_positions"], 2)
        self.assertEqual(s["currency"], "USC")
        self.assertEqual(g.summarize_bot_state("x"), {})

    def _guardian(self):
        spec = g.BotSpec("t_1", "Test", 65001, ["noop.py"])
        return g.BotGuardian([spec], python_exe=sys.executable)

    def test_crashed_process_is_scheduled_for_restart(self):
        guard = self._guardian()
        bot = guard.bots["t_1"]
        bot.proc = mock.Mock(pid=1, returncode=3)
        bot.proc.poll.return_value = 3
        bot.started_at = time.time() - 5
        with mock.patch.object(g, "tail_file", return_value="Traceback"):
            guard.check_once()
        self.assertEqual(bot.status, "CAÍDO")
        self.assertEqual(bot.last_exit_code, 3)
        self.assertIsNone(bot.proc)
        self.assertGreater(bot.next_start_at, time.time())

    def test_restart_spawns_after_backoff_elapsed(self):
        guard = self._guardian()
        bot = guard.bots["t_1"]
        bot.started_at = time.time() - 100
        bot.next_start_at = time.time() - 1
        with mock.patch.object(g, "port_is_listening", return_value=False), \
             mock.patch.object(guard, "_spawn") as spawn:
            guard.check_once()
        spawn.assert_called_once_with(bot)
        self.assertEqual(bot.restarts, 1)

    def test_hung_own_process_is_terminated_after_max_fails(self):
        guard = self._guardian()
        bot = guard.bots["t_1"]
        proc = mock.Mock(pid=42)
        proc.poll.return_value = None
        bot.proc = proc
        bot.started_at = time.time() - g.STARTUP_GRACE_S - 10
        with mock.patch.object(g, "http_healthy", return_value=False):
            for _ in range(g.MAX_HEALTH_FAILS):
                bot.last_health_at = 0
                guard.check_once()
        proc.terminate.assert_called_once()
        self.assertEqual(bot.status, "REINICIANDO")

    def test_external_panel_is_never_killed(self):
        guard = self._guardian()
        bot = guard.bots["t_1"]
        bot.external = True
        with mock.patch.object(g, "http_healthy", return_value=False), \
             mock.patch.object(g, "port_is_listening", return_value=True):
            for _ in range(g.MAX_HEALTH_FAILS):
                bot.last_health_at = 0
                guard.check_once()
        self.assertTrue(bot.external)
        self.assertIn("no es del Guardián", bot.last_event)

    def test_existing_panel_is_adopted_not_duplicated(self):
        guard = self._guardian()
        with mock.patch.object(g, "port_is_listening", return_value=True), \
             mock.patch.object(guard, "_spawn") as spawn:
            guard.start_all()
        spawn.assert_not_called()
        self.assertTrue(guard.bots["t_1"].external)

    def test_paused_bot_is_not_restarted(self):
        guard = self._guardian()
        guard.pause("t_1")
        with mock.patch.object(guard, "_spawn") as spawn:
            guard.check_once()
        spawn.assert_not_called()
        self.assertEqual(guard.bots["t_1"].status, "PAUSADO")

    def test_dashboard_renders(self):
        guard = self._guardian()
        html_txt = g.render_dashboard(guard.snapshot())
        self.assertIn("Guardián de Bots Nexus", html_txt)
        self.assertIn("/api/restart/t_1", html_txt)


if __name__ == "__main__":
    unittest.main()

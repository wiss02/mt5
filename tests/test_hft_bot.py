"""
Suite de pruebas unitarias para Nexus HFT Turbo:
- TickOrderFlowAnalyzer (velocidad, Tick Delta %, absorción y spread spike)
- MicroLiquidityMapper y HFTEntryArchitect (VWAP, POC, FVG, Precio A -> Precio B,
  Petróleo SOLO VENTA, Anti-Piso/Anti-Techo, Oro sin veto por noticias, Lotaje <= 2% USD/USC)
- HFTCommittee (5 nodos en español claro, Escudo USD, Lecciones DuckDB)
- HFTTradeManager (Fase 0, BE +0.12R, Cobro Directo 1:2.05, Candado +1.65R/+2.00R + Runner)
- Servidor Web Puerto 8020 y Herramientas MCP HFT
"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pandas as pd

from src.hft.engine import HFT_STATE_FILE, NexusHFTEngine
from src.hft.fast_trade_manager import HFTTradeManager
from src.hft.hft_committee import HFTCommittee
from src.hft.microstructure_engine import (
    HFTEntryArchitect,
    MicroLiquidityMapper,
    TickOrderFlowAnalyzer,
)
from src.hft.web_app import ASSETS, HFTPanelHandler


def _build_ohlcv(
    start: float,
    end: float,
    count: int = 120,
    step_sec: int = 60,
    spread_w: float = 1.5,
    wick_top: float = 0.0,
    wick_bot: float = 0.0,
) -> pd.DataFrame:
    base = np.linspace(start, end, count)
    bullish = end >= start
    rows = []
    t0 = 1_765_000_000
    for i, px in enumerate(base):
        op = px - 0.35 if bullish else px + 0.35
        cl = px + 0.35 if bullish else px - 0.35
        hi = max(op, cl) + spread_w * 0.4 + (wick_top if i == count - 1 else 0.0)
        lo = min(op, cl) - spread_w * 0.4 - (wick_bot if i == count - 1 else 0.0)
        rows.append({
            "time": pd.to_datetime(t0 + i * step_sec, unit="s"),
            "open": float(op),
            "high": float(hi),
            "low": float(lo),
            "close": float(cl),
            "volume": float(120 + (i % 7) * 15),
        })
    return pd.DataFrame(rows)


class _DummyHFTConnector:
    def __init__(self, currency: str = "USD", balance: float = 10000.0):
        self.active_mode = "REAL" if currency == "USC" else "DEMO"
        self.is_connected = True
        self.currency = currency
        self.balance = balance
        self.closed_tickets = []
        self.modified_calls = []
        self.opened_orders = []
        self.positions = []
        self.frames = {}
        self.ticks = {}

    def get_account_summary(self):
        return {
            "mode": self.active_mode,
            "login": 83132842 if self.currency == "USD" else 36465514,
            "server": "Exness-MT5Trial12" if self.currency == "USD" else "VantageMarkets-Live 5",
            "currency": self.currency,
            "leverage": 500,
            "balance": self.balance,
            "equity": self.balance,
            "free_margin": self.balance,
            "margin": 0.0,
            "floating_profit": 0.0,
            "algo_trading_enabled": True,
        }

    def get_symbol_tick(self, symbol: str):
        return self.ticks.get(symbol)

    def get_recent_ticks(self, symbol: str, count: int = 250, lookback_sec: int = 120):
        t = self.ticks.get(symbol)
        if not t:
            return []
        base_t = int(t["time"].timestamp()) if isinstance(t["time"], datetime) else int(t["time"])
        out = []
        for i in range(25):
            delta = (i - 24) * 0.05
            out.append({
                "time": base_t - 10 + (i // 3),
                "time_msc": (base_t - 10) * 1000 + i * 350,
                "bid": round(t["bid"] + delta, t["digits"]),
                "ask": round(t["ask"] + delta, t["digits"]),
                "volume": 2.0,
                "flags": 32,
            })
        return out

    def get_ohlcv(self, symbol: str, timeframe: str = "M1", count: int = 120):
        return self.frames.get((symbol, timeframe))

    def get_open_positions(self, symbol=None):
        return list(self.positions)

    def open_order(self, symbol, order_type, volume, sl, tp, comment="", risk_pct=2.0, expected_login=None, magic=998899):
        ticket = 55000 + len(self.opened_orders) + 1
        rec = {
            "success": True,
            "ticket": ticket,
            "symbol": symbol,
            "action": order_type,
            "volume": volume,
            "price": self.ticks[symbol]["ask"] if order_type == "BUY" else self.ticks[symbol]["bid"],
            "sl": sl,
            "tp": tp,
            "comment": comment,
            "magic": magic,
        }
        self.opened_orders.append(rec)
        return rec

    def modify_position(self, ticket: int, sl: float, tp: float) -> bool:
        self.modified_calls.append((ticket, sl, tp))
        for p in self.positions:
            if p["ticket"] == ticket:
                p["sl"] = sl
                p["tp"] = tp
        return True

    def close_position(self, ticket: int, magic=None) -> bool:
        self.closed_tickets.append(ticket)
        self.positions = [p for p in self.positions if p["ticket"] != ticket]
        return True


class HFTBotTests(unittest.TestCase):
    def test_tick_order_flow_detects_bullish_ignition_and_spread_spike(self):
        analyzer = TickOrderFlowAnalyzer()
        now_ts = int(datetime.now(timezone.utc).timestamp())
        ticks = []
        # 30 ticks de base lenta con spread normal 0.20, luego ráfaga alcista con spread ensanchado
        for i in range(30):
            ticks.append({
                "time": now_ts - 50 + i,
                "time_msc": (now_ts - 50 + i) * 1000,
                "bid": 2650.00 + (i * 0.01),
                "ask": 2650.20 + (i * 0.01),
                "volume": 1.0,
                "flags": 0,
            })
        for j in range(25):
            ticks.append({
                "time": now_ts - 4 + (j // 7),
                "time_msc": (now_ts - 4) * 1000 + j * 120,
                "bid": 2650.40 + (j * 0.08),
                "ask": 2650.60 + (j * 0.08),
                "volume": 3.0,
                "flags": 32,
            })
        live = {
            "symbol": "XAUUSD",
            "bid": 2652.40,
            "ask": 2653.10,  # spread 7.0 pips frente a mediana 2.0 pips
            "digits": 2,
            "point": 0.01,
            "pip_size": 0.10,
            "time": datetime.fromtimestamp(now_ts, tz=timezone.utc),
        }
        res = analyzer.analyze_ticks("XAUUSD", live, recent_ticks=ticks)
        self.assertGreater(res["tick_delta_pct"], 25.0)
        self.assertGreater(res["velocity_ratio"], 1.3)
        self.assertEqual(res["absorption_state"], "BULLISH_IGNITION")
        self.assertGreater(res["spread_spike_ratio"], 2.0)

    def test_oil_sell_only_and_anti_floor_anti_ceiling_rules(self):
        conn = _DummyHFTConnector(currency="USD", balance=10000.0)
        now = datetime.now(timezone.utc)
        # USOIL subiendo (intento de BUY debe fallar; intento de SELL en suelo < 45% debe fallar)
        df_m1 = _build_ohlcv(70.0, 68.0, count=120, spread_w=0.2)
        df_m5 = _build_ohlcv(71.0, 68.0, count=80, spread_w=0.4)
        df_m15 = _build_ohlcv(72.0, 68.0, count=60, spread_w=0.6)
        df_h1 = _build_ohlcv(74.0, 68.0, count=60, spread_w=1.0)
        conn.frames = {
            ("USOIL", "M1"): df_m1,
            ("USOIL", "M5"): df_m5,
            ("USOIL", "M15"): df_m15,
            ("USOIL", "H1"): df_h1,
        }
        tick = {
            "symbol": "USOIL",
            "bid": 68.05,
            "ask": 68.08,
            "digits": 2,
            "point": 0.01,
            "pip_size": 0.01,
            "time": now,
            "time_utc": now,
            "trade_tick_size": 0.01,
            "trade_tick_value": 10.0,
            "trade_tick_value_loss": 10.0,
            "volume_min": 0.01,
            "volume_max": 50.0,
            "volume_step": 0.01,
        }
        conn.ticks["USOIL"] = tick
        mapper = MicroLiquidityMapper()
        flow = {"tick_delta_pct": -35.0, "velocity_ratio": 1.4, "absorption_state": "BEARISH_IGNITION", "current_spread_pips": 3.0}
        liq = mapper.map_microstructure(conn, "USOIL", tick, tick_flow=flow)
        arch = HFTEntryArchitect(risk_pct=2.0)

        buy_res = arch.design_entry("USOIL", tick, flow, liq, conn.get_account_summary(), action="BUY")
        self.assertFalse(buy_res["success"])
        self.assertIn("SOLO VENTA", buy_res["error"])

        # En 68.05 estamos en el piso del rango 6h (< 45%) -> Anti-Piso debe vetar SELL
        sell_floor = arch.design_entry("USOIL", tick, flow, liq, conn.get_account_summary(), action="SELL")
        self.assertFalse(sell_floor["success"])
        self.assertIn("Anti-Piso", sell_floor["error"])

        # Subir precio al techo del rango 6h (~70.20) -> SELL permitido y lotaje <= 2%
        tick_high = dict(tick, bid=70.18, ask=70.20)
        liq_high = mapper.map_microstructure(conn, "USOIL", tick_high, tick_flow=flow)
        sell_ok = arch.design_entry("USOIL", tick_high, flow, liq_high, conn.get_account_summary(), action="SELL")
        self.assertTrue(sell_ok["success"], sell_ok.get("error"))
        self.assertEqual(sell_ok["action"], "SELL")
        self.assertLessEqual(sell_ok["lot_details"]["actual_risk_pct"], 2.0)

    def test_gold_usc_cent_sizing_and_no_rigid_news_veto(self):
        conn = _DummyHFTConnector(currency="USC", balance=100000.0)  # 100,000 USC = $1,000 USD
        now = datetime.now(timezone.utc)
        df_m1 = _build_ohlcv(2642.0, 2652.0, count=120, spread_w=0.8)
        df_m5 = _build_ohlcv(2635.0, 2652.0, count=80, spread_w=1.2)
        df_m15 = _build_ohlcv(2625.0, 2652.0, count=60, spread_w=2.0)
        df_h1 = _build_ohlcv(2610.0, 2652.0, count=60, spread_w=3.0)
        # Colocar precio actual en zona ~60% del rango de 6h para pasar Anti-Techo (<=75%)
        df_m15.iloc[-10, df_m15.columns.get_loc("high")] = 2670.0
        conn.frames = {
            ("XAUUSD.sc", "M1"): df_m1,
            ("XAUUSD.sc", "M5"): df_m5,
            ("XAUUSD.sc", "M15"): df_m15,
            ("XAUUSD.sc", "H1"): df_h1,
        }
        tick = {
            "symbol": "XAUUSD.sc",
            "bid": 2651.80,
            "ask": 2652.00,
            "digits": 2,
            "point": 0.01,
            "pip_size": 0.10,
            "time": now,
            "time_utc": now,
            "trade_tick_size": 0.01,
            "trade_tick_value": 100.0,
            "trade_tick_value_loss": 100.0,
            "volume_min": 0.01,
            "volume_max": 100.0,
            "volume_step": 0.01,
        }
        conn.ticks["XAUUSD.sc"] = tick
        mapper = MicroLiquidityMapper()
        flow = {
            "tick_delta_pct": 38.0,
            "velocity_ratio": 1.65,
            "ticks_per_sec": 3.4,
            "absorption_state": "BULLISH_IGNITION",
            "current_spread_pips": 2.0,
            "spread_spike_ratio": 1.0,
            "summary_es": "Ignición alcista",
        }
        liq = mapper.map_microstructure(conn, "XAUUSD.sc", tick, tick_flow=flow)
        arch = HFTEntryArchitect(risk_pct=2.0)
        plan = arch.design_entry("XAUUSD.sc", tick, flow, liq, conn.get_account_summary(), action="BUY")
        self.assertTrue(plan["success"], plan.get("error"))
        self.assertLessEqual(plan["lot_details"]["actual_risk_pct"], 2.0)
        self.assertGreater(plan["recommended_lot"], 0.0)

        committee = HFTCommittee(risk_pct=2.0, min_approve_score=75)
        res = committee.evaluate(
            symbol="XAUUSD.sc",
            tick=tick,
            tick_flow=flow,
            liq_map=liq,
            entry_plan=plan,
            account=conn.get_account_summary(),
            open_positions=[],
        )
        self.assertEqual(len(res["debate"]), 5)
        self.assertTrue(res["risk_approved"])

    def test_committee_enforces_usd_correlation_shield(self):
        committee = HFTCommittee(risk_pct=2.0, min_approve_score=75)
        tick = {
            "symbol": "GBPUSD",
            "bid": 1.2998,
            "ask": 1.3000,
            "digits": 5,
            "point": 0.00001,
            "pip_size": 0.0001,
            "trade_tick_size": 0.00001,
            "trade_tick_value": 1.0,
            "trade_tick_value_loss": 1.0,
            "volume_min": 0.01,
            "volume_max": 100.0,
            "volume_step": 0.01,
        }
        flow = {"tick_delta_pct": -30.0, "velocity_ratio": 1.4, "ticks_per_sec": 2.0, "absorption_state": "BEARISH_IGNITION", "current_spread_pips": 1.2, "spread_spike_ratio": 1.0}
        liq = {"price_a": 1.3015, "price_b": 1.2960, "magnet_label": "PDL", "range_pos_pct": 60.0, "eff_adx": 26.0, "flow_bias": "BEARISH"}
        plan = {"success": True, "action": "SELL", "setup_name": "MOMENTUM_BREAK_RETEST", "setup_score": 85, "entry_price": 1.2998, "optimal_sl": 1.3008, "optimal_tp": 1.2977, "target_1_to_2": 1.2978, "trade_style": "DIRECT_1_TO_2", "nearest_magnet_r": 2.5, "tp_note": "1:2.08"}
        open_pos = [{"symbol": "XAUUSD", "type": "SELL"}, {"symbol": "EURUSD", "type": "SELL"}]
        res = committee.evaluate(
            symbol="GBPUSD",
            tick=tick,
            tick_flow=flow,
            liq_map=liq,
            entry_plan=plan,
            account={"balance": 5000.0, "equity": 5000.0, "currency": "USD"},
            open_positions=open_pos,
        )
        self.assertFalse(res["approved"])
        self.assertEqual(res["verdict"], "HOLD")
        self.assertTrue(any("Correlación USD" in v for v in res["veto_reasons"]))

    def test_fast_trade_manager_stages_and_direct_1_to_2_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            mgr_file = Path(tmp) / "hft_managed.json"
            mgr = HFTTradeManager(managed_file=mgr_file)
            conn = _DummyHFTConnector(currency="USD", balance=10000.0)
            df_m5 = _build_ohlcv(3700.0, 3710.0, count=35, spread_w=0.8)
            conn.frames[("XAUUSD", "M5")] = df_m5

            # Posición DIRECT_1_TO_2 en Oro: Entry 3700.0, SL 3696.0 (1R = 4.0), TP 3708.4
            conn.positions = [{
                "ticket": 101,
                "symbol": "XAUUSD",
                "type": "BUY",
                "volume": 0.25,
                "price_open": 3700.0,
                "sl": 3696.0,
                "tp": 3708.4,
                "magic": 998899,
                "comment": "HFT-D-85",
            }]
            mgr.register_position(
                ticket=101,
                account_login=83132842,
                symbol="XAUUSD",
                pos_type="BUY",
                price_open=3700.0,
                sl=3696.0,
                tp=3708.4,
                trade_style="DIRECT_1_TO_2",
                runner_potential=False,
            )

            base_tick = {
                "symbol": "XAUUSD",
                "digits": 2,
                "point": 0.01,
                "trade_tick_size": 0.01,
                "trade_stops_level": 0,
                "trade_freeze_level": 0,
                "bid": 3703.2,
                "ask": 3703.4,
            }

            with patch("src.hft.fast_trade_manager.mt5.account_info", return_value=SimpleNamespace(login=83132842)):
                # Fase 0 (+0.80R): SL quieto
                conn.ticks["XAUUSD"] = dict(base_tick, bid=3703.2, ask=3703.4)
                acts_0 = mgr.monitor_and_manage(conn)
                self.assertEqual(acts_0, [])
                self.assertEqual(conn.positions[0]["sl"], 3696.0)

                # Fase 1 (+1.40R >= 1.35R): Break-Even limpio (+0.12R -> ~3700.48)
                conn.ticks["XAUUSD"] = dict(base_tick, bid=3705.6, ask=3705.8)
                acts_1 = mgr.monitor_and_manage(conn)
                self.assertTrue(any("BREAK-EVEN" in a for a in acts_1))
                self.assertGreater(conn.positions[0]["sl"], 3700.0)

                # Fase 2 (+2.06R >= 2.05R) en DIRECT_1_TO_2: cobro completo 100% a mercado
                conn.ticks["XAUUSD"] = dict(base_tick, bid=3708.24, ask=3708.44)
                acts_2 = mgr.monitor_and_manage(conn)
                self.assertTrue(any("COBRO HFT 1:2" in a for a in acts_2))
                self.assertIn(101, conn.closed_tickets)

                # Posición TREND_RUNNER en Oro: Candado +1.65R en 2.0R y +2.00R clavado en 2.40R
                conn.positions = [{
                    "ticket": 202,
                    "symbol": "XAUUSD",
                    "type": "BUY",
                    "volume": 0.25,
                    "price_open": 3700.0,
                    "sl": 3696.0,
                    "tp": 3712.0,
                    "magic": 998899,
                    "comment": "HFT-R-88",
                }]
                mgr.register_position(
                    ticket=202,
                    account_login=83132842,
                    symbol="XAUUSD",
                    pos_type="BUY",
                    price_open=3700.0,
                    sl=3696.0,
                    tp=3712.0,
                    trade_style="TREND_RUNNER",
                    runner_potential=True,
                )
                conn.ticks["XAUUSD"] = dict(base_tick, bid=3709.6, ask=3709.8)
                acts_r = mgr.monitor_and_manage(conn)
                self.assertTrue(any("CANDADO 1:2" in a for a in acts_r))
                self.assertGreaterEqual(conn.positions[0]["sl"], 3708.0)

    def test_hft_web_server_and_mcp_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = _DummyHFTConnector(currency="USD", balance=10000.0)
            now = datetime.now(timezone.utc)
            conn.frames[("XAUUSD", "M1")] = _build_ohlcv(2645.0, 2650.0, count=120)
            conn.frames[("XAUUSD", "M5")] = _build_ohlcv(2640.0, 2650.0, count=80)
            conn.frames[("XAUUSD", "M15")] = _build_ohlcv(2630.0, 2650.0, count=60)
            conn.frames[("XAUUSD", "H1")] = _build_ohlcv(2620.0, 2650.0, count=60)
            conn.ticks["XAUUSD"] = {
                "symbol": "XAUUSD",
                "bid": 2650.0,
                "ask": 2650.2,
                "spread_pips": 2.0,
                "digits": 2,
                "point": 0.01,
                "pip_size": 0.10,
                "time": now,
                "time_utc": now,
                "trade_tick_size": 0.01,
                "trade_tick_value": 100.0,
                "trade_tick_value_loss": 100.0,
                "volume_min": 0.01,
                "volume_max": 100.0,
                "volume_step": 0.01,
            }
            engine = NexusHFTEngine(
                connector=conn,
                symbols=["XAUUSD"],
                state_file=Path(tmp) / "hft_live_state.json",
                journal_db_path=Path(tmp) / "hft_gold_test.duckdb",
            )
            snap = engine.scan_all_microstructure(auto_execute=False)
            self.assertTrue(snap["connected"])

            def _invoke_handler(method: str, path: str, body: dict | None = None):
                raw_body = json.dumps(body).encode("utf-8") if body is not None else b""
                headers = {"Host": "127.0.0.1:8020"}
                if method == "POST":
                    headers["Origin"] = "http://127.0.0.1:8020"
                    headers["Content-Type"] = "application/json"
                    headers["Content-Length"] = str(len(raw_body))

                out_buf = io.BytesIO()
                status_box = {"code": 200}
                handler = HFTPanelHandler.__new__(HFTPanelHandler)
                handler.server = SimpleNamespace(server_port=8020, engine=engine)
                handler.path = path
                handler.headers = headers
                handler.rfile = io.BytesIO(raw_body)
                handler.wfile = out_buf
                handler.send_response = lambda code, msg=None: status_box.__setitem__("code", int(code))
                handler.send_header = lambda k, v: None
                handler.end_headers = lambda: None

                if method == "GET":
                    handler.do_GET()
                else:
                    handler.do_POST()
                return status_box["code"], out_buf.getvalue()

            code_root, html_bytes = _invoke_handler("GET", "/")
            self.assertEqual(code_root, 200)
            self.assertIn(b"Nexus HFT Gold Turbo", html_bytes)

            code_state, state_bytes = _invoke_handler("GET", "/api/hft/state?symbol=XAUUSD&period=M1")
            self.assertEqual(code_state, 200)
            state_json = json.loads(state_bytes.decode("utf-8"))
            self.assertTrue(state_json["connected"])
            self.assertTrue(state_json["gold_only"])
            self.assertEqual(state_json["mode"], "DEMO")

            code_auto, auto_bytes = _invoke_handler("POST", "/api/hft/auto_trade", {"enabled": True, "risk_pct": 1.5})
            self.assertEqual(code_auto, 200)
            auto_json = json.loads(auto_bytes.decode("utf-8"))
            self.assertTrue(auto_json["auto_trade"])
            self.assertEqual(auto_json["risk_pct"], 1.5)

            code_non_gold, non_gold_bytes = _invoke_handler("POST", "/api/hft/execute", {"symbol": "USOIL", "action": "BUY", "risk_pct": 2.0})
            self.assertEqual(code_non_gold, 400)
            self.assertIn("Exclusivo ORO", json.loads(non_gold_bytes.decode("utf-8"))["error"])

            for route, (asset_path, _, _) in ASSETS.items():
                self.assertTrue(asset_path.exists(), f"Falta asset estático para {route}: {asset_path}")

            # Verificar que las 4 herramientas MCP nuevas están registradas e importables
            import src.mcp.mt5_server as mcp_srv
            self.assertTrue(hasattr(mcp_srv, "mt5_hft_microstructure_radar"))
            self.assertTrue(hasattr(mcp_srv, "mt5_hft_execute_scalp"))
            self.assertTrue(hasattr(mcp_srv, "mt5_hft_manage_positions"))
            self.assertTrue(hasattr(mcp_srv, "mt5_hft_status"))

    def test_engine_enforces_gold_only_exclusivity(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = _DummyHFTConnector(currency="USD", balance=5000.0)
            now = datetime.now(timezone.utc)
            for gsym in ("XAUUSD", "XAUUSD.sc"):
                conn.frames[(gsym, "M1")] = _build_ohlcv(3700.0, 3706.0, count=120)
                conn.frames[(gsym, "M5")] = _build_ohlcv(3695.0, 3706.0, count=80)
                conn.frames[(gsym, "M15")] = _build_ohlcv(3690.0, 3720.0, count=60)
                conn.frames[(gsym, "H1")] = _build_ohlcv(3680.0, 3710.0, count=60)
                conn.ticks[gsym] = {
                    "symbol": gsym,
                    "bid": 3705.50,
                    "ask": 3705.70,
                    "spread_pips": 2.0,
                    "digits": 2,
                    "point": 0.01,
                    "pip_size": 0.10,
                    "time": now,
                    "time_utc": now,
                    "trade_tick_size": 0.01,
                    "trade_tick_value": 100.0,
                    "trade_tick_value_loss": 100.0,
                    "volume_min": 0.01,
                    "volume_max": 100.0,
                    "volume_step": 0.01,
                }

            engine = NexusHFTEngine(
                connector=conn,
                symbols=["XAUUSD", "EURUSD", "USOIL", "NAS100"],
                state_file=Path(tmp) / "hft_gold_only.json",
                gold_only=True,
                journal_db_path=Path(tmp) / "hft_gold_only.duckdb",
            )
            self.assertEqual(engine.symbols, ["XAUUSD"])

            for blocked in ("EURUSD", "USOIL", "NAS100"):
                s_res = engine.scan_symbol(blocked)
                self.assertFalse(s_res["success"])
                self.assertIn("Exclusivo ORO", s_res["error"])

                e_res = engine.execute_manual_or_auto_scalp(blocked, action="SELL", risk_pct=2.0)
                self.assertFalse(e_res["success"])
                self.assertIn("Exclusivo ORO", e_res["error"])

            gold_scan = engine.scan_symbol("XAUUSD")
            self.assertTrue(gold_scan["success"])
            sc_scan = engine.scan_symbol("XAUUSD.sc")
            self.assertTrue(sc_scan["success"])
            if gold_scan["entry_plan"].get("success"):
                self.assertLessEqual(gold_scan["entry_plan"]["lot_details"]["actual_risk_pct"], 2.0)

    def test_complete_gold_isolation_journal_chat_and_positions(self):
        from src.hft import gold_isolation

        with tempfile.TemporaryDirectory() as tmp:
            conn = _DummyHFTConnector(currency="USD", balance=5000.0)
            now = datetime.now(timezone.utc)
            conn.frames[("XAUUSD", "M1")] = _build_ohlcv(3700.0, 3705.0, count=120)
            conn.frames[("XAUUSD", "M5")] = _build_ohlcv(3695.0, 3705.0, count=80)
            conn.frames[("XAUUSD", "M15")] = _build_ohlcv(3690.0, 3720.0, count=60)
            conn.frames[("XAUUSD", "H1")] = _build_ohlcv(3680.0, 3710.0, count=60)
            conn.ticks["XAUUSD"] = {
                "symbol": "XAUUSD",
                "bid": 3705.0,
                "ask": 3705.2,
                "spread_pips": 2.0,
                "digits": 2,
                "point": 0.01,
                "pip_size": 0.10,
                "time": now,
                "time_utc": now,
                "trade_tick_size": 0.01,
                "trade_tick_value": 100.0,
                "trade_tick_value_loss": 100.0,
                "volume_min": 0.01,
                "volume_max": 100.0,
                "volume_step": 0.01,
            }
            # Hay una posición de BTCUSD abierta en MT5 (de Nexus 8000) y una de XAUUSD
            conn.positions = [
                {
                    "ticket": 9001,
                    "symbol": "BTCUSD",
                    "type": "SELL",
                    "volume": 0.01,
                    "price_open": 53000.0,
                    "sl": 53718.0,
                    "tp": 50209.0,
                    "magic": 998877,
                    "comment": "Director-85",
                    "profit": -50.0,
                },
                {
                    "ticket": 9002,
                    "symbol": "XAUUSD",
                    "type": "BUY",
                    "volume": 0.05,
                    "price_open": 3700.0,
                    "sl": 3695.0,
                    "tp": 3710.4,
                    "magic": 998899,
                    "comment": "HFT-D-85",
                    "profit": 25.0,
                },
            ]
            engine = NexusHFTEngine(
                connector=conn,
                symbols=["XAUUSD"],
                state_file=Path(tmp) / "hft_iso_state.json",
                gold_only=True,
                journal_db_path=Path(tmp) / "hft_iso_journal.duckdb",
            )
            engine.trade_manager = HFTTradeManager(managed_file=Path(tmp) / "hft_iso_managed.json")

            # El diario HFT propio arranca limpio (0.0 PnL realizado, sin heredar pérdidas de Nexus 8000)
            snap = engine.scan_all_microstructure(auto_execute=False)
            self.assertEqual(engine._cached_realized_pnl_today, 0.0)
            self.assertEqual([p["symbol"] for p in snap["open_positions"]], ["XAUUSD"])

            # El gestor 200ms solo registra e inspecciona XAUUSD, jamás BTCUSD
            with patch("src.hft.fast_trade_manager.mt5.account_info", return_value=SimpleNamespace(login=83132842)):
                engine.pulse_fast_loop()
            managed = engine.trade_manager.load_managed_positions()
            self.assertTrue(any(m.get("symbol") == "XAUUSD" for m in managed.values()))
            self.assertFalse(any(m.get("symbol") == "BTCUSD" for m in managed.values()))

            # close_gold_positions rechaza cerrar el ticket de BTCUSD y solo cierra XAUUSD en emergencia
            btc_close = engine.close_gold_positions(ticket=9001)
            self.assertFalse(btc_close["success"])
            self.assertIn("Exclusivo ORO", btc_close["message"])

            all_gold_close = engine.close_gold_positions(ticket=None)
            self.assertTrue(all_gold_close["success"])
            self.assertEqual(all_gold_close["closed"], 1)
            self.assertEqual(conn.closed_tickets, [9002])
            self.assertEqual([p["symbol"] for p in conn.positions], ["BTCUSD"])

            # Chat exclusivo de Oro rechaza menciones a BTCUSD y usa su propio archivo
            chat_path = Path(tmp) / "hft_gold_chat.json"
            with patch.object(gold_isolation, "HFT_CHAT_FILE", chat_path):
                reply = gold_isolation.handle_hft_gold_chat(engine, "vende BTCUSD ahora", chat_file=chat_path)
                self.assertIn("Exclusiva ORO", reply)
                hist = gold_isolation.load_hft_chat_history(chat_file=chat_path)
                self.assertTrue(any("Exclusiva ORO" in m["text"] for m in hist))

    def test_four_precision_upgrades_m5_knife_wall_commission_and_asia_gate(self):
        arch = HFTEntryArchitect(risk_pct=2.0)
        now = datetime.now(timezone.utc)
        tick = {
            "symbol": "XAUUSD",
            "bid": 3690.00,
            "ask": 3690.06,
            "spread_pips": 0.6,
            "digits": 3,
            "point": 0.001,
            "pip_size": 0.10,
            "time": now,
            "time_utc": now,
            "trade_tick_size": 0.001,
            "trade_tick_value": 0.1,
            "trade_tick_value_loss": 0.1,
            "volume_min": 0.01,
            "volume_max": 200.0,
            "volume_step": 0.01,
        }
        acct_raw = {
            "mode": "DEMO",
            "login": 83132842,
            "server": "Exness-MT5Trial12",
            "name": "RawSpread",
            "currency": "USD",
            "leverage": 2000,
            "balance": 5681.03,
            "equity": 5681.03,
            "free_margin": 5681.03,
        }
        base_liq = {
            "success": True,
            "symbol": "XAUUSD",
            "digits": 3,
            "point": 0.001,
            "pip_size": 0.10,
            "macro_bias": "BULLISH",
            "m5_trend": "BEARISH",
            "adx_m5": 38.0,
            "eff_adx": 38.0,
            "atr_m1": 2.5,
            "atr_m5": 5.0,
            "swing_low_m1": 3687.5,
            "swing_low_m5": 3687.0,
            "swing_high_m1": 3695.0,
            "swing_high_m5": 3705.0,
            "ema9_m1": 3689.5,
            "ema21_m1": 3691.0,
            "m1_last_close": 3690.0,
            "range_pos_pct": 15.0,
            "micro_sweep": "BULLISH_SWEEP",
            "micro_fvgs": [{"type": "FVG_BAJISTA", "tf": "M5", "bottom": 3693.5, "top": 3695.0, "mid": 3694.2}],
            "upper_magnets": [(3693.5, "FVG_BAJISTA M5"), (3702.0, "VWAP M1")],
            "lower_magnets": [(3687.0, "Swing Low M5")],
            "price_a": 3687.5,
            "price_b": 3693.5,
            "magnet_label": "FVG_BAJISTA M5",
        }
        flow_weak_m1 = {
            "tick_delta_pct": 14.0,
            "velocity_ratio": 1.3,
            "ticks_per_sec": 6.0,
            "absorption_state": "BULLISH_ABSORPTION",
            "current_spread_pips": 0.6,
            "spread_spike_ratio": 1.0,
            "sustained_bull_pulses": 2,
            "sustained_bear_pulses": 0,
            "sustained_delta_pct": 12.0,
        }

        # 1. Anti-Cuchillo M5: con M5 ADX=38 bajista y vela M1 cerrada aún bajista -> bloquea
        liq_knife = dict(base_liq, m1_closed_bull=False, m1_reclaimed_prev_high=False)
        res_knife = arch.design_entry("XAUUSD", tick, flow_weak_m1, liq_knife, acct_raw)
        self.assertFalse(res_knife["success"])
        self.assertIn("Anti-Cuchillo M5", res_knife["error"])

        # Confirmando con vela M1 cerrada alcista + delta >= 16% -> aprueba con BE rápido 1.15R y comisión RawSpread dentro del 2%
        liq_ok = dict(base_liq, m1_closed_bull=True, m1_reclaimed_prev_high=True)
        flow_strong = dict(flow_weak_m1, tick_delta_pct=20.0, sustained_delta_pct=18.0)
        plan_ok = arch.design_entry("XAUUSD", tick, flow_strong, liq_ok, acct_raw)
        self.assertTrue(plan_ok["success"], plan_ok.get("error"))
        self.assertEqual(plan_ok["breakeven_trigger_r"], 1.15)
        self.assertTrue(plan_ok["is_counter_m5"])
        self.assertLessEqual(plan_ok["lot_details"]["net_risk_with_commission"], plan_ok["lot_details"]["target_risk_amount"])

        # 2. TrapDetectorNode veta muro contrario FVG_BAJISTA M5 antes de 1.75R cuando M5 no está alineado (pese a ADX=38)
        committee = HFTCommittee(risk_pct=2.0, min_approve_score=80)
        comm_wall = committee.evaluate("XAUUSD", tick, flow_strong, liq_ok, plan_ok, acct_raw, [])
        self.assertFalse(comm_wall["approved"])
        self.assertTrue(any("Muro contrario cercano" in v for v in comm_wall["veto_reasons"]))

        # 3. Anti-Chispazo veta si flujo sostenido contradice el chispazo
        plan_clear = dict(plan_ok, opposing_wall_r=2.5, m5_aligned=True)
        flow_spike = dict(flow_strong, sustained_bull_pulses=0, sustained_delta_pct=-12.0)
        comm_spike = committee.evaluate("XAUUSD", tick, flow_spike, liq_ok, plan_clear, acct_raw, [])
        self.assertFalse(comm_spike["approved"])
        self.assertTrue(any("Chispazo efímero" in v for v in comm_spike["veto_reasons"]))

        # 4. Puerta de sesión ASIA (>= 85) vs LONDRES (>= 80)
        plan_mid = dict(plan_clear, setup_score=81)
        flow_mid = dict(flow_strong, tick_delta_pct=14.0, velocity_ratio=1.05, sustained_bull_pulses=1, sustained_delta_pct=10.0)
        # Score resultante ~ 0.45*81 + 24 + 34*0.5 + 20 = 36.45 + 24 + 17 + 20 = 97? Bajemos nearest_magnet_r=1.5 para score ~82
        plan_mid["nearest_magnet_r"] = 1.5
        flow_mid["tick_delta_pct"] = 8.0
        # 0.45*81 + 10 + 9 + 8 = 63; mejor usar setup_score=82, nearest_magnet_r=2.5 (17), tape=24 (delta=13, vel=1.05), align=8? no, tape_aligned=True -> align=20 -> 36.9+24+17+20 = 98!
        # Con setup_score=55 -> 24.75 + 24 + 17 + 20 = 86; con setup_score=48 -> 21.6 + 24 + 17 + 20 = 83
        plan_mid["setup_score"] = 48
        plan_mid["nearest_magnet_r"] = 2.5
        flow_mid["tick_delta_pct"] = 13.0
        comm_asia = committee.evaluate("XAUUSD", tick, flow_mid, liq_ok, plan_mid, acct_raw, [], session_info={"session": "ASIA"})
        comm_lon = committee.evaluate("XAUUSD", tick, flow_mid, liq_ok, plan_mid, acct_raw, [], session_info={"session": "LONDRES"})
        self.assertEqual(comm_asia["hft_score"], 83)
        self.assertFalse(comm_asia["approved"])
        self.assertTrue(comm_lon["approved"])

    def test_v1_vs_v2_selector_space_to_mean_and_post_exit_reload(self):
        arch = HFTEntryArchitect(risk_pct=2.0, strategy_version="v1")
        now = datetime.now(timezone.utc)
        tick = {
            "symbol": "XAUUSD",
            "bid": 3785.40,
            "ask": 3785.60,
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
        acct = {"mode": "DEMO", "login": 83132842, "currency": "USD", "balance": 5800.0, "equity": 5800.0, "free_margin": 5800.0, "leverage": 2000}
        flow = {"tick_delta_pct": -22.0, "velocity_ratio": 1.35, "ticks_per_sec": 4.0, "absorption_state": "BEARISH_ABSORPTION", "current_spread_pips": 2.0, "sustained_bear_pulses": 2, "sustained_delta_pct": -20.0}
        # Caso 1: SELL contra tendencia M5 alcista donde EMA21 M5 está pegada justo debajo (3781.0 = ~0.9R < 1.85R)
        liq_tight_mean = {
            "success": True, "symbol": "XAUUSD", "digits": 2, "point": 0.01, "pip_size": 0.10,
            "macro_bias": "BULLISH", "h4_bias": "BEARISH", "m5_trend": "BULLISH",
            "adx_m5": 24.0, "eff_adx": 24.0, "atr_m1": 2.2, "atr_m5": 5.5,
            "swing_low_m1": 3781.0, "swing_low_m5": 3776.0, "swing_high_m1": 3789.8, "swing_high_m5": 3790.0,
            "ema9_m1": 3786.0, "ema21_m1": 3785.0, "ema21_m5": 3781.2, "vwap_m1": 3781.5,
            "m1_last_close": 3785.4, "m1_closed_bear": True, "range_pos_pct": 74.0,
            "micro_sweep": "BEARISH_SWEEP", "micro_fvgs": [],
            "upper_magnets": [], "lower_magnets": [(3770.0, "PDL")],
            "price_a": 3790.0, "price_b": 3770.0, "magnet_label": "PDL",
        }
        # v1 (Base intacta) lo deja pasar; v2 lo frena por Space-to-Mean < 1.85R
        res_v1 = arch.design_entry("XAUUSD", tick, flow, liq_tight_mean, acct, strategy_version="v1")
        res_v2_blocked = arch.design_entry("XAUUSD", tick, flow, liq_tight_mean, acct, strategy_version="v2")
        self.assertTrue(res_v1["success"])
        self.assertFalse(res_v2_blocked["success"])
        self.assertIn("Space-to-Mean", res_v2_blocked["error"])

        # Si el precio sí está sobre-estirado con espacio >= 1.85R hasta EMA21 M5 (ej. 3772.0), v2 APRUEBA el SELL
        liq_stretched = dict(liq_tight_mean, ema21_m5=3772.0, vwap_m1=3771.5)
        res_v2_ok = arch.design_entry("XAUUSD", tick, flow, liq_stretched, acct, strategy_version="v2")
        self.assertTrue(res_v2_ok["success"], res_v2_ok.get("error"))

        # Caso 2: Recarga Post-Cierre — tras cobrar un SELL en 3752.30, intentar otro SELL en 3751.60 debajo de EMA9 M1 (3755.0)
        tick_floor = dict(tick, bid=3751.60, ask=3751.80)
        liq_floor = dict(
            liq_stretched,
            m5_trend="BEARISH", ema9_m1=3755.0, ema21_m1=3756.5, ema21_m5=3759.0, vwap_m1=3758.5,
            m1_last_close=3751.60, swing_high_m1=3756.5, swing_high_m5=3758.0, range_pos_pct=42.0,
        )
        last_exit = {"action": "SELL", "exit_price": 3752.30, "age_sec": 15.0, "outcome": "WIN"}
        res_v2_reload_blk = arch.design_entry("XAUUSD", tick_floor, flow, liq_floor, acct, strategy_version="v2", last_exit_context=last_exit)
        self.assertFalse(res_v2_reload_blk["success"])
        self.assertIn("Recarga Post-Cierre", res_v2_reload_blk["error"])

    def test_v3_apex_quantum_sensors_chop_shield_cent_sl_and_20hz(self):
        arch = HFTEntryArchitect(risk_pct=2.0, strategy_version="v3")
        now = datetime.now(timezone.utc)
        tick_cent = {
            "symbol": "XAUUSD.sc",
            "bid": 3750.00,
            "ask": 3750.35,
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
        acct_cent = {
            "mode": "REAL",
            "login": 36465514,
            "currency": "USC",
            "balance": 12000.0,
            "equity": 12000.0,
            "free_margin": 12000.0,
            "leverage": 1000,
        }
        flow_buy = {
            "tick_delta_pct": 18.0,
            "velocity_ratio": 1.40,
            "ticks_per_sec": 8.0,
            "absorption_state": "BULLISH_IGNITION",
            "current_spread_pips": 3.5,
            "sustained_bull_pulses": 2,
            "sustained_delta_pct": 16.0,
        }
        base_liq = {
            "success": True,
            "symbol": "XAUUSD.sc",
            "digits": 2,
            "point": 0.01,
            "pip_size": 0.10,
            "macro_bias": "BULLISH",
            "h4_bias": "BULLISH",
            "m5_trend": "BULLISH",
            "adx_m5": 27.0,
            "eff_adx": 27.0,
            "atr_m1": 2.4,
            "atr_m5": 6.0,
            "swing_low_m1": 3746.5,
            "micro_swing_low_5m1": 3748.2,
            "swing_low_m5": 3744.0,
            "swing_high_m1": 3754.0,
            "micro_swing_high_5m1": 3752.0,
            "swing_high_m5": 3758.0,
            "ema9_m1": 3749.6,
            "ema21_m1": 3748.5,
            "ema21_m5": 3747.0,
            "vwap_m1": 3748.0,
            "micro_vwap_30": 3748.4,
            "vwap_zscore": 0.55,
            "kaufman_er_m1": 0.44,
            "m1_squeeze_bull": True,
            "m1_squeeze_bear": False,
            "m1_ema9_kiss_bull": True,
            "m1_ema9_kiss_bear": False,
            "m1_last_close": 3750.0,
            "m1_closed_bull": True,
            "range_pos_pct": 62.0,
            "micro_sweep": "NONE",
            "micro_fvgs": [],
            "upper_magnets": [(3764.0, "PDH")],
            "lower_magnets": [(3744.0, "PDL")],
            "price_a": 3748.2,
            "price_b": 3764.0,
            "magnet_label": "PDH",
        }

        # 1. Ignición Micro-Squeeze en Cent ($0.35 spread) exige piso SL >= 12x spread ($4.20) + Runner Cuántico 2.95R
        res_sq = arch.design_entry("XAUUSD.sc", tick_cent, flow_buy, base_liq, acct_cent, strategy_version="v3")
        self.assertTrue(res_sq["success"], res_sq.get("error"))
        self.assertEqual(res_sq["setup_name"], "V3_MICRO_SQUEEZE_IGNITION")
        self.assertEqual(res_sq["strategy_version"], "v3")
        self.assertGreaterEqual(round(res_sq["entry_price"] - res_sq["optimal_sl"], 2), 4.20)
        self.assertEqual(res_sq["trade_style"], "TREND_RUNNER")
        self.assertEqual(res_sq["effective_tp_ratio"], 2.95)
        self.assertLessEqual(res_sq["lot_details"]["actual_risk_pct"], 2.0)

        # 2. Filtro Anti-Serrucho en centro de VWAP (ER < 0.16 y |Z| < 0.85 sin squeeze ni barrido -> WAIT_V3_CHOP_FILTER)
        liq_chop = dict(base_liq, kaufman_er_m1=0.11, vwap_zscore=0.20, m1_squeeze_bull=False, m1_ema9_kiss_bull=False, micro_sweep="NONE")
        res_chop = arch.design_entry("XAUUSD.sc", tick_cent, flow_buy, liq_chop, acct_cent, strategy_version="v3")
        self.assertFalse(res_chop["success"])
        self.assertEqual(res_chop["setup_name"], "WAIT_V3_CHOP_FILTER")

        # 3. Escudo Pro-Flujo v3: bloquea FVG Pullback contra tendencia M5 activa (ADX >= 22)
        liq_ct = dict(
            base_liq,
            m5_trend="BEARISH",
            m1_fan_bull=True,
            m1_squeeze_bull=False,
            m1_ema9_kiss_bull=False,
            vwap_zscore=-0.5,
            kaufman_er_m1=0.30,
        )
        res_ct_blk = arch.design_entry("XAUUSD.sc", tick_cent, flow_buy, liq_ct, acct_cent, strategy_version="v3")
        self.assertFalse(res_ct_blk["success"])
        self.assertIn("Escudo Pro-Flujo", res_ct_blk["error"])

        # 4. Selector de motor v1 / v2 / v3 y pulso 20 Hz en NexusHFTEngine
        with tempfile.TemporaryDirectory() as tmp:
            conn = _DummyHFTConnector(currency="USD", balance=5800.0)
            eng = NexusHFTEngine(
                connector=conn,
                symbols=["XAUUSD"],
                state_file=Path(tmp) / "hft_v3_state.json",
                gold_only=True,
                journal_db_path=Path(tmp) / "hft_v3.duckdb",
                strategy_version="v1",
            )
            self.assertEqual(eng.get_snapshot()["telemetry"]["pulse_hz"], 5.0)
            eng.set_strategy_version("v3")
            snap_v3 = eng.get_snapshot()
            self.assertEqual(snap_v3["strategy_version"], "v3")
            self.assertEqual(snap_v3["telemetry"]["pulse_hz"], 20.0)
            eng.set_strategy_version("v2")
            self.assertEqual(eng.get_snapshot()["strategy_version"], "v2")
            eng.set_strategy_version("v1")
            self.assertEqual(eng.get_snapshot()["strategy_version"], "v1")


if __name__ == "__main__":
    unittest.main()

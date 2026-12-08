"""
Conector Institucional Nativo Bybit API V5 (`DEMO` api-demo.bybit.com <-> `REAL` api.bybit.com).
- Lectura en tiempo real del Libro de Órdenes Real Nivel 2 (50 niveles), Cinta de Aggressor Trades,
  Funding Rate, Open Interest y Velas Multitemporales directamente del mercado vivo.
- Firma criptográfica HMAC-SHA256 con sincronización automática de reloj del servidor Bybit.
- Ejecución protegida con SL/TP nativo en servidor, apalancamiento seguro <= 4x y soporte One-Way / Hedge.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = ROOT / ".env"

BYBIT_PUBLIC_MAINNET = "https://api.bybit.com"
BYBIT_PRIVATE_URLS = {
    "DEMO": "https://api-demo.bybit.com",
    "REAL": "https://api.bybit.com",
}

DEFAULT_BYBIT_UNIVERSE: List[str] = [
    "SOLUSDT",
    "ETHUSDT",
    "XRPUSDT",
    "DOGEUSDT",
    "SUIUSDT",
    "AVAXUSDT",
    "LINKUSDT",
    "ADAUSDT",
    "XAUTUSDT",
    "BTCUSDT",
]

INTERVAL_MAP = {
    "M1": "1",
    "M3": "3",
    "M5": "5",
    "M15": "15",
    "M30": "30",
    "H1": "60",
    "H4": "240",
    "D1": "D",
}


def load_local_env(env_path: Path = ENV_FILE) -> Dict[str, str]:
    """Carga pares CLAVE=VALOR desde `.env` sin exponerlos en logs."""
    values: Dict[str, str] = {}
    if env_path.exists():
        for raw_line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            values[k.strip()] = v.strip().strip('"').strip("'")
    for k in (
        "BYBIT_ACTIVE_MODE",
        "BYBIT_DEMO_API_KEY",
        "BYBIT_DEMO_API_SECRET",
        "BYBIT_REAL_API_KEY",
        "BYBIT_REAL_API_SECRET",
    ):
        if os.environ.get(k):
            values[k] = os.environ[k].strip()
    return values


def quantize_step(value: float, step_str: str, rounding=ROUND_DOWN) -> Tuple[float, str]:
    """Redondea exactamente al múltiplo `qtyStep` o `tickSize` exigido por Bybit."""
    if not math.isfinite(value) or value <= 0:
        return 0.0, "0"
    step = Decimal(str(step_str or "0.01"))
    if step <= 0:
        return float(value), f"{value:.6f}".rstrip("0").rstrip(".")
    d_val = Decimal(str(value))
    units = (d_val / step).to_integral_value(rounding=rounding)
    quant = (units * step).quantize(step, rounding=rounding)
    text = format(quant, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".") or "0"
    return float(quant), text


class BybitV5Connector:
    """Cliente nativo seguro y sin dependencias pesadas para Bybit API V5."""

    def __init__(self, active_mode: Optional[str] = None, env_path: Path = ENV_FILE):
        self._lock = threading.RLock()
        self.env_path = Path(env_path)
        env = load_local_env(self.env_path)
        mode_raw = (active_mode or env.get("BYBIT_ACTIVE_MODE") or "DEMO").upper()
        self.active_mode: str = "REAL" if mode_raw == "REAL" else "DEMO"
        self.is_connected: bool = False
        self.last_error_message: str = ""
        self._clock_offset_ms: int = 0
        self._last_clock_sync_mono: float = 0.0
        self._specs_cache: Dict[str, Dict[str, Any]] = {}
        self._specs_loaded_mono: float = 0.0
        self._leverage_set_symbols: set[Tuple[str, str, int]] = set()

    def _credentials(self, mode: Optional[str] = None) -> Tuple[str, str]:
        env = load_local_env(self.env_path)
        m = (mode or self.active_mode).upper()
        if m == "REAL":
            return env.get("BYBIT_REAL_API_KEY", ""), env.get("BYBIT_REAL_API_SECRET", "")
        return env.get("BYBIT_DEMO_API_KEY", ""), env.get("BYBIT_DEMO_API_SECRET", "")

    def has_credentials(self, mode: Optional[str] = None) -> bool:
        key, sec = self._credentials(mode)
        return bool(key and sec)

    @property
    def private_base_url(self) -> str:
        return BYBIT_PRIVATE_URLS.get(self.active_mode, BYBIT_PRIVATE_URLS["DEMO"])

    def _http_json(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: Optional[Dict[str, str]] = None,
        body_bytes: Optional[bytes] = None,
        timeout: float = 10.0,
    ) -> Dict[str, Any]:
        hdrs = {"User-Agent": "NexusBybitQuantum/5.0", "Accept": "application/json"}
        if headers:
            hdrs.update(headers)
        req = urllib.request.Request(url, data=body_bytes, headers=hdrs, method=method)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw)

    def sync_server_clock(self, force: bool = False) -> int:
        now_mono = time.monotonic()
        if not force and (now_mono - self._last_clock_sync_mono) < 120.0:
            return self._clock_offset_ms
        try:
            local_before = int(time.time() * 1000)
            res = self._http_json(f"{self.private_base_url}/v5/market/time", timeout=6.0)
            local_after = int(time.time() * 1000)
            nano = int((res.get("result") or {}).get("timeNano") or 0)
            if nano > 0:
                srv_ms = nano // 1_000_000
                mid_local = (local_before + local_after) // 2
                self._clock_offset_ms = int(srv_ms - mid_local)
                self._last_clock_sync_mono = now_mono
        except Exception:
            pass
        return self._clock_offset_ms

    def _timestamp_ms(self) -> str:
        self.sync_server_clock(force=False)
        return str(int(time.time() * 1000) + self._clock_offset_ms)

    def _signed_request(
        self,
        method: str,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        *,
        timeout: float = 10.0,
        retry_on_clock: bool = True,
    ) -> Dict[str, Any]:
        key, sec = self._credentials()
        if not key or not sec:
            return {
                "retCode": -1,
                "retMsg": f"Faltan llaves API en .env para modo {self.active_mode}.",
            }

        method_u = method.upper()
        recv_window = "10000"
        ts = self._timestamp_ms()
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}

        if method_u == "GET":
            payload_str = urllib.parse.urlencode(clean_params)
            url = f"{self.private_base_url}{path}" + (f"?{payload_str}" if payload_str else "")
            body_bytes = None
        else:
            payload_str = json.dumps(clean_params, separators=(",", ":"))
            url = f"{self.private_base_url}{path}"
            body_bytes = payload_str.encode("utf-8")

        prehash = f"{ts}{key}{recv_window}{payload_str}"
        sign = hmac.new(sec.encode("utf-8"), prehash.encode("utf-8"), hashlib.sha256).hexdigest()
        headers = {
            "X-BAPI-API-KEY": key,
            "X-BAPI-TIMESTAMP": ts,
            "X-BAPI-RECV-WINDOW": recv_window,
            "X-BAPI-SIGN": sign,
        }
        if method_u != "GET":
            headers["Content-Type"] = "application/json"

        try:
            res = self._http_json(url, method=method_u, headers=headers, body_bytes=body_bytes, timeout=timeout)
            if int(res.get("retCode", -1)) == 10002 and retry_on_clock:
                self.sync_server_clock(force=True)
                return self._signed_request(method, path, params, timeout=timeout, retry_on_clock=False)
            return res
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            return {"retCode": -2, "retMsg": f"Error de red Bybit V5: {exc}"}

    def connect(self, mode: Optional[str] = None) -> bool:
        """Conecta y autentica contra la cuenta Bybit V5 seleccionada (DEMO o REAL)."""
        with self._lock:
            target = (mode or self.active_mode or "DEMO").upper()
            if target not in ("DEMO", "REAL"):
                self.last_error_message = f"Modo Bybit inválido: {target}"
                return False
            if not self.has_credentials(target):
                self.last_error_message = (
                    f"No hay llaves API configuradas para Bybit {target} en .env."
                )
                self.is_connected = False
                return False

            self.active_mode = target
            self.sync_server_clock(force=True)
            wallet = self.get_wallet_summary()
            if not wallet.get("success"):
                self.is_connected = False
                self.last_error_message = wallet.get("error", "Fallo al autenticar billetera Bybit.")
                return False

            self.load_instrument_specs(force=False)
            self.is_connected = True
            self.last_error_message = ""
            return True

    def get_wallet_summary(self) -> Dict[str, Any]:
        """Consulta saldo real / demo de la Cuenta de Trading Unificada (UTA) en USDT."""
        res = self._signed_request("GET", "/v5/account/wallet-balance", {"accountType": "UNIFIED"})
        if int(res.get("retCode", -1)) != 0:
            return {"success": False, "error": f"({res.get('retCode')}) {res.get('retMsg')}"}

        acc_list = (res.get("result") or {}).get("list") or []
        if not acc_list:
            return {
                "success": True,
                "mode": self.active_mode,
                "currency": "USDT",
                "equity": 0.0,
                "wallet_balance": 0.0,
                "available_balance": 0.0,
                "unrealized_pnl": 0.0,
            }

        acc = acc_list[0]
        total_eq = float(acc.get("totalEquity") or 0.0)
        total_wal = float(acc.get("totalWalletBalance") or total_eq)
        total_avail = float(acc.get("totalAvailableBalance") or total_wal)
        total_upl = float(acc.get("totalPerpUPL") or 0.0)

        usdt_wal = 0.0
        usdt_eq = 0.0
        for c in (acc.get("coin") or []):
            if str(c.get("coin", "")).upper() == "USDT":
                usdt_wal = float(c.get("walletBalance") or 0.0)
                usdt_eq = float(c.get("equity") or usdt_wal)
                break

        eff_wal = usdt_wal if usdt_wal > 0 else total_wal
        eff_eq = usdt_eq if usdt_eq > 0 else total_eq
        return {
            "success": True,
            "mode": self.active_mode,
            "currency": "USDT",
            "wallet_balance": round(eff_wal, 4),
            "equity": round(eff_eq, 4),
            "available_balance": round(total_avail if total_avail > 0 else eff_eq, 4),
            "unrealized_pnl": round(total_upl, 4),
            "margin_used": round(float(acc.get("totalInitialMargin") or 0.0), 4),
        }

    def apply_demo_funds(self, amount_usdt: float = 100.0) -> Dict[str, Any]:
        """Solicita recarga de USDT virtuales (disponible únicamente en modo DEMO)."""
        if self.active_mode != "DEMO":
            return {"success": False, "error": "Recarga virtual permitida únicamente en modo DEMO."}
        amt_int = max(10, int(round(float(amount_usdt))))
        res = self._signed_request(
            "POST",
            "/v5/account/demo-apply-money",
            {"adjustType": 0, "utaDemoApplyMoney": [{"coin": "USDT", "amountStr": str(amt_int)}]},
        )
        if int(res.get("retCode", -1)) != 0:
            return {"success": False, "error": f"({res.get('retCode')}) {res.get('retMsg')}"}
        return {"success": True, "added_usdt": amt_int, "wallet": self.get_wallet_summary()}

    def load_instrument_specs(self, force: bool = False) -> Dict[str, Dict[str, Any]]:
        """Descarga y cachea especificaciones exactas de todos los contratos perpetuos USDT."""
        now_mono = time.monotonic()
        if self._specs_cache and not force and (now_mono - self._specs_loaded_mono) < 1800.0:
            return self._specs_cache
        try:
            url = f"{BYBIT_PUBLIC_MAINNET}/v5/market/instruments-info?category=linear&limit=1000"
            res = self._http_json(url, timeout=10.0)
            rows = ((res.get("result") or {}).get("list")) or []
            parsed: Dict[str, Dict[str, Any]] = {}
            for row in rows:
                if row.get("status") != "Trading" or row.get("quoteCoin") != "USDT":
                    continue
                sym = str(row.get("symbol") or "").upper()
                lot = row.get("lotSizeFilter") or {}
                px_f = row.get("priceFilter") or {}
                lev_f = row.get("leverageFilter") or {}
                parsed[sym] = {
                    "symbol": sym,
                    "tick_size": str(px_f.get("tickSize") or "0.01"),
                    "tick_size_f": float(px_f.get("tickSize") or 0.01),
                    "price_scale": int(row.get("priceScale") or 4),
                    "qty_step": str(lot.get("qtyStep") or "0.01"),
                    "qty_step_f": float(lot.get("qtyStep") or 0.01),
                    "min_qty": float(lot.get("minOrderQty") or 0.01),
                    "max_qty": float(lot.get("maxOrderQty") or 1e9),
                    "min_notional": float(lot.get("minNotionalValue") or 5.0),
                    "max_leverage": float(lev_f.get("maxLeverage") or 20.0),
                }
            if parsed:
                self._specs_cache = parsed
                self._specs_loaded_mono = now_mono
        except Exception:
            pass
        return self._specs_cache

    def get_symbol_spec(self, symbol: str) -> Optional[Dict[str, Any]]:
        specs = self.load_instrument_specs(force=False)
        return specs.get((symbol or "").strip().upper())

    def get_batch_tickers(self, symbols: Optional[List[str]] = None) -> Dict[str, Dict[str, Any]]:
        """Obtiene precio, spread, Funding Rate, Open Interest y volumen 24h en 1 sola petición."""
        try:
            res = self._http_json(f"{BYBIT_PUBLIC_MAINNET}/v5/market/tickers?category=linear", timeout=8.0)
            rows = ((res.get("result") or {}).get("list")) or []
            wanted = {s.upper() for s in symbols} if symbols else None
            out: Dict[str, Dict[str, Any]] = {}
            for r in rows:
                sym = str(r.get("symbol") or "").upper()
                if wanted and sym not in wanted:
                    continue
                last_px = float(r.get("lastPrice") or 0.0)
                bid1 = float(r.get("bid1Price") or last_px)
                ask1 = float(r.get("ask1Price") or last_px)
                mid = 0.5 * (bid1 + ask1) if (bid1 > 0 and ask1 > 0) else last_px
                spread_usd = max(0.0, ask1 - bid1)
                spread_bps = (spread_usd / mid * 10_000.0) if mid > 0 else 0.0
                out[sym] = {
                    "symbol": sym,
                    "last_price": last_px,
                    "bid": bid1,
                    "ask": ask1,
                    "mid": mid,
                    "spread_usd": spread_usd,
                    "spread_bps": round(spread_bps, 2),
                    "funding_rate": float(r.get("fundingRate") or 0.0),
                    "funding_rate_bps": round(float(r.get("fundingRate") or 0.0) * 10_000.0, 3),
                    "open_interest_usd": float(r.get("openInterestValue") or 0.0),
                    "turnover_24h_usd": float(r.get("turnover24h") or 0.0),
                    "change_24h_pct": round(float(r.get("price24hPcnt") or 0.0) * 100.0, 2),
                }
            return out
        except Exception:
            return {}

    def get_orderbook_l2(self, symbol: str, limit: int = 50) -> Dict[str, Any]:
        """
        Lee el Libro de Órdenes Real Nivel 2 (hasta 50 niveles Bid/Ask):
        - Calcula Desequilibrio OBI Top-5 y Top-25 (-100% a +100%).
        - Calcula Micro-Price de Stoikov (hacia dónde empujan las ballenas el siguiente tick).
        - Identifica los Muros Reales más grandes de Compra (Bid Wall) y Venta (Ask Wall) en USDT.
        """
        sym = (symbol or "").strip().upper()
        try:
            url = f"{BYBIT_PUBLIC_MAINNET}/v5/market/orderbook?category=linear&symbol={sym}&limit={min(200, max(5, int(limit)))}"
            res = self._http_json(url, timeout=6.0)
            result = res.get("result") or {}
            bids_raw = result.get("b") or []
            asks_raw = result.get("a") or []
            if not bids_raw or not asks_raw:
                return {"success": False, "symbol": sym}

            bids = [(float(p), float(q), float(p) * float(q)) for p, q in bids_raw if float(p) > 0 and float(q) > 0]
            asks = [(float(p), float(q), float(p) * float(q)) for p, q in asks_raw if float(p) > 0 and float(q) > 0]
            if not bids or not asks:
                return {"success": False, "symbol": sym}

            b0_px, b0_q, _ = bids[0]
            a0_px, a0_q, _ = asks[0]
            mid = 0.5 * (b0_px + a0_px)
            micro_px = ((b0_px * a0_q) + (a0_px * b0_q)) / max(1e-12, b0_q + a0_q)
            micro_shift_bps = ((micro_px - mid) / mid * 10_000.0) if mid > 0 else 0.0

            bid_usd_5 = sum(u for _, _, u in bids[:5])
            ask_usd_5 = sum(u for _, _, u in asks[:5])
            obi_5_pct = ((bid_usd_5 - ask_usd_5) / max(1.0, bid_usd_5 + ask_usd_5)) * 100.0

            bid_usd_25 = sum(u for _, _, u in bids[:25])
            ask_usd_25 = sum(u for _, _, u in asks[:25])
            obi_25_pct = ((bid_usd_25 - ask_usd_25) / max(1.0, bid_usd_25 + ask_usd_25)) * 100.0

            max_bid_wall = max(bids[:35], key=lambda row: row[2])
            max_ask_wall = max(asks[:35], key=lambda row: row[2])

            return {
                "success": True,
                "symbol": sym,
                "best_bid": b0_px,
                "best_ask": a0_px,
                "mid_price": mid,
                "micro_price": micro_px,
                "micro_shift_bps": round(micro_shift_bps, 3),
                "spread_usd": max(0.0, a0_px - b0_px),
                "spread_bps": round((max(0.0, a0_px - b0_px) / mid) * 10_000.0, 3) if mid > 0 else 0.0,
                "obi_5_pct": round(obi_5_pct, 2),
                "obi_25_pct": round(obi_25_pct, 2),
                "bid_depth_25_usd": round(bid_usd_25, 2),
                "ask_depth_25_usd": round(ask_usd_25, 2),
                "whale_bid_wall": {"price": max_bid_wall[0], "usdt": round(max_bid_wall[2], 2)},
                "whale_ask_wall": {"price": max_ask_wall[0], "usdt": round(max_ask_wall[2], 2)},
                "top_bids": [{"price": p, "qty": q, "usdt": round(u, 2)} for p, q, u in bids[:14]],
                "top_asks": [{"price": p, "qty": q, "usdt": round(u, 2)} for p, q, u in asks[:14]],
            }
        except Exception:
            return {"success": False, "symbol": sym}

    def get_recent_trade_flow(self, symbol: str, limit: int = 80) -> Dict[str, Any]:
        """Mide el flujo real de agresores a mercado (Buy vs Sell market orders en USDT)."""
        sym = (symbol or "").strip().upper()
        try:
            url = f"{BYBIT_PUBLIC_MAINNET}/v5/market/recent-trade?category=linear&symbol={sym}&limit={min(200, max(10, int(limit)))}"
            res = self._http_json(url, timeout=6.0)
            rows = ((res.get("result") or {}).get("list")) or []
            if not rows:
                return {"success": False, "symbol": sym, "aggressor_delta_pct": 0.0}

            buy_usd = 0.0
            sell_usd = 0.0
            whale_buy_prints = 0
            whale_sell_prints = 0
            times: List[int] = []
            prints_out: List[Dict[str, Any]] = []
            for idx_tr, tr in enumerate(rows):
                px = float(tr.get("price") or 0.0)
                sz = float(tr.get("size") or 0.0)
                notional = px * sz
                t_ms = int(tr.get("time") or 0)
                if t_ms > 0:
                    times.append(t_ms)
                is_buy_tr = str(tr.get("side") or "").lower() == "buy"
                if is_buy_tr:
                    buy_usd += notional
                    if notional >= 15_000.0:
                        whale_buy_prints += 1
                else:
                    sell_usd += notional
                    if notional >= 15_000.0:
                        whale_sell_prints += 1
                if idx_tr < 18:
                    t_lbl = time.strftime("%H:%M:%S", time.localtime(t_ms / 1000.0)) if t_ms > 0 else ""
                    prints_out.append({
                        "time": t_lbl,
                        "side": "BUY" if is_buy_tr else "SELL",
                        "price": px,
                        "qty": sz,
                        "usdt": round(notional, 2),
                        "is_whale": notional >= 10_000.0,
                    })

            tot = buy_usd + sell_usd
            delta_pct = ((buy_usd - sell_usd) / tot * 100.0) if tot > 0 else 0.0
            span_sec = max(1.0, (max(times) - min(times)) / 1000.0) if len(times) >= 2 else 10.0
            return {
                "success": True,
                "symbol": sym,
                "buy_aggressor_usd": round(buy_usd, 2),
                "sell_aggressor_usd": round(sell_usd, 2),
                "aggressor_delta_pct": round(delta_pct, 2),
                "usdt_per_sec": round(tot / span_sec, 2),
                "trades_per_sec": round(len(rows) / span_sec, 2),
                "whale_buy_prints": whale_buy_prints,
                "whale_sell_prints": whale_sell_prints,
                "recent_prints": prints_out,
            }
        except Exception:
            return {"success": False, "symbol": sym, "aggressor_delta_pct": 0.0}

    def get_klines_df(self, symbol: str, timeframe: str = "M5", limit: int = 150) -> Optional[pd.DataFrame]:
        """Descarga velas OHLCV reales ordenadas cronológicamente (antigua -> reciente)."""
        sym = (symbol or "").strip().upper()
        iv = INTERVAL_MAP.get(timeframe.upper(), timeframe)
        try:
            url = (
                f"{BYBIT_PUBLIC_MAINNET}/v5/market/kline?category=linear"
                f"&symbol={sym}&interval={iv}&limit={min(500, max(20, int(limit)))}"
            )
            res = self._http_json(url, timeout=8.0)
            rows = ((res.get("result") or {}).get("list")) or []
            if not rows:
                return None
            # Bybit entrega de más reciente a más antigua -> invertimos
            chron = rows[::-1]
            df = pd.DataFrame(
                chron,
                columns=["ts_ms", "open", "high", "low", "close", "volume", "turnover"],
            )
            for col in ("open", "high", "low", "close", "volume", "turnover"):
                df[col] = pd.to_numeric(df[col], errors="coerce")
            df["time"] = pd.to_datetime(pd.to_numeric(df["ts_ms"], errors="coerce"), unit="ms", utc=True)
            return df.dropna(subset=["open", "high", "low", "close"]).reset_index(drop=True)
        except Exception:
            return None

    def get_open_positions(self) -> List[Dict[str, Any]]:
        """Lista todas las posiciones lineales USDT actualmente abiertas en Bybit."""
        res = self._signed_request(
            "GET",
            "/v5/position/list",
            {"category": "linear", "settleCoin": "USDT", "limit": 50},
        )
        if int(res.get("retCode", -1)) != 0:
            return []
        rows = ((res.get("result") or {}).get("list")) or []
        out: List[Dict[str, Any]] = []
        for p in rows:
            sz = float(p.get("size") or 0.0)
            if sz <= 0:
                continue
            raw_side = str(p.get("side") or "")
            action = "LONG" if raw_side.lower() == "buy" else "SHORT"
            out.append({
                "symbol": str(p.get("symbol") or "").upper(),
                "side": raw_side,
                "action": action,
                "size": sz,
                "entry_price": float(p.get("avgPrice") or 0.0),
                "mark_price": float(p.get("markPrice") or 0.0),
                "sl": float(p.get("stopLoss") or 0.0),
                "tp": float(p.get("takeProfit") or 0.0),
                "leverage": float(p.get("leverage") or 1.0),
                "position_value_usd": float(p.get("positionValue") or 0.0),
                "unrealized_pnl": float(p.get("unrealisedPnl") or 0.0),
                "liq_price": float(p.get("liqPrice") or 0.0) if p.get("liqPrice") else 0.0,
                "position_idx": int(p.get("positionIdx") or 0),
                "created_time_ms": int(p.get("createdTime") or 0),
                "updated_time_ms": int(p.get("updatedTime") or 0),
            })
        return out

    def get_closed_pnl(self, limit: int = 40) -> List[Dict[str, Any]]:
        """Obtiene historial real de operaciones cerradas en Bybit (PnL neto después de comisiones)."""
        res = self._signed_request(
            "GET",
            "/v5/position/closed-pnl",
            {"category": "linear", "limit": min(100, max(5, int(limit)))},
        )
        if int(res.get("retCode", -1)) != 0:
            return []
        rows = ((res.get("result") or {}).get("list")) or []
        out: List[Dict[str, Any]] = []
        for r in rows:
            out.append({
                "order_id": str(r.get("orderId") or ""),
                "symbol": str(r.get("symbol") or "").upper(),
                "closed_side": str(r.get("side") or ""),
                "position_action": "SHORT" if str(r.get("side") or "").lower() == "buy" else "LONG",
                "qty": float(r.get("qty") or 0.0),
                "avg_entry_price": float(r.get("avgEntryPrice") or 0.0),
                "avg_exit_price": float(r.get("avgExitPrice") or 0.0),
                "closed_pnl": round(float(r.get("closedPnl") or 0.0), 4),
                "leverage": float(r.get("leverage") or 1.0),
                "created_time_ms": int(r.get("createdTime") or 0),
                "updated_time_ms": int(r.get("updatedTime") or 0),
            })
        return out

    def ensure_safe_leverage(self, symbol: str, target_leverage: int = 4) -> None:
        """Fija apalancamiento conservador (<= 4x por defecto) para cuentas pequeñas."""
        sym = (symbol or "").strip().upper()
        spec = self.get_symbol_spec(sym) or {}
        lev = max(1, min(int(target_leverage), int(float(spec.get("max_leverage") or 10))))
        cache_key = (self.active_mode, sym, lev)
        if cache_key in self._leverage_set_symbols:
            return
        res = self._signed_request(
            "POST",
            "/v5/position/set-leverage",
            {
                "category": "linear",
                "symbol": sym,
                "buyLeverage": str(lev),
                "sellLeverage": str(lev),
            },
        )
        # 0 = cambiado OK, 110043 = ya estaba en ese mismo apalancamiento
        if int(res.get("retCode", -1)) in (0, 110043):
            self._leverage_set_symbols.add(cache_key)

    def place_linear_order(
        self,
        *,
        symbol: str,
        action: str,
        qty: float,
        sl_price: float,
        tp_price: float,
        order_link_id: Optional[str] = None,
        max_leverage: int = 4,
    ) -> Dict[str, Any]:
        """Envía orden a mercado con Stop Loss y Take Profit nativos alojados en Bybit."""
        sym = (symbol or "").strip().upper()
        spec = self.get_symbol_spec(sym)
        if not spec:
            return {"success": False, "error": f"Contrato {sym} no disponible en Bybit Linear."}

        is_long = str(action).upper() in ("LONG", "BUY")
        bybit_side = "Buy" if is_long else "Sell"
        q_val, q_str = quantize_step(qty, spec["qty_step"], rounding=ROUND_DOWN)
        if q_val < spec["min_qty"]:
            return {"success": False, "error": f"Cantidad {q_val} inferior al mínimo {spec['min_qty']} en {sym}."}

        _, sl_str = quantize_step(sl_price, spec["tick_size"], rounding=ROUND_HALF_UP)
        _, tp_str = quantize_step(tp_price, spec["tick_size"], rounding=ROUND_HALF_UP)

        self.ensure_safe_leverage(sym, target_leverage=max_leverage)

        base_payload: Dict[str, Any] = {
            "category": "linear",
            "symbol": sym,
            "side": bybit_side,
            "orderType": "Market",
            "qty": q_str,
            "timeInForce": "IOC",
            "positionIdx": 0,
            "tpslMode": "Full",
            "stopLoss": sl_str,
            "takeProfit": tp_str,
            "slOrderType": "Market",
            "tpOrderType": "Market",
            "slTriggerBy": "MarkPrice",
            "tpTriggerBy": "LastPrice",
        }
        if order_link_id:
            base_payload["orderLinkId"] = str(order_link_id)[:36]

        res = self._signed_request("POST", "/v5/order/create", base_payload)
        # Respaldo automático si el usuario tiene activado Hedge Mode (positionIdx 1=Buy, 2=Sell)
        if int(res.get("retCode", -1)) == 10001 and "position idx" in str(res.get("retMsg", "")).lower():
            base_payload["positionIdx"] = 1 if is_long else 2
            res = self._signed_request("POST", "/v5/order/create", base_payload)

        if int(res.get("retCode", -1)) != 0:
            return {"success": False, "error": f"({res.get('retCode')}) {res.get('retMsg')}"}

        order_id = str((res.get("result") or {}).get("orderId") or "")
        return {
            "success": True,
            "order_id": order_id,
            "symbol": sym,
            "action": "LONG" if is_long else "SHORT",
            "side": bybit_side,
            "qty": q_val,
            "sl": float(sl_str),
            "tp": float(tp_str),
        }

    def modify_position_stops(
        self,
        *,
        symbol: str,
        sl_price: Optional[float] = None,
        tp_price: Optional[float] = None,
        position_idx: int = 0,
    ) -> Tuple[bool, str]:
        """Actualiza Stop Loss y/o Take Profit nativos de una posición abierta en Bybit."""
        sym = (symbol or "").strip().upper()
        spec = self.get_symbol_spec(sym)
        if not spec:
            return False, f"Especificación no encontrada para {sym}."

        payload: Dict[str, Any] = {
            "category": "linear",
            "symbol": sym,
            "positionIdx": int(position_idx),
            "tpslMode": "Full",
        }
        if sl_price is not None and sl_price > 0:
            _, sl_s = quantize_step(sl_price, spec["tick_size"], rounding=ROUND_HALF_UP)
            payload["stopLoss"] = sl_s
            payload["slTriggerBy"] = "MarkPrice"
        if tp_price is not None and tp_price > 0:
            _, tp_s = quantize_step(tp_price, spec["tick_size"], rounding=ROUND_HALF_UP)
            payload["takeProfit"] = tp_s
            payload["tpTriggerBy"] = "LastPrice"

        res = self._signed_request("POST", "/v5/position/trading-stop", payload)
        code = int(res.get("retCode", -1))
        # 34040 = "not modified" (ya estaba en el mismo nivel exacto)
        if code in (0, 34040):
            return True, "OK"
        return False, f"({code}) {res.get('retMsg')}"

    def close_position_market(
        self,
        *,
        symbol: str,
        action: str,
        qty: float,
        position_idx: int = 0,
    ) -> Tuple[bool, str]:
        """Cierra al 100% una posición abierta mediante orden Market reduceOnly."""
        sym = (symbol or "").strip().upper()
        spec = self.get_symbol_spec(sym)
        if not spec:
            return False, f"Especificación no encontrada para {sym}."
        _, q_str = quantize_step(qty, spec["qty_step"], rounding=ROUND_DOWN)
        close_side = "Sell" if str(action).upper() in ("LONG", "BUY") else "Buy"
        res = self._signed_request(
            "POST",
            "/v5/order/create",
            {
                "category": "linear",
                "symbol": sym,
                "side": close_side,
                "orderType": "Market",
                "qty": q_str,
                "reduceOnly": True,
                "timeInForce": "IOC",
                "positionIdx": int(position_idx),
            },
        )
        if int(res.get("retCode", -1)) == 0:
            return True, str((res.get("result") or {}).get("orderId") or "OK")
        return False, f"({res.get('retCode')}) {res.get('retMsg')}"

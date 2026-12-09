"""
Puente Institucional de Libro de Órdenes Real Nivel 2 (`XAUTUSDT` Bybit V5 Público -> Oro MT5)
y Asignador Determinista de Riesgo por Confluencia Multi-Motor (`<= 2.0%` Estricto):

1. `GoldL2OrderBookBridge`:
   - Lee sin llaves API ni gasto de tokens IA el Libro de Órdenes Real Nivel 2 (50 niveles Bid/Ask)
     y el flujo agresor reciente de `XAUTUSDT` (Oro perpetuo 24/7).
   - 0.0 ms de bloqueo sobre el lazo MT5: usa caché en memoria (`4.5s`), archivo puente compartido
     entre procesos `data/gold_l2_bridge.json` (`6.0s`) y refresco asíncrono en hilo ligero.
   - Si no hay red o en backtests históricos OHLCV (`allow_network=False`), degrada en modo neutro
     limpio (`available=False`) sin bloquear ni alterar la geometría estructural.

2. `compute_real_confluence_risk_pct`:
   - Escala determinísticamente el presupuesto de riesgo dentro del techo innegociable `<= 2.0%`:
     * `TIER_S_CONFLUENCE` (100% del presupuesto del usuario, hasta `2.0%`): cuando dispara el motor
       `HFT_8020` (`6H Sweep` / `Killzone 2H Runner`) o cuando convergen `>= 2` pilares independientes
       (`Estructura M5 6H/HTF` + `Velocidad Kalman` + `Dólar DXY 15m` + `Ballenas Nivel 2 XAUTUSDT`).
     * `TIER_A_SINGLE` (64% defensivo del presupuesto, ej. `1.15%` sobre `1.80%`): cuando opera un
       solo motor aislado sin confirmación macro `DXY` ni barrido mayor `6H`.
     * `Escudo Anti-Muro Ballena Nivel 2`: si el Libro Nivel 2 real muestra un muro institucional
       masivo en contra (`|OBI_25| >= 32%` y `Micro-Price` empujando en contra), recorta el riesgo
       por `0.62x` para proteger el capital real.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import threading
import time
import urllib.request
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[2]
GOLD_L2_CACHE_FILE = ROOT / "data" / "gold_l2_bridge.json"
BYBIT_PUBLIC_URL = "https://api.bybit.com"


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        num = float(val)
        return num if math.isfinite(num) else default
    except (TypeError, ValueError):
        return default


class GoldL2OrderBookBridge:
    """Sensor compartido no bloqueante de liquidez Nivel 2 (`XAUTUSDT`) para los motores de Oro MT5."""

    def __init__(self, cache_file: Path = GOLD_L2_CACHE_FILE, ttl_sec: float = 4.5):
        self.cache_file = Path(cache_file)
        self.ttl_sec = max(1.5, float(ttl_sec))
        self._lock = threading.Lock()
        self._mem_snap: Optional[Dict[str, Any]] = None
        self._mem_ts: float = 0.0
        self._refreshing: bool = False
        self._last_attempt_ts: float = 0.0

    @staticmethod
    def _http_get_json(url: str, timeout: float = 1.8) -> Dict[str, Any]:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "NexusGoldL2Bridge/5.0", "Accept": "application/json"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))

    @classmethod
    def fetch_live_xaut_l2(cls, symbol: str = "XAUTUSDT", timeout: float = 1.8) -> Dict[str, Any]:
        """Consulta 50 niveles Bid/Ask reales de `XAUTUSDT` en Bybit V5 público (0 tokens, 0 API keys)."""
        sym = (symbol or "XAUTUSDT").strip().upper()
        now_epoch = round(time.time(), 3)
        try:
            ob_url = f"{BYBIT_PUBLIC_URL}/v5/market/orderbook?category=linear&symbol={sym}&limit=50"
            res = cls._http_get_json(ob_url, timeout=timeout)
            result = res.get("result") or {}
            bids_raw = result.get("b") or []
            asks_raw = result.get("a") or []
            bids = [(float(p), float(q), float(p) * float(q)) for p, q in bids_raw if float(p) > 0 and float(q) > 0]
            asks = [(float(p), float(q), float(p) * float(q)) for p, q in asks_raw if float(p) > 0 and float(q) > 0]
            if not bids or not asks:
                return {"available": False, "symbol": sym, "ts": now_epoch}

            b0_px, b0_q, _ = bids[0]
            a0_px, a0_q, _ = asks[0]
            mid = 0.5 * (b0_px + a0_px)
            micro_px = ((b0_px * a0_q) + (a0_px * b0_q)) / max(1e-12, b0_q + a0_q)
            micro_shift_bps = ((micro_px - mid) / mid * 10_000.0) if mid > 0 else 0.0

            bid_5 = sum(u for _, _, u in bids[:5])
            ask_5 = sum(u for _, _, u in asks[:5])
            obi_5 = ((bid_5 - ask_5) / max(1.0, bid_5 + ask_5)) * 100.0

            bid_25 = sum(u for _, _, u in bids[:25])
            ask_25 = sum(u for _, _, u in asks[:25])
            obi_25 = ((bid_25 - ask_25) / max(1.0, bid_25 + ask_25)) * 100.0

            max_bid = max(bids[:35], key=lambda r: r[2])
            max_ask = max(asks[:35], key=lambda r: r[2])
            wall_ratio = (max_bid[2] - max_ask[2]) / max(1.0, max_bid[2] + max_ask[2]) * 100.0

            if obi_25 >= 18.0 and micro_shift_bps >= 0.0:
                book_bias = "BULLISH_WHALE_SUPPORT"
            elif obi_25 <= -18.0 and micro_shift_bps <= 0.0:
                book_bias = "BEARISH_WHALE_SUPPLY"
            else:
                book_bias = "NEUTRAL_BOOK"

            return {
                "available": True,
                "symbol": sym,
                "ts": now_epoch,
                "mid_price": round(mid, 2),
                "obi_5_pct": round(obi_5, 2),
                "obi_25_pct": round(obi_25, 2),
                "micro_shift_bps": round(micro_shift_bps, 3),
                "bid_depth_25_usd": round(bid_25, 2),
                "ask_depth_25_usd": round(ask_25, 2),
                "whale_wall_imbalance_pct": round(wall_ratio, 2),
                "whale_bid_wall": {"price": max_bid[0], "usdt": round(max_bid[2], 2)},
                "whale_ask_wall": {"price": max_ask[0], "usdt": round(max_ask[2], 2)},
                "book_bias": book_bias,
            }
        except Exception:
            return {"available": False, "symbol": sym, "ts": now_epoch}

    def _read_disk_cache(self, max_age_sec: float = 6.5) -> Optional[Dict[str, Any]]:
        try:
            if not self.cache_file.exists():
                return None
            data = json.loads(self.cache_file.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not data.get("available"):
                return None
            if (time.time() - _safe_float(data.get("ts"), 0.0)) <= max_age_sec:
                return data
        except Exception:
            pass
        return None

    def _write_disk_cache(self, snap: Dict[str, Any]) -> None:
        try:
            self.cache_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cache_file.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.cache_file)
        except Exception:
            pass

    def _refresh_worker(self) -> None:
        try:
            snap = self.fetch_live_xaut_l2()
            if snap.get("available"):
                with self._lock:
                    self._mem_snap = snap
                    self._mem_ts = time.time()
                self._write_disk_cache(snap)
        finally:
            with self._lock:
                self._refreshing = False

    def get_snapshot(self, *, allow_network: bool = True, force_sync: bool = False) -> Dict[str, Any]:
        """
        Obtiene el estado Nivel 2 actual en 0.0 ms (desde memoria o `data/gold_l2_bridge.json`).
        Si expiró y `allow_network=True`, dispara refresco en segundo plano sin frenar a MT5.
        """
        now = time.time()
        with self._lock:
            if self._mem_snap and (now - self._mem_ts) <= self.ttl_sec:
                return dict(self._mem_snap)

        disk_snap = self._read_disk_cache(max_age_sec=max(self.ttl_sec + 2.0, 6.5))
        if disk_snap:
            with self._lock:
                self._mem_snap = disk_snap
                self._mem_ts = _safe_float(disk_snap.get("ts"), now)
            return dict(disk_snap)

        if not allow_network:
            return {"available": False, "book_bias": "OFFLINE_NEUTRAL"}

        if force_sync:
            snap = self.fetch_live_xaut_l2()
            if snap.get("available"):
                with self._lock:
                    self._mem_snap = snap
                    self._mem_ts = time.time()
                self._write_disk_cache(snap)
                return dict(snap)
            return {"available": False, "book_bias": "OFFLINE_NEUTRAL"}

        with self._lock:
            should_spawn = (not self._refreshing) and ((now - self._last_attempt_ts) >= 3.0)
            if should_spawn:
                self._refreshing = True
                self._last_attempt_ts = now
                t = threading.Thread(target=self._refresh_worker, name="gold-l2-refresh", daemon=True)
                t.start()
            if self._mem_snap and (now - self._mem_ts) <= 20.0:
                return dict(self._mem_snap)

        return {"available": False, "book_bias": "WARMING_UP"}


_SHARED_GOLD_L2_BRIDGE = GoldL2OrderBookBridge()


def get_shared_gold_l2_snapshot(*, allow_network: bool = True, force_sync: bool = False) -> Dict[str, Any]:
    return _SHARED_GOLD_L2_BRIDGE.get_snapshot(allow_network=allow_network, force_sync=force_sync)


def extract_dxy_context_from_macro_state(macro_snapshot: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Extrae el pulso DXY más reciente desde `data/macro_sniper_state.json` (si 8030 está activo)
    o desde `macro_snapshot` (`MacroNewsEngine`) para que 8040 y 8020 compartan visión del dólar.
    """
    sniper_file = ROOT / "data" / "macro_sniper_state.json"
    try:
        if sniper_file.exists():
            st = json.loads(sniper_file.read_text(encoding="utf-8"))
            ll = st.get("lead_lag") if isinstance(st, dict) else None
            if isinstance(ll, dict) and ll.get("success"):
                return {
                    "has_dxy": True,
                    "source": "MACRO_SNIPER_8030",
                    "dxy_z_15m": _safe_float(ll.get("dxy_z_15m"), _safe_float(ll.get("dxy_z_5m"), 0.0)),
                    "dxy_vs_ema20_bps": _safe_float(ll.get("dxy_vs_ema20_bps"), 0.0),
                    "macro_fair_pressure": _safe_float(ll.get("macro_fair_pressure"), 0.0),
                }
    except Exception:
        pass

    snap = macro_snapshot if isinstance(macro_snapshot, dict) else {}
    dxy_ext = snap.get("dxy") if isinstance(snap.get("dxy"), dict) else {}
    if dxy_ext and dxy_ext.get("price"):
        chg = _safe_float(dxy_ext.get("change_pct"), 0.0)
        synth_z15 = round(max(-3.5, min(3.5, chg / 0.16)), 2)
        return {
            "has_dxy": True,
            "source": "MACRO_NEWS_SNAPSHOT",
            "dxy_z_15m": synth_z15,
            "dxy_vs_ema20_bps": round(chg * 35.0, 2),
            "macro_fair_pressure": round(-synth_z15 * 25.0, 1),
        }
    return {"has_dxy": False, "source": "NONE"}


def compute_real_confluence_risk_pct(
    *,
    action: str,
    user_max_risk_pct: float,
    engine_source: str,
    liq: Optional[Dict[str, Any]] = None,
    kalman_vel: Optional[float] = None,
    dxy_context: Optional[Dict[str, Any]] = None,
    l2_snapshot: Optional[Dict[str, Any]] = None,
    hwm_throttled: bool = False,
) -> Dict[str, Any]:
    """
    Calcula el riesgo determinista por confluencia (`<= 2.0%` estricto):
    - `TIER_S_CONFLUENCE` (100% del presupuesto `cap <= 2.0%`): motor `HFT_8020` (`PF 2.05`)
      o `>= 2` pilares independientes confirmados (`Estructura 6H/HTF`, `Kalman`, `DXY 15m`, `Ballenas L2`).
    - `TIER_A_SINGLE` (64% defensivo del presupuesto, ej. `1.15%` sobre `1.80%`): disparo aislado de 1 solo pilar
      sin confirmación de `DXY` ni extremo mayor `6H`.
    - `Escudo Anti-Ballena L2`: si `XAUTUSDT` Nivel 2 muestra muro institucional opuesto (`|OBI_25| >= 32%`),
      recorta el riesgo por `0.62x`.
    """
    act = (action or "").upper()
    is_buy = act == "BUY"
    cap = min(2.0, max(0.25, float(user_max_risk_pct or 1.8)))
    if hwm_throttled:
        cap = max(0.25, round(cap * 0.50, 2))

    liq_d = liq if isinstance(liq, dict) else {}
    pillars: List[str] = []

    # Pilar 1: Estructura Mayor 6H (72 velas M5) o Ignición Killzone H4+H1+ER15
    c_cl = _safe_float(liq_d.get("m5_c_closed"))
    sw_lo2 = _safe_float(liq_d.get("m5_sw_lo2"), c_cl)
    sw_hi2 = _safe_float(liq_d.get("m5_sw_hi2"), c_cl)
    d72_lo = _safe_float(liq_d.get("m5_lo_72"), 0.0)
    d72_hi = _safe_float(liq_d.get("m5_hi_72"), 0.0)
    h4_cl = str(liq_d.get("h4_closed_bias") or liq_d.get("h4_bias") or "NEUTRAL").upper()
    h1_b = bool(liq_d.get("h1_strong_bull"))
    h1_s = bool(liq_d.get("h1_strong_bear"))
    er15 = _safe_float(liq_d.get("kaufman_er_m15"), 0.0)

    major_6h_or_htf = False
    if is_buy:
        if (d72_lo > 0 and sw_lo2 <= d72_lo and c_cl > d72_lo) or (h4_cl == "BULLISH" and h1_b and er15 >= 0.36):
            major_6h_or_htf = True
    else:
        if (d72_hi > 0 and sw_hi2 >= d72_hi and c_cl < d72_hi) or (h4_cl == "BEARISH" and h1_s and er15 >= 0.36):
            major_6h_or_htf = True
    if major_6h_or_htf or engine_source == "HFT_8020":
        pillars.append("ESTRUCTURA_6H_HTF")

    # Pilar 2: Cinemática de Kalman con signo confirmado
    if kalman_vel is not None:
        kv = _safe_float(kalman_vel, 0.0)
        if (is_buy and kv > 0.01) or ((not is_buy) and kv < -0.01):
            pillars.append("KALMAN_MOMENTUM")

    # Pilar 3: Divergencia / Respaldo Macro DXY 15m
    dxy_d = dxy_context if isinstance(dxy_context, dict) else {}
    has_dxy = bool(dxy_d.get("has_dxy") or ("dxy_z_15m" in dxy_d) or ("dxy_z_5m" in dxy_d))
    if has_dxy:
        dz15 = _safe_float(dxy_d.get("dxy_z_15m"), _safe_float(dxy_d.get("dxy_z_5m"), 0.0))
        d_bps = _safe_float(dxy_d.get("dxy_vs_ema20_bps"), 0.0)
        press = _safe_float(dxy_d.get("macro_fair_pressure"), 0.0)
        if is_buy and ((dz15 <= 0.15 and d_bps <= 5.0) or press >= 14.0):
            pillars.append("DXY_15M_ALIGNED")
        elif (not is_buy) and ((dz15 >= -0.15 and d_bps >= -5.0) or press <= -14.0):
            pillars.append("DXY_15M_ALIGNED")

    # Pilar 4: Libro de Órdenes Real Nivel 2 (`XAUTUSDT`)
    l2_d = l2_snapshot if isinstance(l2_snapshot, dict) else {}
    l2_opposing_wall = False
    l2_status = "OFFLINE_NEUTRAL"
    if l2_d.get("available"):
        obi25 = _safe_float(l2_d.get("obi_25_pct"), 0.0)
        m_shift = _safe_float(l2_d.get("micro_shift_bps"), 0.0)
        if is_buy:
            if obi25 >= 16.0 and m_shift >= -0.05:
                pillars.append("L2_WHALE_BID_SUPPORT")
                l2_status = f"CONFIRMED_BUY (OBI25 {obi25:+.1f}%)"
            elif obi25 <= -32.0 and m_shift <= -0.20:
                l2_opposing_wall = True
                l2_status = f"OPPOSING_ASK_WALL (OBI25 {obi25:+.1f}%)"
            else:
                l2_status = f"NEUTRAL_L2 (OBI25 {obi25:+.1f}%)"
        else:
            if obi25 <= -16.0 and m_shift <= 0.05:
                pillars.append("L2_WHALE_ASK_SUPPLY")
                l2_status = f"CONFIRMED_SELL (OBI25 {obi25:+.1f}%)"
            elif obi25 >= 32.0 and m_shift >= 0.20:
                l2_opposing_wall = True
                l2_status = f"OPPOSING_BID_WALL (OBI25 {obi25:+.1f}%)"
            else:
                l2_status = f"NEUTRAL_L2 (OBI25 {obi25:+.1f}%)"

    # Decisión de Escalón de Riesgo (sin sobreajuste: 1.00x cap en Confluencia Tier-S vs 0.64x defensivo en Tier-A)
    is_tier_s = (engine_source == "HFT_8020") or (len(pillars) >= 2) or (engine_source == "MACRO_8030" and "DXY_15M_ALIGNED" in pillars and major_6h_or_htf)
    if is_tier_s:
        tier = "TIER_S_CONFLUENCE"
        alloc = cap
        priority_rank = 1
    else:
        tier = "TIER_A_SINGLE"
        alloc = max(0.45 if cap >= 0.45 else cap, round(cap * 0.64, 2))
        priority_rank = 2

    if l2_opposing_wall:
        tier = f"{tier}_L2_TRIMMED"
        alloc = max(0.40 if cap >= 0.40 else cap, round(alloc * 0.62, 2))
        priority_rank = 3

    alloc = round(min(2.0, min(cap, alloc)), 2)
    return {
        "allocated_risk_pct": alloc,
        "max_cap_pct": cap,
        "tier": tier,
        "pillars": pillars,
        "pillar_count": len(pillars),
        "l2_opposing_wall": l2_opposing_wall,
        "l2_status": l2_status,
        "priority_rank": priority_rank,
    }

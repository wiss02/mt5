"""
Coordinador Estratégico CFD "Adelante del Precio" comandado por `Claude Opus 5.5 (High)`
(`claude-opus-5-5-high` vía `agy.exe`, con cadena automática de respaldo a Gemini 4 según Regla #7 de AGENTS.md).

Conecta la inteligencia profunda de `Claude Opus 5.5 (High)` con TODOS los motores CFD de MT5
(`8000` Multi-Activo, `8020` HFT Killzone Oro, `8030` Macro DXY Sniper Oro y `8040` v4+ Quantum Math Pro Oro)
SIN añadir ni 1 milisegundo de latencia al lazo de ejecución:

1. Corre en un hilo asíncrono en segundo plano (`audit_cooldown_sec = 180s`, 0 gasto en mercado quieto).
2. Audita el expediente combinado CFD (`Estructura M5/M15/H1/H4` + `Cajas 4H/6H` + `Dólar DXY 15m` + `Ballenas Nivel 2 XAUTUSDT`)
   y publica directivas pre-aprobadas en `data/cfd_opus_directive.json` (`vigencia = 15 min`).
3. Otorga a `Claude Opus 5.5 (High)` poder real en vivo sobre CFD:
   - **VETO Direccional (`veto_buy` / `veto_sell`)** cuando detecta trampa estructural o vacío pre-noticia.
   - **Multiplicador de Convicción (`0.60x` defensivo en transición -> `1.00x` convicción total `<= 2.0%`)**
     integrado siempre dentro de la Doble Cerradura determinista Python (`RiskCalculator` <= 2.0%).
"""

from __future__ import annotations

import json
import math
import os
from datetime import datetime
from pathlib import Path
import threading
import time
from typing import Any, Dict, Optional

from src.core.agy_bridge import _extract_json_object, get_agy_bridge

ROOT = Path(__file__).resolve().parents[2]
CFD_OPUS_DIRECTIVE_FILE = ROOT / "data" / "cfd_opus_directive.json"


def _canon_cfd_symbol(symbol: str) -> str:
    s = (symbol or "XAUUSD").strip().upper()
    if s.startswith("XAU") or "GOLD" in s:
        return "XAUUSD"
    if any(k in s for k in ("USO", "OIL", "WTI", "XTI")):
        return "USOIL"
    for fx in ("EURUSD", "GBPUSD", "USDJPY", "NAS100", "USTEC"):
        if s.startswith(fx):
            return fx
    return s.split(".", 1)[0]


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        f = float(val)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


class CFDOpusHighCoordinator:
    """Coordinador asíncrono `Claude Opus 5.5 (High)` compartido por todos los motores CFD de MT5."""

    def __init__(
        self,
        directive_file: Path = CFD_OPUS_DIRECTIVE_FILE,
        directive_ttl_sec: int = 900,
        audit_cooldown_sec: int = 180,
        bridge: Any = None,
    ):
        self.directive_file = Path(directive_file)
        self.directive_ttl_sec = max(120, int(directive_ttl_sec))
        self.audit_cooldown_sec = max(60, int(audit_cooldown_sec))
        self._bridge = bridge
        self._lock = threading.RLock()
        self._in_flight: set[str] = set()
        self._last_audit_epoch: Dict[str, float] = {}
        self._directives: Dict[str, Dict[str, Any]] = {}
        self._load_disk()

    @property
    def bridge(self):
        if self._bridge is None:
            self._bridge = get_agy_bridge()
        return self._bridge

    def _load_disk(self) -> None:
        try:
            if self.directive_file.exists():
                raw = json.loads(self.directive_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get("directives"), dict):
                    self._directives = dict(raw["directives"])
        except Exception:
            pass

    def _save_disk(self) -> None:
        try:
            self.directive_file.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "directives": self._directives,
            }
            tmp = self.directive_file.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.directive_file)
        except Exception:
            pass

    def get_active_directive(self, symbol: str = "XAUUSD") -> Optional[Dict[str, Any]]:
        """Lectura de 0.0 ms de la directiva vigente de `Claude Opus 5.5 (High)` para `symbol`."""
        canon = _canon_cfd_symbol(symbol)
        now = time.time()
        with self._lock:
            self._load_disk()
            card = self._directives.get(canon)
            if not isinstance(card, dict):
                return None
            if _safe_float(card.get("expires_epoch"), 0.0) <= now:
                return None
            out = dict(card)
            out["remaining_sec"] = max(0, int(_safe_float(card.get("expires_epoch"), 0.0) - now))
            return out

    def evaluate_signal_with_opus_directive(
        self,
        *,
        symbol: str,
        action: str,
        base_risk_pct: float,
        max_cap_pct: float = 2.0,
        directive: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Aplica en 0.0 ms el juicio vigente de `Claude Opus 5.5 (High)` sobre una señal CFD candidata:
        - Si Opus High emitió VETO explícito en esa dirección (`veto_buy` / `veto_sell` con confianza >= 84), bloquea.
        - Si Opus High confirmó la dirección (`confidence >= 85`), autoriza hasta el 100% del presupuesto (`<= 2.0%`).
        - Si Opus High marcó régimen `DEFENSIVE_CHOP`, reduce el riesgo por `0.65x`.
        - Si no hay directiva activa (ej. backtest histórico offline), opera en modo neutro (`1.0x`) sin bloquear.
        """
        act = (action or "").upper()
        is_buy = act == "BUY"
        cap = min(2.0, max(0.25, float(max_cap_pct or 2.0)))
        base = min(cap, max(0.25, float(base_risk_pct or cap)))
        card = directive if isinstance(directive, dict) else self.get_active_directive(symbol)

        if not card:
            return {
                "active": False,
                "vetoed": False,
                "adjusted_risk_pct": round(base, 2),
                "model_label": "Sin directiva CLI activa (Modo Cuántico Autónomo)",
                "reason_es": "",
            }

        conf = int(card.get("confidence", 0) or 0)
        veto_b = bool(card.get("veto_buy")) or (_canon_cfd_symbol(symbol) == "USOIL")
        veto_s = bool(card.get("veto_sell"))
        regime_tag = str(card.get("regime_mode") or "NORMAL").upper()
        bias = str(card.get("bias") or "NEUTRAL").upper()
        model_lbl = str(card.get("model_label") or "Claude Opus 5.5 (High)")
        note = str(card.get("reasoning_es") or "Directiva estratégica CFD activa.")

        if is_buy and veto_b and conf >= 84:
            return {
                "active": True,
                "vetoed": True,
                "adjusted_risk_pct": 0.0,
                "model_label": model_lbl,
                "reason_es": f"VETO [{model_lbl} · {conf}%]: {note}",
            }
        if (not is_buy) and veto_s and conf >= 84:
            return {
                "active": True,
                "vetoed": True,
                "adjusted_risk_pct": 0.0,
                "model_label": model_lbl,
                "reason_es": f"VETO [{model_lbl} · {conf}%]: {note}",
            }

        mult = _safe_float(card.get("risk_multiplier"), 1.0)
        mult = max(0.55, min(1.15, mult))
        if regime_tag == "DEFENSIVE_CHOP":
            adj = max(0.45 if cap >= 0.45 else cap, round(base * min(mult, 0.65), 2))
        elif ((is_buy and bias == "BULLISH") or ((not is_buy) and bias == "BEARISH")) and conf >= 85:
            adj = round(min(cap, max(base, cap * min(1.0, mult))), 2)
        else:
            adj = round(min(cap, base * min(1.0, mult)), 2)

        return {
            "active": True,
            "vetoed": False,
            "adjusted_risk_pct": round(min(2.0, min(cap, adj)), 2),
            "model_label": model_lbl,
            "confidence": conf,
            "bias": bias,
            "reason_es": f"[{model_lbl} · {conf}%]: {note}",
        }

    def maybe_enqueue_regime_audit(
        self,
        *,
        symbol: str,
        liq: Dict[str, Any],
        dxy_context: Optional[Dict[str, Any]] = None,
        l2_snapshot: Optional[Dict[str, Any]] = None,
        account_mode: str = "REAL",
    ) -> bool:
        """
        Dispara en segundo plano (0ms bloqueo) una coordinación estratégica de `Claude Opus 5.5 (High)`
        únicamente cuando el activo se acerca a extremos estructurales (`4H / 6H`) o cambia la tendencia,
        respetando `audit_cooldown_sec` para cuidar la cuota de tokens.
        """
        canon = _canon_cfd_symbol(symbol)
        if not isinstance(liq, dict) or not liq.get("success"):
            return False

        # Solo auditar cuando estamos cerca de zona de decisión (extremos de rango o ADX activo)
        rpos = _safe_float(liq.get("range_pos_pct"), 50.0)
        adx15 = _safe_float(liq.get("adx_m15_closed"), _safe_float(liq.get("eff_adx"), 18.0))
        near_action_zone = (rpos <= 32.0) or (rpos >= 68.0) or (adx15 >= 22.0)
        if not near_action_zone:
            return False

        now = time.time()
        with self._lock:
            if canon in self._in_flight:
                return False
            last_t = self._last_audit_epoch.get(canon, 0.0)
            if (now - last_t) < self.audit_cooldown_sec:
                return False
            existing = self._directives.get(canon)
            if isinstance(existing, dict) and (_safe_float(existing.get("expires_epoch"), 0.0) - now) > 420.0:
                return False
            if not self.bridge.is_available():
                return False
            self._in_flight.add(canon)
            self._last_audit_epoch[canon] = now

        compact_dossier = {
            "symbol": canon,
            "account_mode": account_mode,
            "price": liq.get("current_price"),
            "h4_bias": liq.get("h4_closed_bias") or liq.get("h4_bias"),
            "h4_ema50_slope": liq.get("h4_ema50_slope"),
            "h1_strong_bull": liq.get("h1_strong_bull"),
            "h1_strong_bear": liq.get("h1_strong_bear"),
            "adx_m15": adx15,
            "er_m15": liq.get("kaufman_er_m15"),
            "range_pos_6h_pct": rpos,
            "box_4h": [liq.get("m5_lo_48"), liq.get("m5_hi_48")],
            "box_6h": [liq.get("m5_lo_72"), liq.get("m5_hi_72")],
            "atr_m5": liq.get("m5_atr_closed") or liq.get("atr_m5"),
            "dxy": dxy_context or {},
            "gold_l2": {
                "available": (l2_snapshot or {}).get("available", False),
                "obi_25_pct": (l2_snapshot or {}).get("obi_25_pct"),
                "book_bias": (l2_snapshot or {}).get("book_bias"),
            },
        }

        def _worker() -> None:
            try:
                oil_rule = " USOIL es ESTRICTAMENTE SOLO VENTA (veto_buy=true obligatorio)." if canon == "USOIL" else ""
                prompt = (
                    f"COORDINADOR ESTRATÉGICO CFD (Claude Opus 5.5 High) para {canon} en cuenta {account_mode}.{oil_rule}\n"
                    f"Evalúa estructura H4/H1/M15, cajas 4H/6H, DXY 15m y Libro Nivel 2:\n"
                    f"{json.dumps(compact_dossier, ensure_ascii=False)}\n"
                    f"Marca veto_buy=true si comprar ahora va contra desplome H4 o |DXY_Z15|>1.5 alcista o techo 6h (>78%). "
                    f"Marca veto_sell=true si vender va contra rally H4 o |DXY_Z15|>1.5 bajista o piso 6h (<22%, <45% en USOIL).\n"
                    f"Responde SOLO JSON breve (<90 palabras): "
                    '{"bias":"BULLISH|BEARISH|TWO_WAY","regime_mode":"TREND|RANGE_TRAP|DEFENSIVE_CHOP",'
                    '"veto_buy":false,"veto_sell":false,"confidence":88,"risk_multiplier":1.0,'
                    '"reasoning_es":"1 frase ejecutiva en español con niveles"}'
                )
                res = self.bridge.invoke_with_fallback(
                    role_key="cfd_coordinator",
                    prompt=prompt,
                    busy_label=f"{canon} (Coordinador Opus High)",
                    timeout_sec=110,
                )
                if not res.get("success"):
                    return
                parsed = _extract_json_object(res.get("text", "")) or {}
                if not parsed:
                    return
                now_fin = time.time()
                card = {
                    "symbol": canon,
                    "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "expires_epoch": round(now_fin + self.directive_ttl_sec, 1),
                    "bias": str(parsed.get("bias") or "TWO_WAY").upper(),
                    "regime_mode": str(parsed.get("regime_mode") or "NORMAL").upper(),
                    "veto_buy": True if canon == "USOIL" else bool(parsed.get("veto_buy")),
                    "veto_sell": bool(parsed.get("veto_sell")),
                    "confidence": max(0, min(100, int(parsed.get("confidence", 80) or 80))),
                    "risk_multiplier": max(0.55, min(1.05, _safe_float(parsed.get("risk_multiplier"), 1.0))),
                    "reasoning_es": str(parsed.get("reasoning_es") or "Directiva estratégica CFD actualizada.")[:280],
                    "model_label": str(res.get("model_label") or "Claude Opus 5.5 (High)"),
                    "used_fallback": bool(res.get("used_fallback")),
                }
                with self._lock:
                    self._directives[canon] = card
                    self._save_disk()
            finally:
                with self._lock:
                    self._in_flight.discard(canon)

        threading.Thread(target=_worker, name=f"cfd-opus-high-{canon.lower()}", daemon=True).start()
        return True


_SHARED_CFD_OPUS_COORDINATOR: Optional[CFDOpusHighCoordinator] = None


def get_cfd_opus_coordinator() -> CFDOpusHighCoordinator:
    global _SHARED_CFD_OPUS_COORDINATOR
    if _SHARED_CFD_OPUS_COORDINATOR is None:
        _SHARED_CFD_OPUS_COORDINATOR = CFDOpusHighCoordinator()
    return _SHARED_CFD_OPUS_COORDINATOR

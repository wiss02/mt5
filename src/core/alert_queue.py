"""
Cola Inteligente de Gatillos por Evento (`data/alert_queue.json`).
Permite que la Capa 0 (Python local, 0 tokens) despierte a los subagentes reales
de Antigravity SOLO cuando existe un motivo real de mercado:
- Setup de alta convicción (Score >= 75 + señal BUY/SELL)
- Cambio de régimen de mercado (ej. de Rango a Expansión Volátil)
- Cierre de una operación real en MT5 (dispara post-mortem de QuantCoach)
Incluye enfriamiento por activo (15 min por defecto) para nunca desperdiciar cuota.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.core.ai_profiles import load_profile_config
from src.core.market_heatmap import detect_market_session

ROOT = Path(__file__).resolve().parents[2]
ALERT_QUEUE_FILE = ROOT / "data" / "alert_queue.json"


class AlertQueueManager:
    def __init__(self, path: Path = ALERT_QUEUE_FILE):
        self.path = Path(path)
        self._last_trigger_by_symbol: Dict[str, datetime] = {}
        self._last_regime_by_symbol: Dict[str, str] = {}

    def load_queue(self) -> List[Dict[str, Any]]:
        try:
            if self.path.exists():
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return data
        except Exception:
            pass
        return []

    def save_queue(self, items: List[Dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(items[-40:], indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)

    def push_alert(
        self,
        alert_type: str,
        symbol: str,
        reason: str,
        priority: str = "HIGH",
        payload: Optional[Dict[str, Any]] = None,
        bypass_cooldown: bool = False,
    ) -> Optional[Dict[str, Any]]:
        cfg = load_profile_config()
        now = datetime.now()
        cooldown_min = int(cfg.get("alert_cooldown_minutes", 15))
        key = f"{alert_type}:{symbol.upper()}"

        if not bypass_cooldown and key in self._last_trigger_by_symbol:
            if (now - self._last_trigger_by_symbol[key]) < timedelta(minutes=cooldown_min):
                return None

        # Respetar filtro horario si el usuario eligió Londres/NY + BTC 24h
        if alert_type == "ENTRY_SETUP" and cfg.get("session_mode") == "london_ny_btc24":
            is_crypto = "BTC" in symbol.upper() or "ETH" in symbol.upper()
            session = detect_market_session()
            if not is_crypto and not session.get("is_prime_fx_gold", True):
                return None

        self._last_trigger_by_symbol[key] = now
        alert = {
            "id": f"alrt-{int(now.timestamp() * 1000)}-{symbol.upper()}",
            "timestamp": now.strftime("%Y-%m-%d %H:%M:%S"),
            "type": alert_type,  # 'ENTRY_SETUP' | 'REGIME_SHIFT' | 'POST_MORTEM'
            "symbol": symbol.upper(),
            "priority": priority,
            "status": "PENDING",
            "profile_id": cfg.get("active_profile", "francotirador"),
            "reason": reason,
            "payload": payload or {},
        }
        items = self.load_queue()
        items.append(alert)
        self.save_queue(items)
        return alert

    def evaluate_scan_for_triggers(
        self,
        scanned_markets: List[Dict[str, Any]],
        heatmap_assets: Optional[List[Dict[str, Any]]] = None,
        newly_closed_trades: Optional[List[Dict[str, Any]]] = None,
    ) -> List[Dict[str, Any]]:
        created: List[Dict[str, Any]] = []

        # 1. Eventos de cierre de operación → Despertar QuantCoach
        for closed in (newly_closed_trades or []):
            a = self.push_alert(
                alert_type="POST_MORTEM",
                symbol=closed.get("symbol", "XAUUSD"),
                reason=f"Operación #{closed.get('position_id')} cerrada ({closed.get('outcome')}, {closed.get('profit', 0):+.2f} USD). Ejecutar autopsia de QuantCoach.",
                priority="HIGH",
                payload=closed,
                bypass_cooldown=True,
            )
            if a:
                created.append(a)

        # 2. Cambios de régimen de mercado
        for asset in (heatmap_assets or []):
            sym = str(asset.get("symbol", "")).upper()
            reg = str(asset.get("regime", ""))
            if not sym or reg in ("", "SIN_DATOS", "ERROR"):
                continue
            prev_reg = self._last_regime_by_symbol.get(sym)
            self._last_regime_by_symbol[sym] = reg
            if prev_reg and prev_reg != reg:
                a = self.push_alert(
                    alert_type="REGIME_SHIFT",
                    symbol=sym,
                    reason=f"Cambio de régimen detectado en {sym}: {prev_reg} → {reg} ({asset.get('regime_es', '')}).",
                    priority="MEDIUM",
                    payload={"from": prev_reg, "to": reg, "adx": asset.get("adx"), "vol_ratio": asset.get("volatility_ratio")},
                )
                if a:
                    created.append(a)

        # 3. Gatillos de entrada de alta convicción (Score >= 75 + consenso)
        for m in scanned_markets:
            sym = str(m.get("symbol", "")).upper()
            sig = m.get("signal", "HOLD")
            score = int(m.get("score", 0) or 0)
            debate = m.get("debate") or {}
            c_score = int(debate.get("consensus_score", 0) or 0)
            if sig in ("BUY", "SELL") and score >= 75 and c_score >= 75:
                a = self.push_alert(
                    alert_type="ENTRY_SETUP",
                    symbol=sym,
                    reason=f"Gatillo {sig} en {sym} @ {m.get('current_price')} (Score {score}/100, Consenso {c_score}%). Listo para comité multi-modelo.",
                    priority="HIGH",
                    payload={
                        "signal": sig,
                        "score": score,
                        "consensus_score": c_score,
                        "price": m.get("current_price"),
                        "sl": m.get("sl_price"),
                        "tp": m.get("tp_price"),
                    },
                )
                if a:
                    created.append(a)

        return created

    def get_pending_alerts(self) -> List[Dict[str, Any]]:
        return [a for a in self.load_queue() if a.get("status") == "PENDING"]

    def mark_processed(self, alert_id: str, verdict: str = "PROCESSED") -> None:
        items = self.load_queue()
        changed = False
        for item in items:
            if item.get("id") == alert_id:
                item["status"] = verdict
                item["processed_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                changed = True
        if changed:
            self.save_queue(items)

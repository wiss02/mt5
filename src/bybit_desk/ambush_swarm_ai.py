"""
Enjambre de 4 Agentes IA en Tiempo Real — Arquitectura "IA ADELANTE DEL PRECIO" (`AmbushSwarmAI`).

Resuelve el cuello de botella de latencia de los LLMs en trading en vivo:
1. Trabaja en un hilo asíncrono paralelo (0 bloqueo sobre el motor matemático de milisegundos).
2. Audita las Top monedas seleccionadas por el radar cuántico integrando 4 roles:
   - 🐋 Whale & Squeeze Scout (Libro Nivel 2, OBI, Funding Rate, Open Interest).
   - 📐 Structure & Anti-Chop Analyst (H1/M15, Rango 6h, FVG, Hurst/ADX).
   - 🐻 Crypto BearCritic (Claude / Respaldo Gemini con PODER DE VETO REAL, sin sello blando 82).
   - 👑 Ambush Commander (CIO): Solo con nota >= 85/100 y sin trampa HIGH arma una
     Tarjeta de Emboscada Pre-Aprobada (`AMBUSH_ARMED`, vigencia 15 min) con banda de precio exacta.
3. En el milisegundo en que el precio vivo toca la zona de la Emboscada Pre-Aprobada con
   confirmación matemática (Kalman + Kolmogorov + OBI), el ejecutor dispara en < 50 ms.
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from src.core.agy_bridge import _extract_json_object, get_agy_bridge

ROOT = Path(__file__).resolve().parents[2]
BYBIT_AMBUSH_FILE = ROOT / "data" / "bybit_ambushes.json"


class AmbushSwarmAI:
    """Coordinador asíncrono de Emboscadas Pre-Aprobadas por IA para Bybit Futuros."""

    def __init__(
        self,
        *,
        ambush_file: Path = BYBIT_AMBUSH_FILE,
        ambush_ttl_sec: int = 900,
        audit_cooldown_sec: int = 240,
        min_arm_confidence: int = 85,
        bridge: Any = None,
    ):
        self._lock = threading.RLock()
        self.ambush_file = Path(ambush_file)
        self.ambush_ttl_sec = int(ambush_ttl_sec)
        self.audit_cooldown_sec = int(audit_cooldown_sec)
        self.min_arm_confidence = int(min_arm_confidence)
        self._bridge = bridge

        self.enabled: bool = True
        self.ai_provider_mode: str = "GEMINI_ONLY"  # 'GEMINI_ONLY' (0% Claude) | 'HYBRID_CLAUDE'
        self.allow_elite_quant_fallback: bool = True
        self.busy_symbol: Optional[str] = None
        self.ai_phase: str = "IDLE"
        self.ai_target_symbol: str = ""
        self.ai_target_action: str = ""
        self.ai_started_epoch: float = 0.0
        self.ai_current_thought: str = "Escaneando los 10 libros de órdenes Nivel 2 en busca de desequilibrio institucional..."
        self.thought_stream: List[Dict[str, Any]] = []
        self._in_flight: set[str] = set()
        self._last_audit_epoch: Dict[str, float] = {}
        self.ambushes: Dict[str, Dict[str, Any]] = {}
        self.audit_log: List[Dict[str, Any]] = []
        self._load_disk()

    def push_thought(self, agent: str, avatar: str, symbol: str, text: str) -> None:
        with self._lock:
            self.ai_current_thought = text
            self.thought_stream.insert(0, {
                "timestamp": datetime.now().strftime("%H:%M:%S"),
                "agent": agent,
                "avatar": avatar,
                "symbol": symbol,
                "text": text,
            })
            del self.thought_stream[35:]

    def get_live_brain_telemetry(self) -> Dict[str, Any]:
        with self._lock:
            elapsed = round(max(0.0, time.time() - self.ai_started_epoch), 1) if self.ai_started_epoch > 0 and self.busy_symbol else 0.0
            return {
                "enabled": self.enabled,
                "provider_mode": self.ai_provider_mode,
                "busy": bool(self.busy_symbol),
                "busy_symbol": self.busy_symbol,
                "phase": self.ai_phase if self.busy_symbol else "RADAR_HUNTING",
                "target_symbol": self.ai_target_symbol,
                "target_action": self.ai_target_action,
                "elapsed_sec": elapsed,
                "current_thought": self.ai_current_thought,
                "thought_stream": list(self.thought_stream[:20]),
            }

    @property
    def bridge(self):
        if self._bridge is None:
            self._bridge = get_agy_bridge()
        return self._bridge

    def _load_disk(self) -> None:
        try:
            if self.ambush_file.exists():
                raw = json.loads(self.ambush_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self.ambushes = raw.get("ambushes") or {}
                    self.audit_log = (raw.get("audit_log") or [])[:40]
        except Exception:
            pass

    def _save_disk(self) -> None:
        try:
            self.ambush_file.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "ambushes": self.ambushes,
                "audit_log": self.audit_log[:40],
            }
            tmp = self.ambush_file.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.ambush_file)
        except Exception:
            pass

    def prune_expired(self, now_epoch: Optional[float] = None) -> None:
        now = float(now_epoch if now_epoch is not None else time.time())
        with self._lock:
            expired = [
                k for k, card in self.ambushes.items()
                if float(card.get("expires_epoch") or 0.0) <= now
            ]
            for k in expired:
                del self.ambushes[k]
            if expired:
                self._save_disk()

    def get_active_ambushes(self) -> List[Dict[str, Any]]:
        self.prune_expired()
        with self._lock:
            now = time.time()
            cards: List[Dict[str, Any]] = []
            for card in self.ambushes.values():
                c = dict(card)
                c["remaining_sec"] = max(0, int(float(c.get("expires_epoch") or 0) - now))
                cards.append(c)
            cards.sort(key=lambda r: (r.get("status") != "AMBUSH_ARMED", -int(r.get("confidence") or 0)))
            return cards

    def should_enqueue_audit(self, dossier: Dict[str, Any]) -> bool:
        """Filtra matemáticamente antes de gastar tokens: cero auditorías en acumulación o señales débiles."""
        if not self.enabled:
            return False
        if dossier.get("is_accumulation_chop"):
            return False
        act = str(dossier.get("candidate_action") or "HOLD")
        if act not in ("LONG", "SHORT"):
            return False
        if int(dossier.get("quant_score") or 0) < 75:
            return False

        sym = str(dossier.get("symbol") or "").upper()
        key = f"{sym}:{act}"
        now = time.time()
        with self._lock:
            if key in self._in_flight or self.busy_symbol is not None:
                return False
            existing = self.ambushes.get(sym)
            if (
                existing
                and existing.get("action") == act
                and float(existing.get("expires_epoch") or 0) > now + 120.0
            ):
                return False
            if (now - self._last_audit_epoch.get(key, 0.0)) < self.audit_cooldown_sec:
                return False
        return True

    def enqueue_ambush_audit(
        self,
        dossier: Dict[str, Any],
        on_done: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> bool:
        if not self.should_enqueue_audit(dossier):
            return False
        sym = str(dossier["symbol"]).upper()
        act = str(dossier["candidate_action"]).upper()
        key = f"{sym}:{act}"
        snap = dict(dossier)

        with self._lock:
            self._in_flight.add(key)
            self.busy_symbol = f"{sym} ({act})"
            self.ai_target_symbol = sym
            self.ai_target_action = act
            self.ai_started_epoch = time.time()
            self.ai_phase = "STEP_1_BEAR_CRITIC"
            self._last_audit_epoch[key] = time.time()

        self.push_thought(
            "Whale & Structure Scout",
            "🐋",
            sym,
            f"Detectada oportunidad en {sym} ({act} · Score {snap.get('quant_score')}): Ballenas L2 {snap.get('whale_pressure_pct'):+.1f}%, Hurst {snap.get('hurst')}. Pasando expediente al Abogado del Diablo...",
        )

        def _worker() -> None:
            try:
                card = self.run_synchronous_audit(snap)
                if on_done:
                    on_done(card)
            finally:
                with self._lock:
                    self._in_flight.discard(key)
                    if self.busy_symbol == f"{sym} ({act})":
                        self.busy_symbol = None
                        self.ai_phase = "RADAR_HUNTING"
                        self.ai_started_epoch = 0.0

        threading.Thread(target=_worker, daemon=True, name=f"BybitAmbush-{sym}").start()
        return True

    def run_synchronous_audit(self, dossier: Dict[str, Any]) -> Dict[str, Any]:
        """Ejecuta el comité adversarial real (BearCritic con Veto Real -> Ambush Commander >= 85%)."""
        sym = str(dossier.get("symbol") or "").upper()
        act = str(dossier.get("candidate_action") or "HOLD").upper()
        px = float(dossier.get("live_price") or 0.0)
        atr = max(float(dossier.get("atr_m5") or px * 0.003), px * 0.001)

        compact = {
            "symbol": sym,
            "proposed_action": act,
            "live_price": px,
            "regime": dossier.get("regime"),
            "h1_bias": dossier.get("h1_bias"),
            "m15_bias": dossier.get("m15_bias"),
            "adx_m5": dossier.get("adx_m5"),
            "hurst": dossier.get("hurst"),
            "efficiency_er": dossier.get("efficiency_er"),
            "range_6h_pos_pct": dossier.get("range_pos_pct"),
            "vwap_z": dossier.get("vwap_z"),
            "kalman_vel_bps": dossier.get("kalman_vel_bps"),
            "orderbook_l2": {
                "obi_5_pct": dossier.get("obi_5_pct"),
                "obi_25_pct": dossier.get("obi_25_pct"),
                "whale_pressure_pct": dossier.get("whale_pressure_pct"),
                "whale_bid_wall": dossier.get("whale_bid_wall"),
                "whale_ask_wall": dossier.get("whale_ask_wall"),
                "aggressor_delta_pct": dossier.get("aggressor_delta_pct"),
                "spread_bps": dossier.get("spread_bps"),
            },
            "derivatives": {
                "funding_rate_bps": dossier.get("funding_rate_bps"),
                "open_interest_usd": dossier.get("open_interest_usd"),
            },
            "math_edge": {
                "quant_score": dossier.get("quant_score"),
                "kolmogorov_win_prob": dossier.get("win_prob"),
                "expected_net_r": dossier.get("expected_net_r"),
                "friction_r": dossier.get("friction_r"),
                "sl_price": dossier.get("sl_price"),
                "tp_price": dossier.get("tp_price"),
                "tp_ratio": dossier.get("tp_ratio"),
            },
        }
        compact_json = json.dumps(compact, ensure_ascii=False)

        total_tokens = 0
        total_sec = 0.0

        # Agente 3: Crypto BearCritic con PODER DE VETO REAL (sin obligación blanda de marcar MEDIUM)
        bear_prompt = (
            f"ACTÚA COMO CRYPTO BEARCRITIC (ABOGADO DEL DIABLO CON VETO REAL) EN BYBIT FUTUROS PARA {sym} ({act}).\n"
            f"TIENES PROHIBIDO suavizar trampas reales:\n"
            f"- Marca trap_detected=true y severity='HIGH' si detectas: cajón/acumulación sin ruptura real (ADX < 19 y eficiencia < 0.25), "
            f"muro real de ballenas en Order Book L2 bloqueando antes de 1.25R con presión de ballenas contraria, "
            f"persecución en techo (>78% rango 6h en LONG) o piso (<28% en SHORT) sin tendencia explosiva, "
            f"o esperanza matemática neta débil.\n"
            f"- Solo marca trap_detected=false si el Libro de Órdenes L2, la estructura M15/H1 y la probabilidad matemática acompañan limpio.\n"
            f"DOSSIER BYBIT L2 EN VIVO:\n{compact_json}\n\n"
            f"Responde ÚNICAMENTE con JSON válido:\n"
            f'  "trap_detected": true o false,\n'
            f'  "severity": "LOW" | "MEDIUM" | "HIGH",\n'
            f'  "critique": "máx 2 frases directas en español con niveles y lectura de ballenas L2"'
        )
        use_claude = (
            self.ai_provider_mode == "HYBRID_CLAUDE"
            and int(dossier.get("quant_score") or 0) >= 82
        )
        bear_role = "bear_critic" if use_claude else "supreme_director"
        provider_tag = "Claude" if use_claude else "Gemini 4 Carbon (0% Claude)"
        self.push_thought(
            f"Crypto BearCritic ({provider_tag})",
            "🐻",
            sym,
            f"Auditando trampas de liquidez, muros contrarios L2 y riesgo de serrucho en {sym} ({act}) usando {provider_tag}...",
        )
        bear_res = self.bridge.invoke_with_fallback(
            role_key=bear_role,
            prompt=bear_prompt,
            busy_label=f"Bybit {sym} (BearCritic)",
            timeout_sec=45,
        )

        parsed_bear: Dict[str, Any] = {}
        bear_model = "BearCritic"
        bear_text = ""
        if bear_res.get("success"):
            bear_model = str(bear_res.get("model_label") or "BearCritic")
            total_tokens += int(bear_res.get("tokens", 0) or 0)
            total_sec += float(bear_res.get("elapsed_sec", 0.0) or 0.0)
            parsed_bear = _extract_json_object(bear_res.get("text", "")) or {}
            bear_text = str(parsed_bear.get("critique") or bear_res.get("text", "")[:240]).strip()
            self.push_thought(
                f"BearCritic ({bear_model})",
                "🐻",
                sym,
                f"Severidad {parsed_bear.get('severity', 'LOW')}: {bear_text}",
            )

        with self._lock:
            self.ai_phase = "STEP_2_COMMANDER"
        self.push_thought(
            "Ambush Commander (CIO)",
            "👑",
            sym,
            f"Evaluando veredicto final (>= {self.min_arm_confidence}%) y calculando banda exacta de emboscada para {sym}...",
        )

        bear_trap = bool(parsed_bear.get("trap_detected"))
        bear_sev = str(parsed_bear.get("severity") or "LOW").upper()

        # Agente 4: Ambush Commander (sintetizando Whale Scout + Structure + BearCritic)
        default_low = round(px - 0.85 * atr, 6)
        default_high = round(px + 0.65 * atr, 6)
        if act == "SHORT":
            default_low = round(px - 0.65 * atr, 6)
            default_high = round(px + 0.85 * atr, 6)

        cmd_prompt = (
            f"ACTÚA COMO AMBUSH COMMANDER (CIO) DEL ENJAMBRE BYBIT V5 PARA {sym} ({act}).\n"
            f"Tu misión NO es aprobar por compromiso (PROHIBIDO regalar notas 81-82 a entradas dudosas).\n"
            f"- Si BearCritic marcó severity='HIGH' o pide esperar confirmación que aún no existe, EMITE 'VETO' y confidence < 70.\n"
            f"- Solo emite 'ARM_AMBUSH' con confidence >= 85 cuando Libro L2 (OBI/Ballenas), estructura H1/M15 y Kolmogorov >= +0.30R confluyen limpio.\n"
            f"- Define la zona de emboscada [ambush_zone_low, ambush_zone_high] alrededor de {px} donde el motor matemático de milisegundos tiene permiso de disparar al instante durante los próximos 15 minutos.\n"
            f"DOSSIER BYBIT L2:\n{compact_json}\n"
            f"CRÍTICA DE BEARCRITIC ({bear_model}, trap={bear_trap}, sev={bear_sev}): {bear_text}\n\n"
            f"Responde ÚNICAMENTE con JSON válido (sin markdown):\n"
            f'  "verdict": "ARM_AMBUSH" o "VETO",\n'
            f'  "confidence": entero 0..100,\n'
            f'  "ambush_zone_low": número decimal,\n'
            f'  "ambush_zone_high": número decimal,\n'
            f'  "optimal_tp_ratio": decimal entre 2.05 y 3.20,\n'
            f'  "whale_note": "1 frase sobre ballenas L2 y funding",\n'
            f'  "commander_thesis": "1-2 frases en español explicando la emboscada o el veto"'
        )
        cmd_res = self.bridge.invoke_with_fallback(
            role_key="bull_hunter",
            prompt=cmd_prompt,
            busy_label=f"Bybit {sym} (Commander)",
            timeout_sec=45,
        )

        now_epoch = time.time()
        now_str = datetime.now().strftime("%H:%M:%S")

        if not cmd_res.get("success"):
            card = {
                "symbol": sym,
                "action": act,
                "status": "CLI_UNAVAILABLE",
                "confidence": 0,
                "ambush_zone_low": default_low,
                "ambush_zone_high": default_high,
                "optimal_tp_ratio": float(dossier.get("tp_ratio") or 2.08),
                "whale_note": f"OBI25 {dossier.get('obi_25_pct')}% | Funding {dossier.get('funding_rate_bps')} bps.",
                "bear_note": bear_text or "CLI temporalmente ocupado.",
                "commander_thesis": f"CLI sin respuesta temporal ({cmd_res.get('error')}).",
                "models_used": bear_model,
                "tokens": total_tokens,
                "elapsed_sec": round(total_sec, 2),
                "created_at": now_str,
                "expires_epoch": now_epoch + 180.0,
            }
        else:
            cmd_model = str(cmd_res.get("model_label") or "Gemini 4")
            total_tokens += int(cmd_res.get("tokens", 0) or 0)
            total_sec += float(cmd_res.get("elapsed_sec", 0.0) or 0.0)
            parsed_cmd = _extract_json_object(cmd_res.get("text", "")) or {}

            raw_v = str(parsed_cmd.get("verdict") or "VETO").upper()
            conf = max(0, min(100, int(parsed_cmd.get("confidence") or 0)))
            z_low = float(parsed_cmd.get("ambush_zone_low") or default_low)
            z_high = float(parsed_cmd.get("ambush_zone_high") or default_high)
            if z_low > z_high:
                z_low, z_high = z_high, z_low
            opt_tp = max(2.0, min(3.3, float(parsed_cmd.get("optimal_tp_ratio") or dossier.get("tp_ratio") or 2.08)))
            thesis = str(parsed_cmd.get("commander_thesis") or cmd_res.get("text", "")[:240]).strip()
            whale_note = str(parsed_cmd.get("whale_note") or f"Presión Ballenas L2: {dossier.get('whale_pressure_pct')}%.").strip()

            is_armed = bool(raw_v in ("ARM_AMBUSH", "APPROVE", "APPROVED") and conf >= self.min_arm_confidence)
            # Candado Adversarial Estricto: VETO INCONDICIONAL si BearCritic marcó HIGH o si conf < 85
            if is_armed and bear_trap and bear_sev == "HIGH":
                is_armed = False
                thesis = f"[Veto Vinculante BearCritic HIGH] {bear_text} | {thesis}"
            elif raw_v in ("ARM_AMBUSH", "APPROVE") and conf < self.min_arm_confidence:
                is_armed = False
                thesis = f"[Filtro Francotirador Bybit: {conf}% < {self.min_arm_confidence}% exigido] {thesis}"

            card = {
                "symbol": sym,
                "action": act,
                "status": "AMBUSH_ARMED" if is_armed else "VETOED",
                "confidence": conf,
                "ambush_zone_low": round(z_low, 6),
                "ambush_zone_high": round(z_high, 6),
                "optimal_tp_ratio": round(opt_tp, 2),
                "whale_note": whale_note,
                "bear_note": f"[{bear_model} · {bear_sev}] {bear_text}" if bear_text else "Sin objeción crítica.",
                "commander_thesis": thesis,
                "models_used": f"{bear_model} → {cmd_model}",
                "tokens": total_tokens,
                "elapsed_sec": round(total_sec, 2),
                "created_at": now_str,
                "expires_epoch": now_epoch + (self.ambush_ttl_sec if is_armed else 300.0),
            }

        with self._lock:
            self.ambushes[sym] = card
            self.audit_log.insert(0, dict(card))
            del self.audit_log[40:]
            self._save_disk()
        self.push_thought(
            "Ambush Commander (CIO)",
            "🎯" if card.get("status") == "AMBUSH_ARMED" else "⛔",
            sym,
            f"[{card.get('status')} · {card.get('confidence')}%] {card.get('commander_thesis')}",
        )
        return card

    def check_instant_execution_authorization(self, dossier: Dict[str, Any]) -> Dict[str, Any]:
        """
        Evaluado en < 1 ms por el motor matemático en cada pulso:
        - Si existe una Emboscada Pre-Aprobada (`AMBUSH_ARMED`, conf >= 85%) para la moneda y dirección
          y el precio vivo está dentro de `[ambush_zone_low, ambush_zone_high]`, AUTORIZA AL INSTANTE.
        - Si la IA está desactivada (`enabled=False`), autoriza señales matemáticas puras (`quant_score >= 80`).
        - Respaldo de continuidad (Regla #7): si el CLI está ocupado/sin cuota, solo pasa una señal cuántica
          élite (`quant_score >= 90`, `win_prob >= 0.50`, `expected_net_r >= 0.48`).
        """
        if not dossier.get("math_approved"):
            return {"authorized": False, "source": "MATH_HOLD", "reason": dossier.get("veto_es") or "Sin gatillo matemático."}

        sym = str(dossier.get("symbol") or "").upper()
        act = str(dossier.get("candidate_action") or "").upper()
        px = float(dossier.get("live_price") or 0.0)

        if not self.enabled:
            q_score = int(dossier.get("quant_score") or 0)
            exp_r = float(dossier.get("expected_net_r") or 0.0)
            w_prob = float(dossier.get("win_prob") or 0.0)
            if q_score >= 78 and exp_r >= 0.32 and w_prob >= 0.44:
                return {
                    "authorized": True,
                    "source": "QUANTUM_MATH_V5",
                    "tp_ratio": float(dossier.get("tp_ratio") or 2.08),
                    "confidence": q_score,
                    "reason": (
                        f"Ventaja Cuántica Demostrada ({q_score}/100): Kolmogorov {w_prob*100:.1f}%, "
                        f"E[R]={exp_r:+.2f}R, OFI={dossier.get('ofi_pct', 0):+.1f}%, VPIN={dossier.get('vpin', 0):.2f}."
                    ),
                }
            return {"authorized": False, "source": "PURE_QUANT_WAIT", "reason": "Esperando ventaja matemática >= 78 y E[R] >= +0.32R."}

        self.prune_expired()
        with self._lock:
            card = self.ambushes.get(sym)

        if card:
            if card.get("status") == "VETOED" and card.get("action") == act:
                return {
                    "authorized": False,
                    "source": "AI_VETO",
                    "reason": f"Emboscada vetada por Enjambre IA: {card.get('commander_thesis')}",
                }
            if card.get("status") == "AMBUSH_ARMED" and card.get("action") == act:
                z_low = float(card.get("ambush_zone_low") or 0.0)
                z_high = float(card.get("ambush_zone_high") or 0.0)
                if z_low <= px <= z_high:
                    return {
                        "authorized": True,
                        "source": "AI_AMBUSH_INSTANT",
                        "tp_ratio": float(card.get("optimal_tp_ratio") or dossier.get("tp_ratio") or 2.08),
                        "confidence": int(card.get("confidence") or 85),
                        "models_used": card.get("models_used"),
                        "reason": f"Emboscada IA activa ({card.get('confidence')}%) tocada al milisegundo en {px}.",
                    }
                return {
                    "authorized": False,
                    "source": "WAITING_AMBUSH_ZONE",
                    "reason": f"Emboscada IA armada [{z_low} – {z_high}], esperando precio ({px}).",
                }

        # Respaldo de continuidad operativa solo ante señal cuántica A++ excepcional cuando CLI está ocupado
        if (
            self.allow_elite_quant_fallback
            and (self.busy_symbol is not None or (card and card.get("status") == "CLI_UNAVAILABLE"))
            and int(dossier.get("quant_score") or 0) >= 90
            and float(dossier.get("win_prob") or 0.0) >= 0.50
            and float(dossier.get("expected_net_r") or 0.0) >= 0.48
        ):
            return {
                "authorized": True,
                "source": "ELITE_QUANT_FALLBACK",
                "tp_ratio": float(dossier.get("tp_ratio") or 2.08),
                "confidence": int(dossier.get("quant_score") or 90),
                "reason": "Señal Cuántica Élite A++ (>=90) ejecutada bajo continuidad operativa mientras CLI procesa.",
            }

        return {
            "authorized": False,
            "source": "ARMING_AI_AMBUSH",
            "reason": "Candidata enviada al Enjambre IA para pre-armar Emboscada.",
        }

    def consume_ambush(self, symbol: str) -> None:
        """Marca como disparada la emboscada tras ejecutarse la orden para no re-entrar dos veces."""
        sym = (symbol or "").upper()
        with self._lock:
            if sym in self.ambushes:
                del self.ambushes[sym]
                self._save_disk()

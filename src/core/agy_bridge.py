"""
Puente Real de Antigravity CLI (`agy.exe`) para la Mesa Cuantitativa Nexus.

Conecta el servidor Python de Nexus (`src/web/app.py`) con los modelos reales de tu cuenta
Google AI Pro (`Gemini 4 Neon`, `Gemini 4 Argon`, `Gemini 3.8 Flash`, `Claude Opus 5.5`,
`Claude Sonnet 5.5`) sin requerir API Keys externas y sin abrir ventanas de consola.

Diseño por Eventos (0 gasto cuando el mercado está quieto):
1. `audit_trade_trigger`: Solo se ejecuta cuando el motor cuantitativo detecta un gatillo real
   (con enfriamiento por símbolo/dirección). Soporta comité adversarial real BearCritic -> Director.
2. `chat_as_director`: Responde consultas reales del operador en la Sala de Mando Web.
3. `analyze_closed_trade_postmortem`: Ejecuta QuantCoach real al cerrarse un trade en MT5.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from src.core.ai_profiles import (
    load_bridge_status,
    load_profile_config,
    mark_anthropic_quota_exhausted,
    mark_model_cooldown,
    resolve_cli_model_chain,
    save_bridge_status,
)

ROOT = Path(__file__).resolve().parents[2]
AUDITS_FILE = ROOT / "data" / "cli_audits.json"
DEFAULT_FAST_AGENT = "nexus-fast-auditor"

QUOTA_ERROR_MARKERS = (
    "quota",
    "rate limit",
    "rate_limit",
    "429",
    "exhausted",
    "capacity",
    "overloaded",
    "unavailable",
    "resource_exhausted",
    "credit",
)


def _extract_json_object(raw_text: str) -> Optional[Dict[str, Any]]:
    """Extrae el primer objeto JSON válido desde texto libre o bloques ```json ... ```."""
    if not raw_text:
        return None
    text = raw_text.strip()
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass

    fenced = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    for block in fenced:
        try:
            parsed = json.loads(block)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            continue

    start = text.find("{")
    while start != -1:
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        candidate = text[start : i + 1]
                        try:
                            parsed = json.loads(candidate)
                            if isinstance(parsed, dict):
                                return parsed
                        except Exception:
                            break
        start = text.find("{", start + 1)
    return None


def _is_quota_error(message: str) -> bool:
    low = (message or "").lower()
    return any(tok in low for tok in QUOTA_ERROR_MARKERS)


def _extract_reset_minutes(message: str, default_minutes: int = 90) -> int:
    """Extrae el tiempo real de reinicio reportado por agy.exe (ej. 'Resets in 1h44m' o '58m3s')."""
    low = (message or "").lower()
    m = re.search(r"resets?\s+in\s+(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?", low)
    if m and (m.group(1) or m.group(2)):
        hrs = int(m.group(1) or 0)
        mins = int(m.group(2) or 0)
        total = hrs * 60 + mins + 2
        if total > 0:
            return min(360, max(5, total))
    return default_minutes


def _is_timeout_error(message: str) -> bool:
    low = (message or "").lower()
    return any(tok in low for tok in ("print timeout", "deadline_exceeded", "print_timeout", "tiempo agotado"))


class AgyCLIBridge:
    """Orquestador seguro, no bloqueante y resiliente sobre `agy.exe -p`."""

    TRIGGER_MAX_AGE_SEC = 360

    def __init__(self, audits_path: Path = AUDITS_FILE):
        self.audits_path = audits_path
        self._bg_lock = threading.Lock()
        self._cache_lock = threading.Lock()
        self._radar_pending = set()
        self._radar_queue = {}
        self._radar_reports = {}
        self._radar_worker = False
        self._binary_path: Optional[str] = None
        self._cli_version: Optional[str] = None
        self._in_flight_keys: set[tuple[str, str, str]] = set()
        self._cooldown_map: Dict[tuple[str, str, str], float] = {}
        self._last_dossier_sig: Dict[tuple[str, str, str], tuple[Any, ...]] = {}
        self._verdict_cache: Dict[str | tuple[str, str, str], Dict[str, Any]] = {}
        self._detect_binary()

    def _detect_binary(self) -> Optional[str]:
        candidates = [
            Path.home() / ".gemini" / "bin" / "agy.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "agy" / "bin" / "agy.exe",
        ]
        found: Optional[str] = None
        for cand in candidates:
            try:
                if cand.exists() and cand.is_file():
                    found = str(cand)
                    break
            except OSError:
                continue
        if not found:
            try:
                which = shutil.which("agy")
                if which:
                    found = which
            except OSError:
                found = None

        self._binary_path = found
        if found and not self._cli_version:
            try:
                proc = subprocess.run(
                    [found, "--version"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=6,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    self._cli_version = proc.stdout.strip().splitlines()[0].strip()
            except Exception:
                self._cli_version = None

        try:
            save_bridge_status({
                "cli_available": bool(found),
                "cli_version": self._cli_version,
                "busy": False,
                "busy_symbol": None,
            })
        except Exception:
            pass
        return found

    def is_available(self) -> bool:
        if self._binary_path:
            try:
                if Path(self._binary_path).exists():
                    return True
            except OSError:
                pass
        return bool(self._detect_binary())

    def get_diagnostics(self) -> Dict[str, Any]:
        avail = self.is_available()
        st = load_bridge_status()
        return {
            "cli_available": avail,
            "binary_path": self._binary_path,
            "cli_version": self._cli_version,
            "enabled": bool(st.get("enabled", True)),
            "effective_state": st.get("effective_state", "offline"),
            "label": st.get("label", "CLI Antigravity"),
            "busy": bool(st.get("busy", False)),
            "busy_symbol": st.get("busy_symbol"),
            "total_calls": int(st.get("total_calls", 0) or 0),
            "last_model": st.get("last_model"),
            "last_latency_sec": st.get("last_latency_sec"),
            "last_tokens": st.get("last_tokens"),
            "last_action": st.get("last_action"),
            "recent_audits": self.load_recent_audits(limit=12),
        }

    def load_recent_audits(self, limit: int = 15) -> List[Dict[str, Any]]:
        try:
            if self.audits_path.exists():
                data = json.loads(self.audits_path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return data[:limit]
        except Exception:
            pass
        return []

    def _record_audit(self, record: Dict[str, Any]) -> None:
        with self._cache_lock:
            items = self.load_recent_audits(limit=40)
            items.insert(0, record)
            try:
                self.audits_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.audits_path.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(items[:40], indent=2, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, self.audits_path)
            except Exception:
                pass

    def get_cached_verdict(
        self,
        symbol: str,
        action: str,
        max_age_sec: int = 900,
        allow_executed: bool = False,
        *,
        account_context: str | None = None,
    ) -> Optional[Dict[str, Any]]:
        key = (account_context, symbol, action.upper()) if account_context else f"{symbol.upper()}:{action.upper()}"
        if account_context:
            max_age_sec = min(max_age_sec, self.TRIGGER_MAX_AGE_SEC)
        with self._cache_lock:
            cached = self._verdict_cache.get(key)
            if not cached:
                return None
            clock = time.monotonic if account_context else time.time
            if (clock() - float(cached.get("_epoch", 0.0))) > max_age_sec:
                return None
            if not allow_executed and cached.get("_executed"):
                return None
            return dict(cached)

    def claim_trigger(self, account_context: str, broker_symbol: str, action: str, verdict: dict) -> bool:
        """Consume exactamente la aprobación vigente antes de intentar enviar una orden."""
        key = (account_context, broker_symbol, action.upper())
        with self._cache_lock:
            cached = self._verdict_cache.get(key)
            if (
                not cached
                or cached.get("_epoch") != verdict.get("_epoch")
                or cached.get("verdict") != "APPROVE"
                or cached.get("_executed")
                or time.monotonic() - cached["_epoch"] > self.TRIGGER_MAX_AGE_SEC
            ):
                return False
            cached["_executed"] = True
            return True

    def mark_verdict_executed(self, symbol: str, action: str) -> None:
        """Marca un veredicto cacheado como ya disparado para impedir re-entradas fantasma si la orden cierra."""
        key = f"{symbol.upper()}:{action.upper()}"
        with self._cache_lock:
            if key in self._verdict_cache:
                self._verdict_cache[key]["_executed"] = True

    def _run_single_model(
        self,
        prompt: str,
        model_id: str,
        agent_name: str = DEFAULT_FAST_AGENT,
        timeout_sec: int = 45,
    ) -> Dict[str, Any]:
        if not self.is_available() or not self._binary_path:
            return {"success": False, "error": "Binario agy.exe no encontrado en el sistema."}

        mid_low = (model_id or "").lower()
        eff_timeout = max(int(timeout_sec), 110) if ("claude-opus" in mid_low and "-high" in mid_low) else int(timeout_sec)

        cmd = [
            self._binary_path,
            "--agent", agent_name,
            "--model", model_id,
            "--disable-slash-commands",
            "--output-format", "json",
            "--print-timeout", f"{eff_timeout}s",
            "-p", prompt,
        ]
        t0 = time.time()
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=eff_timeout + 15,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            elapsed = round(time.time() - t0, 2)
            stdout = (proc.stdout or "").strip()
            stderr = (proc.stderr or "").strip()

            if proc.returncode != 0:
                err_msg = stderr or stdout or f"Código de salida {proc.returncode}"
                return {"success": False, "error": err_msg[:500], "elapsed_sec": elapsed, "model_id": model_id}

            wrapper = _extract_json_object(stdout)
            if not wrapper:
                return {
                    "success": True,
                    "text": stdout,
                    "elapsed_sec": elapsed,
                    "model_id": model_id,
                    "tokens": 0,
                }

            status = str(wrapper.get("status", "SUCCESS")).upper()
            resp_text = str(wrapper.get("response", "") or "").strip()
            usage = wrapper.get("usage") if isinstance(wrapper.get("usage"), dict) else {}
            total_tokens = int(usage.get("total_tokens", 0) or 0)
            model_dur = round(float(wrapper.get("duration_seconds", elapsed) or elapsed), 2)

            if status != "SUCCESS" and not resp_text:
                return {
                    "success": False,
                    "error": str(wrapper.get("error") or stderr or status)[:500],
                    "elapsed_sec": elapsed,
                    "model_id": model_id,
                }

            return {
                "success": True,
                "text": resp_text,
                "elapsed_sec": elapsed,
                "model_duration_sec": model_dur,
                "model_id": model_id,
                "tokens": total_tokens,
                "conversation_id": wrapper.get("conversation_id"),
            }
        except subprocess.TimeoutExpired:
            return {
                "success": False,
                "error": f"Tiempo agotado ({timeout_sec}s) esperando respuesta de {model_id}.",
                "elapsed_sec": round(time.time() - t0, 2),
                "model_id": model_id,
            }
        except Exception as exc:
            return {
                "success": False,
                "error": str(exc),
                "elapsed_sec": round(time.time() - t0, 2),
                "model_id": model_id,
            }

    def invoke_with_fallback(
        self,
        role_key: str,
        prompt: str,
        busy_label: str = "mercado",
        timeout_sec: int = 45,
        override_model_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Ejecuta `agy.exe` respetando el perfil activo y la cadena de respaldo automática
        Anthropic -> Gemini (Regla #7 de AGENTS.md).
        """
        if override_model_id:
            chain = [{"model_id": override_model_id, "label": override_model_id, "provider": "google"}]
        else:
            chain = resolve_cli_model_chain(role_key)

        prev_st = load_bridge_status()
        save_bridge_status({"busy": True, "busy_symbol": busy_label})
        last_err = "Sin modelos disponibles en la cadena."
        used_fallback = False

        try:
            for idx, entry in enumerate(chain):
                mid = entry["model_id"]
                label = entry["label"]
                provider = entry["provider"]

                res = self._run_single_model(prompt=prompt, model_id=mid, timeout_sec=timeout_sec)
                if not res.get("success") and "empty conversation id" in str(res.get("error", "")).lower():
                    time.sleep(1.2)
                    res = self._run_single_model(prompt=prompt, model_id=mid, timeout_sec=timeout_sec)
                if res.get("success"):
                    calls = int(prev_st.get("total_calls", 0) or 0) + 1
                    save_bridge_status({
                        "busy": False,
                        "busy_symbol": None,
                        "cli_available": True,
                        "cli_version": self._cli_version,
                        "last_heartbeat": datetime.now().isoformat(timespec="seconds"),
                        "total_calls": calls,
                        "last_model": label,
                        "last_latency_sec": res.get("elapsed_sec"),
                        "last_tokens": res.get("tokens", 0),
                        "last_action": f"CLI {label} respondió sobre {busy_label} en {res.get('elapsed_sec')}s ({res.get('tokens', 0)} tokens).",
                    })
                    res["model_label"] = label
                    res["provider"] = provider
                    res["used_fallback"] = used_fallback or idx > 0
                    return res

                last_err = str(res.get("error", "Error desconocido"))
                logging.warning("AgyCLI falló en %s (%s): %s", mid, role_key, last_err)
                if _is_quota_error(last_err):
                    wait_mins = _extract_reset_minutes(last_err, default_minutes=90)
                    mark_model_cooldown(mid, cooldown_minutes=wait_mins)
                    # Si todos los modelos Claude de la cadena ya están en enfriamiento, marcar cuota Anthropic como EXHAUSTED en el panel
                    if provider == "anthropic":
                        rem_claude = [
                            e for e in chain[idx + 1 :]
                            if e.get("provider") == "anthropic"
                        ]
                        if not rem_claude:
                            mark_anthropic_quota_exhausted(cooldown_minutes=wait_mins)
                    used_fallback = True
                elif _is_timeout_error(last_err):
                    # Si un modelo pesado (ej. Carbon High o Neon Extra) excede 50s, ponerlo en enfriamiento corto (12 min)
                    # para saltar directo al respaldo rápido (Argon / Sonnet) sin perder 50s en cada gatillo
                    mark_model_cooldown(mid, cooldown_minutes=12)
                    used_fallback = True
                else:
                    used_fallback = True

            save_bridge_status({
                "busy": False,
                "busy_symbol": None,
                "last_action": f"CLI sin respuesta en {busy_label}: {last_err[:120]}",
            })
            return {"success": False, "error": last_err}
        except Exception as exc:
            save_bridge_status({"busy": False, "busy_symbol": None})
            return {"success": False, "error": str(exc)}

    def audit_trade_trigger(
        self,
        symbol: str,
        action: str,
        dossier: Dict[str, Any],
    ) -> Dict[str, Any]:
        """
        Audita un gatillo real usando Antigravity CLI según el perfil activo:
        - `ahorro`: 1 llamada rápida (Gemini 4 Argon / 3.8 Flash).
        - `institucional` / `francotirador`: Comité Adversarial Real de 2 pasos:
            1) BearCritic (Claude Sonnet/Opus 5.5 o fallback Gemini) busca trampas.
            2) Director Supremo (Gemini 4 Argon/Neon) emite el veredicto final APPROVE/VETO.
        """
        sym_u = (symbol or "XAUUSD").upper()
        act_u = (action or "HOLD").upper()
        is_oil = any(k in sym_u for k in ("OIL", "WTI", "XTI", "BRENT", "USO"))
        if is_oil and act_u == "BUY":
            return {
                "success": True,
                "symbol": sym_u,
                "action": act_u,
                "verdict": "VETO",
                "confidence": 100,
                "reasoning": "Regla innegociable: Petróleo opera EXCLUSIVAMENTE EN VENTA (SELL).",
                "risk_warning": "Compra prohibida en USOIL/WTI.",
                "model_label": "Regla Determinista AGENTS.md",
                "elapsed_sec": 0.0,
                "tokens": 0,
            }

        cfg = load_profile_config()
        profile_id = cfg.get("active_profile", "institucional")
        compact_json = json.dumps({key: value for key, value in dossier.items() if key != "account_context"}, ensure_ascii=False)

        bear_summary = ""
        bear_model = None
        parsed_bear: Dict[str, Any] = {}
        total_tokens = 0
        total_elapsed = 0.0

        # Paso 1 (Siempre Activo): Abogado del Diablo real (Claude -> fallback Gemini)
        bear_prompt = (
            f"ACTÚA COMO BEARCRITIC (ABOGADO DEL DIABLO) para {sym_u} señal {act_u}.\n"
            f"Tu trabajo es distinguir con criterio institucional (estilo Opus) entre una TRAMPA FATAL y una FRICCIÓN NORMAL de mercado:\n"
            f"- Marca trap_detected=true y severity='HIGH' ÚNICAMENTE ante trampas fatales: vender en Short Squeeze sobre EMA50 M15 subiendo / 3+ velas alcistas, comprar en desplome libre bajo EMA50 M15 cayendo, violar Anti-Piso/Anti-Techo, rango muerto ADX < 16 chocando a <0.35R contra PDH/PDL, o superar 2 posiciones USD.\n"
            f"- NO paralices entradas sanas en tendencia H1 limpia: si solo hay un POC/FVG/PDH/PDL superable o volatilidad moderada que se resuelve cobrando en 2.0-2.12R, marca trap_detected=false y severity='LOW' o 'MEDIUM' (nunca 'HIGH').\n"
            f"DOSSIER EN VIVO:\n{compact_json}\n\n"
            f"Responde ÚNICAMENTE con un objeto JSON válido con las claves:\n"
            f'  "trap_detected": true o false,\n'
            f'  "severity": "LOW" | "MEDIUM" | "HIGH",\n'
            f'  "critique": "máximo 2 frases concretas en español con niveles numéricos"'
        )
        bear_res = self.invoke_with_fallback(
            role_key="bear_critic",
            prompt=bear_prompt,
            busy_label=f"{sym_u} (BearCritic)",
            timeout_sec=55,
        )
        if bear_res.get("success"):
            bear_model = bear_res.get("model_label")
            total_tokens += int(bear_res.get("tokens", 0) or 0)
            total_elapsed += float(bear_res.get("elapsed_sec", 0.0) or 0.0)
            parsed_bear = _extract_json_object(bear_res.get("text", "")) or {}
            bear_summary = (
                f"BearCritic ({bear_model}): trap_detected={parsed_bear.get('trap_detected')}, "
                f"severity={parsed_bear.get('severity')}, critique={parsed_bear.get('critique') or bear_res.get('text', '')[:260]}"
            )

        # Paso 2 (Siempre Activo): Director Supremo (CIO) + Arquitecto SL/TP emite el veredicto final vinculante
        # evaluando tanto el dossier vivo como la crítica de BearCritic (nunca vetar a ciegas sin juicio del CIO)
        director_prompt = (
            f"ACTÚA COMO DIRECTOR SUPREMO (CIO) Y ARQUITECTO SL/TP DE NEXUS MT5 (CRITERIO FRANCOTIRADOR DE ALTA CERTEZA >= 86%).\n"
            f"Audita esta oportunidad en {sym_u} ({act_u}) y decide con máximo rigor si APRUEBAS o VETAS la entrada al 2.0% con Candado 1:2.\n"
            f"REGLAS CRÍTICAS DE RENTABILIDAD Y CERTEZA:\n"
            f"- VETA de inmediato si intentan VENDER tras velas M15 alcistas consecutivas sin rechazo confirmado o sobre EMA50 M15 subiendo (Short Squeeze), COMPRAR cayendo bajo EMA50 M15 sin suelo, entrar tarde en el piso/techo tras 4+ velas seguidas, o si BearCritic demostró falta de pullback o muro (PDL/PDH/Asia) cercano antes de 1.3R (severity 'HIGH' o 'MEDIUM').\n"
            f"- Criterio Francotirador: SOLO APRUEBA (con `confidence` >= 86) cuando la entrada está en zona óptima (Precio A / pullback real a EMA 9/21 o FVG) con pista limpia hasta el 1:2. Si conviene esperar un retroceso mejor o hay fricción seria, emite VETO (`confidence` < 80).\n"
            f"- Calibra `optimal_tp_ratio` (CERO parciales): usa 2.0–2.12 en mercado normal (ADX < 28) para cobrar el 1:2 entero en efectivo; usa 2.8–3.2 SOLO cuando ADX >= 28 con pista limpia para activar el Runner M5.\n"
            f"- Oro (XAUUSD) NO tiene prohibición por noticias; Petróleo es SOLO VENTA; máx 2 posiciones USD misma dirección.\n"
            f"DOSSIER EN VIVO:\n{compact_json}\n"
            + (f"\nINFORME ADVERSARIAL DE BEARCRITIC:\n{bear_summary}\n" if bear_summary else "")
            + "\nResponde ÚNICAMENTE con un objeto JSON válido (sin markdown ni texto extra) con las claves exactas:\n"
            '  "verdict": "APPROVE" o "VETO",\n'
            '  "confidence": entero entre 0 y 100,\n'
            '  "optimal_tp_ratio": número decimal entre 2.0 y 3.4 acorde a la estructura/liquidez,\n'
            '  "reasoning": "explicación institucional concisa en español (máx 2 frases con niveles)",\n'
            '  "risk_warning": "principal riesgo o punto de invalidación en 1 frase"'
        )

        dir_res = self.invoke_with_fallback(
            role_key="supreme_director",
            prompt=director_prompt,
            busy_label=f"{sym_u} (Director)",
            timeout_sec=55,
        )
        if not dir_res.get("success"):
            return {
                "success": False,
                "symbol": sym_u,
                "action": act_u,
                "verdict": "VETO",
                "confidence": 0,
                "reasoning": f"No se pudo completar auditoría CLI: {dir_res.get('error')}",
                "risk_warning": "Fallo temporal de comunicación CLI.",
                "model_label": "CLI Error",
                "elapsed_sec": round(total_elapsed + float(dir_res.get("elapsed_sec", 0.0) or 0.0), 2),
                "tokens": total_tokens,
            }

        total_tokens += int(dir_res.get("tokens", 0) or 0)
        total_elapsed = round(total_elapsed + float(dir_res.get("elapsed_sec", 0.0) or 0.0), 2)
        parsed = _extract_json_object(dir_res.get("text", "")) or {}

        raw_verdict = str(parsed.get("verdict") or parsed.get("decision") or "VETO").upper()
        verdict = "APPROVE" if raw_verdict in ("APPROVE", "APPROVED", "BUY", "SELL", "APROBAR", "APROBADO") else "VETO"
        conf = int(parsed.get("confidence", parsed.get("conviction", 70)) or 70)
        conf = max(0, min(100, conf))
        raw_tp_r = parsed.get("optimal_tp_ratio")
        try:
            opt_tp_ratio = round(max(2.0, min(3.5, float(raw_tp_r))), 2) if raw_tp_r is not None else None
        except (TypeError, ValueError):
            opt_tp_ratio = None
        reasoning = str(
            parsed.get("reasoning")
            or parsed.get("reason")
            or parsed.get("summary")
            or dir_res.get("text", "")[:320]
        ).strip()
        risk_warn = str(parsed.get("risk_warning") or parsed.get("warning") or "Controlar SL estructural y Candado 1:2.").strip()

        # Candado Adversarial Determinista de Alta Certeza:
        # 1) Si BearCritic (Claude) marca HIGH, o marca MEDIUM advirtiendo falta de pullback / entrada en piso-techo / muro cercano -> VETO obligatorio.
        # 2) En cuenta REAL exige convicción >= 86% (>= 82% en DEMO; 74% cuando no se especifica account_mode en mocks).
        bear_trap = bool(parsed_bear.get("trap_detected"))
        bear_sev = str(parsed_bear.get("severity") or "").upper()
        bear_crit_low = str(parsed_bear.get("critique") or "").lower()
        acct_mode_u = str((dossier or {}).get("account_mode") or "").upper()
        min_conf_req = 86 if acct_mode_u == "REAL" else (82 if acct_mode_u == "DEMO" else 74)

        pullback_or_wall_warn = any(
            kw in bear_crit_low
            for kw in (
                "esperar retroceso",
                "esperar un retroceso",
                "conviene vender un retroceso",
                "conviene comprar un retroceso",
                "conviene esperar",
                "entrar en el piso",
                "entrar en el techo",
                "0.8r",
                "0.81r",
                "0.9r",
                "antes de 1.0r",
            )
        )

        if verdict == "APPROVE" and bear_sev == "HIGH" and (bear_trap or acct_mode_u in ("REAL", "DEMO")):
            verdict = "VETO"
            reasoning = (
                f"[Veto Adversarial Duro BearCritic] Claude detectó trampa/riesgo de severidad ALTA. {reasoning}"
            )
        elif verdict == "APPROVE" and bear_sev == "MEDIUM" and (bear_trap or pullback_or_wall_warn) and conf < 90:
            verdict = "VETO"
            reasoning = (
                f"[Veto Adversarial BearCritic (Pullback/Muro)] Claude advirtió fricción estructural MEDIA "
                f"(esperar retroceso o muro cercano) y la convicción ({conf}%) no supera el umbral excepcional. {reasoning}"
            )
        elif verdict == "APPROVE" and conf < min_conf_req:
            verdict = "VETO"
            reasoning = f"[Filtro de Certeza Francotirador] Convicción insuficiente ({conf}% < {min_conf_req}% mínimo requerido). {reasoning}"

        models_used = f"{bear_model} → {dir_res.get('model_label')}" if bear_model else str(dir_res.get("model_label"))

        record = {
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "symbol": sym_u,
            "action": act_u,
            "verdict": verdict,
            "confidence": conf,
            "optimal_tp_ratio": opt_tp_ratio,
            "reasoning": reasoning,
            "risk_warning": risk_warn,
            "bear_critique": bear_summary,
            "profile": profile_id,
            "model_label": models_used,
            "used_fallback": bool(dir_res.get("used_fallback")),
            "elapsed_sec": total_elapsed,
            "tokens": total_tokens,
            "success": True,
            "_epoch": time.time(),
            "_executed": False,
        }
        self._record_audit({k: v for k, v in record.items() if not k.startswith("_")})
        return record

    def submit_trigger_audit_async(
        self,
        symbol: str,
        action: str,
        dossier: Dict[str, Any],
        on_complete: Optional[Callable[[Dict[str, Any]], None]] = None,
        *,
        account_context: str,
        broker_symbol: str,
    ) -> bool:
        """
        Encola en segundo plano una auditoría real vía `agy.exe` respetando enfriamiento
        por símbolo/dirección y evitando duplicados concurrentes.
        """
        st = load_bridge_status()
        if not account_context or not broker_symbol or not st.get("enabled") or not self.is_available():
            return False

        cfg = load_profile_config()
        cooldown_sec = max(5, int(cfg.get("alert_cooldown_minutes", 15))) * 60
        key = (account_context, broker_symbol, action.upper())
        submitted_at = time.monotonic()

        dos_dict = dossier if isinstance(dossier, dict) else {}
        liq_dict = dos_dict.get("liquidity_and_regime") if isinstance(dos_dict.get("liquidity_and_regime"), dict) else {}
        cur_sig = (
            bool(dos_dict.get("structure_change")),
            str(liq_dict.get("liquidity_sweep") or dos_dict.get("liquidity_sweep") or ""),
            round(float(dos_dict.get("dist_ema21_atr") or 0.0), 1) if dos_dict.get("dist_ema21_atr") is not None else None,
        )

        with self._cache_lock:
            self._cooldown_map = {
                scope: last for scope, last in self._cooldown_map.items()
                if submitted_at - last < cooldown_sec
            }
            self._verdict_cache = {
                scope: verdict for scope, verdict in self._verdict_cache.items()
                if isinstance(scope, str) or submitted_at - verdict["_epoch"] <= self.TRIGGER_MAX_AGE_SEC
            }
            last_ts = self._cooldown_map.get(key)
            prev_sig = self._last_dossier_sig.get(key)
            prev_verdict = (self._verdict_cache.get(key) or {}).get("verdict")
            has_new_structural_confirmation = bool(
                dos_dict
                and prev_sig is not None
                and cur_sig != prev_sig
                and prev_verdict == "VETO"
                and (
                    bool(dos_dict.get("structure_change"))
                    or (cur_sig[1] not in ("", "NONE") and cur_sig[1] != prev_sig[1])
                    or (
                        cur_sig[2] is not None
                        and prev_sig[2] is not None
                        and abs(float(cur_sig[2]) - float(prev_sig[2])) >= 0.45
                    )
                )
            )
            if last_ts is not None and submitted_at - last_ts < cooldown_sec:
                if not (has_new_structural_confirmation and (submitted_at - last_ts) >= 25.0):
                    return False
            if key in self._in_flight_keys:
                return False
            self._in_flight_keys.add(key)
            self._last_dossier_sig[key] = cur_sig

        def _worker() -> None:
            try:
                with self._bg_lock:
                    started_at = time.monotonic()
                    if started_at - submitted_at > self.TRIGGER_MAX_AGE_SEC:
                        return
                    with self._cache_lock:
                        self._cooldown_map[key] = started_at
                    res = self.audit_trade_trigger(symbol=symbol, action=action, dossier=dossier)
                finished_at = time.monotonic()
                if finished_at - submitted_at > self.TRIGGER_MAX_AGE_SEC:
                    return
                if res.get("success"):
                    res = dict(res, _epoch=submitted_at, _executed=False)
                    with self._cache_lock:
                        self._verdict_cache[key] = dict(res)
                        self._cooldown_map[key] = finished_at
                else:
                    # En fallo técnico temporal (ej. 429 / red), no congelar 15m el símbolo: permitir reintento en ~90s
                    retry_delay = min(90, cooldown_sec)
                    with self._cache_lock:
                        self._cooldown_map[key] = finished_at - max(0, cooldown_sec - retry_delay)
                if on_complete:
                    on_complete(res)
            except Exception:
                logging.exception("Error en worker asíncrono AgyCLI para %s %s", broker_symbol, action)
            finally:
                with self._cache_lock:
                    self._in_flight_keys.discard(key)

        threading.Thread(target=_worker, name=f"agy-audit-{symbol}", daemon=True).start()
        return True

    def notify_catalog(self, context, candidates):
        """Envía un lote informativo al CLI, aislado de los veredictos de ejecución."""
        with self._cache_lock:
            now = time.monotonic()
            self._radar_queue = {k: v for k, v in self._radar_queue.items()
                                 if k[0] == context and now - v[0] < 900}
            for item in candidates:
                key = (context, item["symbol"], item.get("break_time"), item["state"])
                if key not in self._radar_reports and key not in self._radar_pending:
                    self._radar_queue.setdefault(key, (now, item))
            reports = [r for k, r in self._radar_reports.items() if k[0] == context][-4:]
            if self._radar_worker or not self._radar_queue:
                return {"status": "Revisión en curso" if self._radar_worker else "Al día", "reports": reports}
            fresh = {k: self._radar_queue.pop(k)[1] for k in list(self._radar_queue)[:12]}
            self._radar_pending.update(fresh)
            self._radar_worker = True

        def review():
            try:
                skills_dir = ROOT / ".agents" / "skills"
                names = ["smc-liquidity-lens", "risk-correlation-shield"]
                symbols = " ".join(k[1].upper() for k in fresh)
                if "XAU" in symbols or "GOLD" in symbols:
                    names.append("gold-macro-engine")
                if any(s in symbols for s in ("NAS", "USTEC", "US100", "OIL", "WTI", "XTI")):
                    names.append("nasdaq-oil-desk")
                guides = "\n".join((skills_dir / n / "SKILL.md").read_text(encoding="utf-8") for n in names)
                prompt = ("Revisión informativa del radar Nexus. Usa las guías siguientes como criterios "
                          "sobre la captura adjunta. No ejecutes herramientas ni órdenes. Por símbolo explica "
                          "en español qué confirma o invalida la ruptura y qué datos faltan. No inventes datos.\n"
                          + guides + "\nCaptura MT5:\n" + json.dumps(list(fresh.values()), ensure_ascii=False))
                result = self.invoke_with_fallback("macro_radar", prompt, busy_label="Radar de catálogo")
                message = result.get("text") if result.get("success") else None
                report = {"agent": "MacroRadar", "model": result.get("model_label"), "skills": names,
                          "summary": message or result.get("error") or "Respuesta vacía del CLI."}
            except Exception as exc:
                message = None
                report = {"agent": "MacroRadar", "summary": str(exc)}
            finally:
                with self._cache_lock:
                    self._radar_pending.difference_update(fresh)
                    self._radar_worker = False
                    for key in fresh:
                        self._radar_reports[key] = report
                    if not message:
                        self._radar_reports[(context, "error")] = report
                    while len(self._radar_reports) > 256:
                        del self._radar_reports[next(iter(self._radar_reports))]

        threading.Thread(target=review, daemon=True, name="radar-antigravity").start()
        return {"status": "Enviado a revisión", "reports": reports}

    def chat_as_director(
        self,
        user_text: str,
        live_context: Dict[str, Any],
        recent_history: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Responde en tiempo real al operador en la Sala de Mando Web usando Antigravity CLI real."""
        if not self.is_available():
            return {"success": False, "error": "Antigravity CLI (agy.exe) no disponible."}

        cfg = load_profile_config()
        profile_id = cfg.get("active_profile", "institucional")
        # Para chat interactivo priorizamos velocidad y baja latencia según perfil
        role_for_chat = "risk_sentinel" if profile_id == "ahorro" else "bull_hunter"

        hist_lines = []
        for msg in (recent_history or [])[-6:]:
            hist_lines.append(f"- {msg.get('sender', 'Sistema')}: {str(msg.get('text', ''))[:200]}")
        hist_block = "\n".join(hist_lines) if hist_lines else "(Sin historial reciente)"

        ctx_json = json.dumps(live_context, ensure_ascii=False)
        prompt = (
            "Eres el Director Supremo de la Mesa Cuantitativa Nexus MT5 respondiendo al operador en la Sala de Mando Web.\n"
            "Habla en español claro, directo, profesional y conciso (máximo 140 palabras salvo que pidan tabla/detalle). "
            "Usa únicamente los números reales del contexto en vivo (nunca inventes precios ni lotajes).\n"
            "Reglas fijas: Riesgo <= 2.0% calculado por Python | Petróleo SOLO VENTA | Candado 1:2 (+1.2R) | Máx 2 posiciones USD misma dirección | Oro sin veto rígido por noticias.\n\n"
            f"CONTEXTO EN VIVO DE MT5:\n{ctx_json}\n\n"
            f"HISTORIAL RECIENTE DEL CHAT:\n{hist_block}\n\n"
            f"MENSAJE DEL OPERADOR:\n{user_text}\n\n"
            "Responde directamente en texto limpio para el operador (sin bloques JSON)."
        )

        res = self.invoke_with_fallback(
            role_key=role_for_chat,
            prompt=prompt,
            busy_label="Sala de Mando",
            timeout_sec=45,
        )
        return res

    def analyze_closed_trade_postmortem(
        self,
        closed_trade: Dict[str, Any],
        journal_summary: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Ejecuta QuantCoach real sobre un trade recién cerrado para guardar lección en DuckDB."""
        if not self.is_available():
            return {"success": False, "error": "CLI no disponible"}

        lessons_src = journal_summary.get("coach_lessons") or journal_summary.get("lessons") or []
        payload = {
            "closed_trade": closed_trade,
            "stats": journal_summary.get("stats") or {
                "account_mode": journal_summary.get("account_mode", "DEMO"),
                "currency": journal_summary.get("currency", "USD"),
                "total_closed": journal_summary.get("total_closed", 0),
                "win_rate_pct": journal_summary.get("win_rate_pct", 0.0),
                "net_closed_profit": journal_summary.get("net_closed_profit", 0.0),
            },
            "recent_lessons": [(l.get("text") or l.get("lesson_text")) for l in lessons_src[:4] if isinstance(l, dict)],
        }
        prompt = (
            "ACTÚA COMO QUANTCOACH (Memoria Episódica DuckDB de Nexus MT5).\n"
            "Acaba de cerrarse una operación real en MT5. Extrae UNA lección operativa concreta y accionable "
            "(sin repetir lecciones ya registradas y sin violar riesgo 2%, USOIL solo venta ni Candado 1:2).\n"
            f"DATOS:\n{json.dumps(payload, ensure_ascii=False)}\n\n"
            "Responde ÚNICAMENTE con un objeto JSON válido con las claves:\n"
            '  "severity": "INFO" | "WARN" | "HIGH",\n'
            '  "lesson_text": "regla concreta en español (máx 2 frases)",\n'
            '  "summary": "resumen ejecutivo breve del cierre en 1 frase"'
        )
        res = self.invoke_with_fallback(
            role_key="quant_coach",
            prompt=prompt,
            busy_label=f"QuantCoach {closed_trade.get('symbol', '')}",
            timeout_sec=40,
        )
        if not res.get("success"):
            return res

        parsed = _extract_json_object(res.get("text", "")) or {}
        return {
            "success": True,
            "severity": str(parsed.get("severity", "INFO")).upper(),
            "lesson_text": str(parsed.get("lesson_text") or res.get("text", "")[:260]).strip(),
            "summary": str(parsed.get("summary") or "").strip(),
            "model_label": res.get("model_label", "QuantCoach CLI"),
            "elapsed_sec": res.get("elapsed_sec", 0.0),
            "tokens": res.get("tokens", 0),
        }


_SINGLETON_BRIDGE: Optional[AgyCLIBridge] = None


def get_agy_bridge() -> AgyCLIBridge:
    global _SINGLETON_BRIDGE
    if _SINGLETON_BRIDGE is None:
        _SINGLETON_BRIDGE = AgyCLIBridge()
    return _SINGLETON_BRIDGE

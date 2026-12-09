"""
Gestor de Perfiles Multi-Modelo (🔴 Francotirador, 🟡 Institucional, 🟢 Ahorro)
con Cadena Automática de Respaldo (Fallback) cuando se agota la cuota de Anthropic/Claude.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[2]
PROFILE_CONFIG_FILE = ROOT / "data" / "ai_profile_config.json"
BRIDGE_STATUS_FILE = ROOT / "data" / "antigravity_bridge.json"

PROFILES: Dict[str, Dict[str, Any]] = {
    "francotirador": {
        "id": "francotirador",
        "label": "🔴 Francotirador CFD (Claude Opus 5.5 High Coordinador + Carbon)",
        "description": "Coordinación CFD comandada por Claude Opus 5.5 (High) en Abogado del Diablo, Director Supremo y Coordinador Estratégico CFD, con respaldo continuo a Gemini 4.",
        "estimated_seconds": "25 - 75 s",
        "token_tier": "ALTO",
        "roles": {
            "cfd_coordinator": {"primary": "Claude Opus 5.5", "effort": "High", "provider": "anthropic", "fallback": ["Claude Sonnet 5.5 (High)", "Gemini 4 Carbon (High)", "Gemini 4 Neon (High)", "Gemini 4 Hydrogen (High)"]},
            "orchestrator": {"primary": "Claude Opus 5.5", "effort": "High", "provider": "anthropic", "fallback": ["Orchestrator (Carbon)", "Orchestrator (Neon)", "Orchestrator (Argon)"]},
            "macro_radar": {"primary": "Gemini 4 Hydrogen", "effort": "Medium", "provider": "google", "fallback": ["Gemini 4 Hydrogen (Low)", "Gemini 4 Neon (Low)"]},
            "bull_hunter": {"primary": "Gemini 4 Neon", "effort": "High", "provider": "google", "fallback": ["Gemini 4 Carbon (Medium)", "Gemini 4 Hydrogen (High)"]},
            "bear_critic": {"primary": "Claude Opus 5.5", "effort": "High", "provider": "anthropic", "fallback": ["Claude Sonnet 5.5 (High)", "Gemini 4 Carbon (High) [Modo Abogado del Diablo]", "Gemini 4 Neon (High) [Modo Abogado del Diablo]", "Gemini 4 Hydrogen (High) [Modo Abogado del Diablo]"]},
            "risk_sentinel": {"primary": "Gemini 4 Hydrogen", "effort": "High", "provider": "google", "fallback": ["Gemini 4 Hydrogen (Medium)", "Gemini 4 Neon (Medium)"]},
            "supreme_director": {"primary": "Claude Opus 5.5", "effort": "High", "provider": "anthropic", "fallback": ["Claude Sonnet 5.5 (High)", "Gemini 4 Carbon (High)", "Gemini 4 Neon (High)", "Gemini 4 Hydrogen (High)"]},
            "quant_coach": {"primary": "Claude Opus 5.5", "effort": "High", "provider": "anthropic", "fallback": ["Gemini 4 Neon (High)", "Gemini 4 Carbon (Medium)", "Gemini 4 Hydrogen (High)"]},
        },
    },
    "institucional": {
        "id": "institucional",
        "label": "🟡 Institucional (Equilibrado)",
        "description": "Balance óptimo entre calidad y velocidad (Claude Sonnet 5.5 + Director Gemini 4 Neon High + Hydrogen).",
        "estimated_seconds": "18 - 35 s",
        "token_tier": "MEDIO",
        "roles": {
            "cfd_coordinator": {"primary": "Claude Opus 5.5", "effort": "High", "provider": "anthropic", "fallback": ["Claude Sonnet 5.5 (High)", "Gemini 4 Neon (High)", "Gemini 4 Hydrogen (High)"]},
            "orchestrator": {"primary": "Orchestrator (Argon)", "effort": "Medium", "provider": "google", "fallback": ["Orchestrator (Neon)", "Gemini 4 Neon (High)"]},
            "macro_radar": {"primary": "Gemini 4 Hydrogen", "effort": "Medium", "provider": "google", "fallback": ["Gemini 4 Hydrogen (Low)"]},
            "bull_hunter": {"primary": "Gemini 4 Neon", "effort": "Medium", "provider": "google", "fallback": ["Gemini 4 Hydrogen (High)", "Gemini 4 Hydrogen (Medium)"]},
            "bear_critic": {"primary": "Claude Sonnet 5.5", "effort": "High", "provider": "anthropic", "fallback": ["Gemini 4 Neon (High) [Modo Abogado del Diablo]", "Gemini 4 Hydrogen (High) [Modo Abogado del Diablo]"]},
            "risk_sentinel": {"primary": "Gemini 4 Hydrogen", "effort": "Medium", "provider": "google", "fallback": ["Gemini 4 Hydrogen (Low)"]},
            "supreme_director": {"primary": "Gemini 4 Neon", "effort": "High", "provider": "google", "fallback": ["Gemini 4 Carbon (Medium)", "Gemini 4 Hydrogen (High)"]},
            "quant_coach": {"primary": "Gemini 4 Neon", "effort": "Medium", "provider": "google", "fallback": ["Gemini 4 Carbon (Medium)", "Gemini 4 Hydrogen (Medium)"]},
        },
    },
    "ahorro": {
        "id": "ahorro",
        "label": "🟢 Ahorro Continuo (Rápido)",
        "description": "Ideal para sesiones largas de baja volatilidad con mínima huella de tokens y respuesta rápida (~6-15 s).",
        "estimated_seconds": "8 - 15 s",
        "token_tier": "BAJO",
        "roles": {
            "cfd_coordinator": {"primary": "Claude Sonnet 5.5", "effort": "High", "provider": "anthropic", "fallback": ["Gemini 4 Hydrogen (High)", "Gemini 4 Neon (Medium)"]},
            "orchestrator": {"primary": "Orchestrator (Argon)", "effort": "Medium", "provider": "google", "fallback": ["Gemini 4 Hydrogen (Medium)"]},
            "macro_radar": {"primary": "Gemini 4 Hydrogen", "effort": "Low", "provider": "google", "fallback": ["Gemini 4 Hydrogen (Medium)"]},
            "bull_hunter": {"primary": "Gemini 4 Hydrogen", "effort": "Medium", "provider": "google", "fallback": ["Gemini 4 Hydrogen (Low)"]},
            "bear_critic": {"primary": "Claude Sonnet 5.5", "effort": "Medium", "provider": "anthropic", "fallback": ["Gemini 4 Hydrogen (High) [Modo Abogado del Diablo]", "Gemini 4 Neon (Medium) [Modo Abogado del Diablo]"]},
            "risk_sentinel": {"primary": "Gemini 4 Hydrogen", "effort": "Low", "provider": "google", "fallback": ["Gemini 4 Hydrogen (Medium)"]},
            "supreme_director": {"primary": "Gemini 4 Hydrogen", "effort": "High", "provider": "google", "fallback": ["Gemini 4 Neon (Medium)", "Gemini 4 Hydrogen (Medium)"]},
            "quant_coach": {"primary": "Gemini 4 Hydrogen", "effort": "Medium", "provider": "google", "fallback": ["Gemini 4 Hydrogen (Low)"]},
        },
    },
}

DEFAULT_CONFIG: Dict[str, Any] = {
    "active_profile": "francotirador",
    "session_mode": "london_ny_btc24",  # 'london_ny_btc24' | '24h'
    "max_usd_correlated_positions": 2,
    "alert_cooldown_minutes": 15,
    "anthropic_quota_status": "AVAILABLE",  # 'AVAILABLE' | 'EXHAUSTED'
    "anthropic_exhausted_until": None,      # ISO timestamp para reintento automático
    "model_cooldowns": {},                  # {model_id: ISO timestamp} para modelos agotados o con timeout repetido
    "last_updated": None,
}


def _clamp_usd_correlation_limit(value: Any) -> int:
    try:
        return max(1, min(2, int(value)))
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_CONFIG["max_usd_correlated_positions"]


def load_profile_config(path: Path = PROFILE_CONFIG_FILE) -> Dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    try:
        if path.exists():
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg.update(raw)
    except Exception:
        pass

    if cfg.get("active_profile") not in PROFILES:
        cfg["active_profile"] = "francotirador"
    cfg["max_usd_correlated_positions"] = _clamp_usd_correlation_limit(cfg["max_usd_correlated_positions"])

    # Re-habilitar automáticamente Anthropic y modelos individuales si ya expiró su enfriamiento
    now_dt = datetime.now()
    changed = False
    until_str = cfg.get("anthropic_exhausted_until")
    if cfg.get("anthropic_quota_status") == "EXHAUSTED" and until_str:
        try:
            if now_dt >= datetime.fromisoformat(until_str):
                cfg["anthropic_quota_status"] = "AVAILABLE"
                cfg["anthropic_exhausted_until"] = None
                changed = True
        except Exception:
            pass

    raw_mcd = cfg.get("model_cooldowns")
    if isinstance(raw_mcd, dict) and raw_mcd:
        active_mcd = {}
        for mid, exp_iso in raw_mcd.items():
            try:
                if exp_iso and now_dt < datetime.fromisoformat(str(exp_iso)):
                    active_mcd[str(mid)] = str(exp_iso)
                else:
                    changed = True
            except Exception:
                changed = True
        cfg["model_cooldowns"] = active_mcd
    else:
        cfg["model_cooldowns"] = {}

    if changed and path.exists():
        try:
            save_profile_config(cfg, path=path)
        except Exception:
            pass

    return cfg


def save_profile_config(config: Dict[str, Any], path: Path = PROFILE_CONFIG_FILE) -> Dict[str, Any]:
    clean = dict(DEFAULT_CONFIG)
    clean.update(config)
    if clean.get("active_profile") not in PROFILES:
        clean["active_profile"] = "francotirador"
    clean["max_usd_correlated_positions"] = _clamp_usd_correlation_limit(clean["max_usd_correlated_positions"])
    clean["alert_cooldown_minutes"] = max(3, min(60, int(clean.get("alert_cooldown_minutes", 15))))
    clean["last_updated"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(clean, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    return clean


def mark_anthropic_quota_exhausted(cooldown_minutes: int = 180, path: Path = PROFILE_CONFIG_FILE) -> Dict[str, Any]:
    """Activa el reemplazo automático a Gemini cuando Anthropic/Claude se queda sin cuota."""
    cfg = load_profile_config(path)
    cfg["anthropic_quota_status"] = "EXHAUSTED"
    cfg["anthropic_exhausted_until"] = (datetime.now() + timedelta(minutes=cooldown_minutes)).isoformat(timespec="seconds")
    return save_profile_config(cfg, path)


def restore_anthropic_quota(path: Path = PROFILE_CONFIG_FILE) -> Dict[str, Any]:
    """Vuelve a habilitar Claude Opus 5.5 / Sonnet 5.5 cuando ya hay cuota nueva."""
    cfg = load_profile_config(path)
    cfg["anthropic_quota_status"] = "AVAILABLE"
    cfg["anthropic_exhausted_until"] = None
    mcd = dict(cfg.get("model_cooldowns") or {})
    for k in list(mcd.keys()):
        if "claude" in k.lower():
            mcd.pop(k, None)
    cfg["model_cooldowns"] = mcd
    return save_profile_config(cfg, path)


def mark_model_cooldown(model_id: str, cooldown_minutes: int = 60, path: Path = PROFILE_CONFIG_FILE) -> Dict[str, Any]:
    """Pone en enfriamiento temporal un modelo específico (ej. Opus agotado o Neon dando timeout) para saltar directo a su respaldo."""
    cfg = load_profile_config(path)
    mcd = dict(cfg.get("model_cooldowns") or {})
    mcd[str(model_id)] = (datetime.now() + timedelta(minutes=max(2, int(cooldown_minutes)))).isoformat(timespec="seconds")
    cfg["model_cooldowns"] = mcd
    return save_profile_config(cfg, path)


def resolve_role_model(
    role_key: str,
    config: Optional[Dict[str, Any]] = None,
    exhausted_models: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    Devuelve el modelo efectivo que debe usar `role_key`, aplicando automáticamente
    la cadena de respaldo si Anthropic no tiene cuota o si el modelo primario falló.
    """
    cfg = config or load_profile_config()
    profile = PROFILES.get(cfg.get("active_profile", "francotirador"), PROFILES["francotirador"])
    role_spec = profile["roles"].get(role_key)
    if not role_spec:
        return {"role": role_key, "model": "Gemini 4 Hydrogen (High)", "is_fallback": True, "provider": "google"}

    blocked = {m.lower() for m in (exhausted_models or [])}
    mcd = cfg.get("model_cooldowns") if isinstance(cfg.get("model_cooldowns"), dict) else {}
    blocked_ids = {str(k).lower() for k in mcd.keys()}
    anthropic_blocked = cfg.get("anthropic_quota_status") == "EXHAUSTED"

    primary_label = f"{role_spec['primary']} ({role_spec['effort']})" if role_spec.get("effort") and "(" not in role_spec["primary"] else role_spec["primary"]
    primary_is_anthropic = role_spec.get("provider") == "anthropic" or "claude" in primary_label.lower()
    primary_id = cli_model_id(primary_label).lower()

    if not (primary_is_anthropic and anthropic_blocked) and primary_label.lower() not in blocked and primary_id not in blocked_ids:
        return {
            "role": role_key,
            "model": primary_label,
            "primary_model": primary_label,
            "is_fallback": False,
            "provider": role_spec.get("provider", "google"),
            "fallback_chain": role_spec.get("fallback", []),
        }

    # Recorrer cadena de reemplazo buscando el primer modelo disponible
    for candidate in role_spec.get("fallback", []):
        cand_is_anthropic = "claude" in candidate.lower()
        if cand_is_anthropic and anthropic_blocked:
            continue
        if candidate.lower() in blocked or cli_model_id(candidate).lower() in blocked_ids:
            continue
        return {
            "role": role_key,
            "model": candidate,
            "primary_model": primary_label,
            "is_fallback": True,
            "fallback_reason": "Cuota Anthropic agotada — reemplazo adversarial activo" if anthropic_blocked else "Modelo primario en enfriamiento — respaldo activo",
            "provider": "anthropic" if cand_is_anthropic else "google",
            "fallback_chain": role_spec.get("fallback", []),
        }

    return {
        "role": role_key,
        "model": "Gemini 4 Hydrogen (High) [Respaldo Universal]",
        "primary_model": primary_label,
        "is_fallback": True,
        "fallback_reason": "Fallback de emergencia universal",
        "provider": "google",
        "fallback_chain": role_spec.get("fallback", []),
    }


def get_resolved_roster(config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Retorna el perfil completo con cada rol ya resuelto (incluyendo si está en respaldo)."""
    cfg = config or load_profile_config()
    profile = PROFILES.get(cfg.get("active_profile", "francotirador"), PROFILES["francotirador"])
    resolved_roles = {
        role_key: resolve_role_model(role_key, config=cfg)
        for role_key in profile["roles"]
    }
    return {
        "config": cfg,
        "profile": {
            "id": profile["id"],
            "label": profile["label"],
            "description": profile["description"],
            "estimated_seconds": profile["estimated_seconds"],
            "token_tier": profile["token_tier"],
        },
        "resolved_roles": resolved_roles,
        "available_profiles": [
            {
                "id": p["id"],
                "label": p["label"],
                "description": p["description"],
                "estimated_seconds": p["estimated_seconds"],
                "token_tier": p["token_tier"],
            }
            for p in PROFILES.values()
        ],
    }


def cli_model_id(display_label: str) -> str:
    """Convierte el nombre legible del perfil en el ID exacto aceptado por `agy.exe --model`."""
    raw = (display_label or "").strip().lower()
    if "[" in raw:
        raw = raw.split("[", 1)[0].strip()

    effort = "medium"
    if "xhigh" in raw or "extra" in raw:
        effort = "xhigh"
    elif "high" in raw:
        effort = "high"
    elif "low" in raw:
        effort = "low"
    elif "medium" in raw:
        effort = "medium"

    if "orchestrator" in raw:
        if "neon" in raw:
            return "gemini-pro-orchestrator-neon"
        if "argon" in raw:
            return "gemini-pro-orchestrator-argon"
        return "gemini-pro-orchestrator"
    if "gemini 4 carbon" in raw or "gemini-4-carbon" in raw:
        carb_eff = "high" if effort == "xhigh" else effort
        return f"gemini-4-carbon-{carb_eff}"
    if "gemini 4 neon" in raw or "gemini-4-neon" in raw:
        return f"gemini-4-neon-{effort}"
    if "gemini 4 argon" in raw or "gemini-4-argon" in raw:
        argon_eff = "high" if effort == "xhigh" else effort
        return f"gemini-4-hydrogen-{argon_eff}"
    if "gemini 4 hydrogen" in raw or "gemini-4-hydrogen" in raw:
        return f"gemini-4-hydrogen-{effort}"
    if "3.8 flash" in raw or "gemini-3.8-flash" in raw or "flash" in raw:
        fl_eff = "high" if effort == "xhigh" else effort
        return f"gemini-4-hydrogen-{fl_eff}"
    if "claude opus" in raw or "claude-opus" in raw:
        cl_eff = "high" if effort == "xhigh" else effort
        return f"claude-opus-5-5-{cl_eff}"
    if "claude sonnet" in raw or "claude-sonnet" in raw:
        cl_eff = "high" if effort == "xhigh" else effort
        return f"claude-sonnet-5-5-{cl_eff}"
    if "gpt-oss" in raw:
        return "gemini-4-hydrogen-medium"
    return "gemini-4-hydrogen-medium"


def resolve_cli_model_chain(role_key: str, config: Optional[Dict[str, Any]] = None) -> List[Dict[str, str]]:
    """
    Retorna la cadena ordenada de modelos CLI reales (`model_id`, `label`, `provider`)
    respetando el perfil activo y el estado de cuota Anthropic -> Gemini.
    """
    cfg = config or load_profile_config()
    resolved = resolve_role_model(role_key, config=cfg)
    candidates = [resolved["model"]] + list(resolved.get("fallback_chain") or [])
    anthropic_blocked = cfg.get("anthropic_quota_status") == "EXHAUSTED"
    mcd = cfg.get("model_cooldowns") if isinstance(cfg.get("model_cooldowns"), dict) else {}
    blocked_ids = {str(k).lower() for k in mcd.keys()}

    seen: set[str] = set()
    chain: List[Dict[str, str]] = []
    for label in candidates:
        is_anth = "claude" in label.lower()
        if is_anth and anthropic_blocked:
            continue
        mid = cli_model_id(label)
        if mid in seen or mid.lower() in blocked_ids:
            continue
        seen.add(mid)
        chain.append({
            "model_id": mid,
            "label": label.split("[", 1)[0].strip(),
            "provider": "anthropic" if is_anth else "google",
        })

    if not chain:
        chain.append({
            "model_id": "gemini-4-hydrogen-medium",
            "label": "Gemini 4 Hydrogen (Medium)",
            "provider": "google",
        })
    elif "gemini-4-hydrogen-medium" not in seen and "gemini-4-hydrogen-low" not in seen:
        # Cola de emergencia rápida (~2s) para nunca detener el sistema ante 429 o timeout en modelos pesados
        chain.append({
            "model_id": "gemini-4-hydrogen-medium",
            "label": "Gemini 4 Hydrogen (Medium)",
            "provider": "google",
        })
    return chain


def load_bridge_status(path: Path = BRIDGE_STATUS_FILE) -> Dict[str, Any]:
    """Lee el estado del puente Antigravity CLI (agy.exe + 6 Skills + Agentes Permanentes)."""
    default_state: Dict[str, Any] = {
        "enabled": True,
        "status": "ONLINE",
        "last_heartbeat": None,
        "cadence": "Por Gatillo Real + Chat Web + Cierre de Trade",
        "last_action": "Antigravity CLI listo para auditar gatillos reales y responder en la Sala de Mando.",
        "skills_count": 6,
        "cli_available": False,
        "cli_version": None,
        "busy": False,
        "busy_symbol": None,
        "total_calls": 0,
        "last_model": None,
        "last_latency_sec": None,
        "last_tokens": None,
    }
    try:
        if path.exists():
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                default_state.update(raw)
    except Exception:
        pass

    cli_ok = bool(default_state.get("cli_available"))
    if not cli_ok:
        # Verificar existencia real del binario agy.exe en disco
        for cand in (
            Path.home() / ".gemini" / "bin" / "agy.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "agy" / "bin" / "agy.exe",
        ):
            if cand.exists():
                cli_ok = True
                default_state["cli_available"] = True
                break

    if not cli_ok:
        default_state["effective_state"] = "offline"
        default_state["label"] = "CLI Antigravity: NO INSTALADO"
    elif not default_state.get("enabled"):
        default_state["effective_state"] = "offline"
        default_state["label"] = "CLI Antigravity: PAUSADO"
    elif default_state.get("busy"):
        sym = default_state.get("busy_symbol") or "mercado"
        default_state["effective_state"] = "standby"
        default_state["label"] = f"CLI Antigravity: AUDITANDO {sym}…"
    else:
        default_state["effective_state"] = "online"
        ver = f" v{default_state['cli_version']}" if default_state.get("cli_version") else ""
        default_state["label"] = f"CLI Antigravity{ver}: ONLINE"

    return default_state


def save_bridge_status(updates: Dict[str, Any], path: Path = BRIDGE_STATUS_FILE) -> Dict[str, Any]:
    state = load_bridge_status(path)
    allowed_keys = (
        "enabled", "status", "last_heartbeat", "cadence", "last_action", "skills_count",
        "cli_available", "cli_version", "busy", "busy_symbol", "total_calls",
        "last_model", "last_latency_sec", "last_tokens",
    )
    for k in allowed_keys:
        if k in updates:
            state[k] = updates[k]
    state.pop("effective_state", None)
    state.pop("label", None)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    return load_bridge_status(path)

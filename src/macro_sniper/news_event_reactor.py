"""
Motor Institucional Cazador de Eventos Macro de Alto Impacto (FOMC / Fed / CPI / NFP / PCE)
acoplado al Francotirador Macro de Oro (`XAUUSD`, Puerto 8030).

Física de Mercado y Reglas de Certeza (>= 88/100):
1. `PRE_EVENT_CHOP_SHIELD` (180m a 15m antes del evento):
   - Eleva exigencia contra la "licuadora pre-Fed" (prohíbe operar si ADX < 20).
2. `LIQUIDITY_BOX_LOCK` (15m a 0m antes del evento):
   - Congela nuevas aperturas al 100% (cero órdenes trampa antes del segundo 0).
   - Fotografía la Caja de Liquidez Pre-Noticia (`pre_news_high`, `pre_news_low`) de las últimas
     45 velas M1 previas al impacto donde descansan los stops del mercado.
3. `IMPACT_SPREAD_SHOCK_SHIELD` (0s a +120s post-evento, o mientras `spread_pips > max_spread_pips`):
   - Prohibición absoluta de disparar en el primer latigazo caótico o con spread abierto (> 2.2 pips).
4. `FOMC_PRESS_CONF_SHIELD` (-3m a +2.5m de un 2.º acto como la Rueda de Prensa Fed 3:30 PM):
   - Señaliza asegurar ganancias previas antes del micrófono y espera que pase el primer titular.
5. `POST_NEWS_SNIPER_WINDOW` (-2m a -75m post-evento con spread normalizado <= 2.2 pips):
   - Solo aprueba 2 gatillos de alta certeza (>= 88/100) con triple confirmación
     (Caja M1 + Dólar DXY/Bonos US10Y en vivo + Cinta de Ticks / Eficiencia):
     a) `FOMC_JUDAS_TRAP_REVERSAL`: El primer mechazo barrió un borde de la caja pre-noticia,
        fue desmentido frontalmente por DXY + US10Y y cerró de vuelta dentro de la caja con mecha
        de absorción institucional y flujo agresor contrario.
     b) `FOMC_SECOND_WAVE_PULLBACK`: Ruptura genuina de la caja respaldada por DXY + US10Y y
        eficiencia direccional limpia; espera el PRIMER micro-retroceso controlado a EMA9 M1 /
        borde roto de la caja (jamás persigue una vela climática desbocada).
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd


MAJOR_MACRO_KEYWORDS: Tuple[str, ...] = (
    "FOMC",
    "FEDERAL FUNDS",
    "FED ",
    "POWELL",
    "WARSH",
    "PRESS CONFERENCE",
    "CPI",
    "NON-FARM",
    "NONFARM",
    "NFP",
    "UNEMPLOYMENT RATE",
    "CORE PCE",
    "PCE PRICE",
    "GDP",
    "ISM",
    "RETAIL SALES",
)


def _sf(val: Any, default: float = 0.0) -> float:
    try:
        f = float(val)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


def is_major_usd_event(title: str) -> bool:
    up = (title or "").upper()
    return any(k in up for k in MAJOR_MACRO_KEYWORDS)


class MacroEventSniperReactor:
    """
    Orquestador determinista de fases y gatillos de alta certeza para eventos FOMC / CPI / NFP en Oro.
    """

    MAX_POST_NEWS_SPREAD_PIPS = 2.25
    MIN_CERTAINTY_SCORE = 88

    def evaluate_event_window(
        self,
        *,
        macro_snapshot: Optional[Dict[str, Any]],
        gold_m1: Optional[pd.DataFrame],
        tick: Optional[Dict[str, Any]],
        tick_flow: Optional[Dict[str, Any]],
        liq: Optional[Dict[str, Any]],
        lead_lag: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        snap = macro_snapshot if isinstance(macro_snapshot, dict) else {}
        raw_events = ((snap.get("news") or {}).get("high_impact_events")) or []

        # Filtrar eventos USD High con minutes_to_event válido
        events: List[Dict[str, Any]] = []
        for ev in raw_events:
            if not isinstance(ev, dict):
                continue
            m_raw = ev.get("minutes_to_event")
            if m_raw is None:
                continue
            try:
                mins = float(m_raw)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(mins):
                continue
            title = str(ev.get("title") or "Evento USD Alto Impacto")
            events.append({
                "title": title,
                "minutes_to_event": round(mins, 2),
                "forecast": str(ev.get("forecast") or ""),
                "previous": str(ev.get("previous") or ""),
                "date": str(ev.get("date") or ""),
                "is_major": is_major_usd_event(title),
                "is_press_conf": "PRESS CONFERENCE" in title.upper(),
            })

        if not events:
            return {
                "active": False,
                "phase": "NORMAL_MARKET",
                "phase_label_es": "Mercado Normal (Sin evento FOMC/CPI en ventana inmediata)",
                "block_standard_entries": False,
                "require_high_adx_pre_event": False,
                "protect_open_profits_now": False,
                "event_title": None,
                "minutes_to_event": None,
                "spread_ok": True,
                "spread_pips": _sf((tick or {}).get("spread_pips"), 0.0),
                "box": None,
                "signal": None,
            }

        # Separar eventos futuros próximos vs eventos recién publicados (0 >= mins >= -75)
        upcoming = sorted([e for e in events if e["minutes_to_event"] > 0], key=lambda x: x["minutes_to_event"])
        released = sorted([e for e in events if -75.0 <= e["minutes_to_event"] <= 0.0], key=lambda x: x["minutes_to_event"], reverse=True)

        spread_pips = _sf((tick or {}).get("spread_pips"), 0.0)
        spread_ok = 0.0 <= spread_pips <= self.MAX_POST_NEWS_SPREAD_PIPS

        # Verificar si hay un 2.º acto inminente (ej. Conferencia de Prensa FOMC 3:30 PM a <= 3.5 min)
        imminent_second_act = next(
            (e for e in upcoming if e["minutes_to_event"] <= 3.5 and (e["is_press_conf"] or released)),
            None,
        )
        if imminent_second_act is not None:
            m2 = imminent_second_act["minutes_to_event"]
            return {
                "active": True,
                "phase": "SECOND_ACT_IMMINENT_SHIELD",
                "phase_label_es": (
                    f"Escudo 2.º Acto ({imminent_second_act['title']} en {m2:.1f} min): "
                    f"asegurando ganancias previas y pausando entradas hasta absorción del discurso."
                ),
                "block_standard_entries": True,
                "require_high_adx_pre_event": True,
                "protect_open_profits_now": True,
                "event_title": imminent_second_act["title"],
                "minutes_to_event": m2,
                "spread_ok": spread_ok,
                "spread_pips": spread_pips,
                "box": self._compute_pre_news_box(gold_m1, minutes_since_release=0.0),
                "signal": None,
            }

        # Caso 1: Evento YA PUBLICADO hace entre 0 y 75 minutos -> Ventana de Impacto o Caza Post-Noticia
        if released:
            primary_rel = released[0]
            mins_since = abs(primary_rel["minutes_to_event"])
            box = self._compute_pre_news_box(gold_m1, minutes_since_release=mins_since)

            # Subfase 1A: Primeros 2.0 minutos tras el impacto o spread todavía abierto (> 2.25 pips)
            if mins_since < 2.0 or not spread_ok:
                why_wait = (
                    f"absorbiendo primer latigazo ({int(mins_since * 60)}s / 120s mínimos)"
                    if mins_since < 2.0
                    else f"esperando cierre de spread ({spread_pips:.2f} pips > {self.MAX_POST_NEWS_SPREAD_PIPS:.2f} pips)"
                )
                return {
                    "active": True,
                    "phase": "IMPACT_SPREAD_SHOCK_SHIELD",
                    "phase_label_es": f"Escudo Anti-Deslizamiento ({primary_rel['title']} +{mins_since:.1f}m): {why_wait}.",
                    "block_standard_entries": True,
                    "require_high_adx_pre_event": True,
                    "protect_open_profits_now": False,
                    "event_title": primary_rel["title"],
                    "minutes_to_event": primary_rel["minutes_to_event"],
                    "minutes_since_release": round(mins_since, 2),
                    "spread_ok": spread_ok,
                    "spread_pips": spread_pips,
                    "box": box,
                    "signal": None,
                }

            # Subfase 1B: Ventana Francotirador Post-Noticia (+2.0 min a +75.0 min, spread ya normalizado)
            sig = self._evaluate_post_news_triggers(
                event=primary_rel,
                mins_since=mins_since,
                box=box,
                gold_m1=gold_m1,
                tick=tick or {},
                tick_flow=tick_flow or {},
                liq=liq or {},
                lead_lag=lead_lag or {},
            )
            return {
                "active": True,
                "phase": "POST_NEWS_SNIPER_WINDOW",
                "phase_label_es": (
                    f"Ventana Cazador Post-Noticia ({primary_rel['title']} +{mins_since:.0f}m · Spread {spread_pips:.1f}p OK): "
                    + (sig["summary_es"] if sig.get("approved") else sig.get("wait_reason_es", "Vigilando absorción de caja."))
                ),
                "block_standard_entries": True,  # En los 75m post-FOMC/CPI solo operan gatillos de certeza >= 88%
                "require_high_adx_pre_event": False,
                "protect_open_profits_now": False,
                "event_title": primary_rel["title"],
                "minutes_to_event": primary_rel["minutes_to_event"],
                "minutes_since_release": round(mins_since, 2),
                "spread_ok": spread_ok,
                "spread_pips": spread_pips,
                "box": box,
                "signal": sig,
            }

        # Caso 2: Evento FUTURO próximo
        next_ev = upcoming[0]
        m_to = next_ev["minutes_to_event"]

        # Subfase 2A: T - 15 min a T - 0 min -> Congelamiento Total + Foto de la Caja Pre-Noticia
        if m_to <= 15.0:
            box = self._compute_pre_news_box(gold_m1, minutes_since_release=0.0)
            return {
                "active": True,
                "phase": "LIQUIDITY_BOX_LOCK",
                "phase_label_es": (
                    f"Caja Pre-Noticia Armada ({next_ev['title']} en {m_to:.0f} min): "
                    f"entradas congeladas y protegiendo liquidez [{box['low']:.2f} – {box['high']:.2f}]."
                    if box
                    else f"Congelamiento Pre-Noticia ({next_ev['title']} en {m_to:.0f} min): cero entradas antes del anuncio."
                ),
                "block_standard_entries": True,
                "require_high_adx_pre_event": True,
                "protect_open_profits_now": m_to <= 5.0,
                "event_title": next_ev["title"],
                "minutes_to_event": m_to,
                "spread_ok": spread_ok,
                "spread_pips": spread_pips,
                "box": box,
                "signal": None,
            }

        # Subfase 2B: T - 240 min a T - 15 min -> Escudo Anti-Licuadora Pre-Evento (4 horas previas a FOMC/CPI)
        if m_to <= 240.0 and next_ev["is_major"]:
            return {
                "active": True,
                "phase": "PRE_EVENT_CHOP_SHIELD",
                "phase_label_es": (
                    f"Víspera de {next_ev['title']} (faltan {int(m_to // 60)}h {int(m_to % 60)}m): "
                    f"Escudo Anti-Licuadora activo (exige ADX >= 20 y tendencia limpia)."
                ),
                "block_standard_entries": False,
                "require_high_adx_pre_event": True,
                "protect_open_profits_now": False,
                "event_title": next_ev["title"],
                "minutes_to_event": m_to,
                "spread_ok": spread_ok,
                "spread_pips": spread_pips,
                "box": None,
                "signal": None,
            }

        return {
            "active": False,
            "phase": "NORMAL_MARKET",
            "phase_label_es": f"Próximo evento: {next_ev['title']} en {int(m_to // 60)}h {int(m_to % 60)}m.",
            "block_standard_entries": False,
            "require_high_adx_pre_event": False,
            "protect_open_profits_now": False,
            "event_title": next_ev["title"],
            "minutes_to_event": m_to,
            "spread_ok": spread_ok,
            "spread_pips": spread_pips,
            "box": None,
            "signal": None,
        }

    @staticmethod
    def _compute_pre_news_box(
        gold_m1: Optional[pd.DataFrame],
        minutes_since_release: float = 0.0,
    ) -> Optional[Dict[str, float]]:
        """
        Extrae el Techo y Piso de la Caja Pre-Noticia usando las ~40 velas M1 inmediatamente
        anteriores al minuto del anuncio (`T - 42m` a `T - 2m`), excluyendo las velas posteriores al impacto.
        """
        if gold_m1 is None or len(gold_m1) < 18:
            return None
        n = len(gold_m1)
        post_bars = max(0, int(round(minutes_since_release)) + 2)
        end_idx = max(10, n - post_bars)
        start_idx = max(0, end_idx - 42)
        pre_slice = gold_m1.iloc[start_idx:end_idx]
        if len(pre_slice) < 8:
            pre_slice = gold_m1.iloc[: max(8, n // 2)]

        hi = float(pre_slice["high"].astype(float).max())
        lo = float(pre_slice["low"].astype(float).min())
        if not (math.isfinite(hi) and math.isfinite(lo) and hi > lo > 0):
            return None

        post_slice = gold_m1.iloc[end_idx:] if end_idx < n else gold_m1.tail(2)
        post_hi = float(post_slice["high"].astype(float).max()) if len(post_slice) > 0 else hi
        post_lo = float(post_slice["low"].astype(float).min()) if len(post_slice) > 0 else lo

        return {
            "high": round(hi, 2),
            "low": round(lo, 2),
            "mid": round((hi + lo) * 0.5, 2),
            "span": round(hi - lo, 2),
            "post_peak_high": round(post_hi, 2),
            "post_trough_low": round(post_lo, 2),
            "swept_high": bool(post_hi > hi),
            "swept_low": bool(post_lo < lo),
        }

    def _evaluate_post_news_triggers(
        self,
        *,
        event: Dict[str, Any],
        mins_since: float,
        box: Optional[Dict[str, float]],
        gold_m1: Optional[pd.DataFrame],
        tick: Dict[str, Any],
        tick_flow: Dict[str, Any],
        liq: Dict[str, Any],
        lead_lag: Dict[str, Any],
    ) -> Dict[str, Any]:
        if not box or gold_m1 is None or len(gold_m1) < 15:
            return {"approved": False, "wait_reason_es": "Sin caja M1 suficiente para validar absorción post-noticia."}

        last_closed = gold_m1.iloc[-2] if len(gold_m1) >= 3 else gold_m1.iloc[-1]
        c_open = float(last_closed["open"])
        c_high = float(last_closed["high"])
        c_low = float(last_closed["low"])
        c_close = float(last_closed["close"])
        c_range = max(0.05, c_high - c_low)
        upper_wick_ratio = (c_high - max(c_open, c_close)) / c_range
        lower_wick_ratio = (min(c_open, c_close) - c_low) / c_range

        cur_px = _sf(liq.get("current_price"), c_close)
        ema9_m1 = _sf(liq.get("ema9_m1"), cur_px)
        ema21_m1 = _sf(liq.get("ema21_m1"), cur_px)
        atr_m1 = max(_sf(liq.get("atr_m1"), 1.8), 0.35)
        atr_m5 = max(_sf(liq.get("atr_m5"), atr_m1 * 1.8), 0.80)
        er_m1 = _sf(liq.get("kaufman_er_m1"), 0.30)
        delta = _sf(tick_flow.get("tick_delta_pct"), 0.0)

        dxy_z3 = _sf(lead_lag.get("dxy_z_3m"), 0.0)
        yield_z3 = _sf(lead_lag.get("yield_z_3m"), 0.0)
        pressure = _sf(lead_lag.get("macro_fair_pressure"), 0.0)

        box_hi = box["high"]
        box_lo = box["low"]
        post_hi = box["post_peak_high"]
        post_lo = box["post_trough_low"]
        sweep_min = max(0.20 * atr_m1, 0.60)

        # =====================================================================
        # GATILLO 1: FOMC_JUDAS_TRAP_REVERSAL (Falso Barrido Desmentido por DXY/Bonos)
        # =====================================================================
        # 1A) Trampa de Judas Alcista -> VENTA DE ALTA CERTEZA (barrió techo pre-noticia, DXY/Bonos suben y Oro vuelve bajo box_hi)
        if (
            post_hi >= box_hi + sweep_min
            and c_close < box_hi
            and cur_px < box_hi
            and (c_close < c_open or upper_wick_ratio >= 0.32)
            and pressure <= -26.0
            and (dxy_z3 >= 0.35 or yield_z3 >= 0.40)
            and delta <= -10.0
        ):
            # Evitar entrar si ya cayó demasiado lejos del techo de la caja (exigir cercanía razonable al giro)
            if (box_hi - cur_px) <= 1.65 * atr_m5:
                cert = min(97, 90 + int(min(5.0, abs(pressure) / 14.0)) + (2 if upper_wick_ratio >= 0.40 else 0))
                sl_anchor = max(post_hi, c_high) + (0.20 * atr_m5)
                return {
                    "approved": True,
                    "action": "SELL",
                    "setup_name": "FOMC_JUDAS_TRAP_REVERSAL",
                    "certainty_score": cert,
                    "structural_sl_anchor": round(sl_anchor, 2),
                    "runner_mode": True,
                    "tp_ratio": 3.20,
                    "summary_es": (
                        f"Trampa de Judas Cazadora SELL ({cert}% certeza): falso barrido sobre techo pre-noticia "
                        f"({box_hi:.2f} -> {post_hi:.2f}) desmentido por fortaleza real de DXY/Bonos (Presión {pressure:+.1f})."
                    ),
                }

        # 1B) Trampa de Judas Bajista -> COMPRA DE ALTA CERTEZA (barrió piso pre-noticia, DXY/Bonos caen y Oro recupera box_lo)
        if (
            post_lo <= box_lo - sweep_min
            and c_close > box_lo
            and cur_px > box_lo
            and (c_close > c_open or lower_wick_ratio >= 0.32)
            and pressure >= 26.0
            and (dxy_z3 <= -0.35 or yield_z3 <= -0.40)
            and delta >= 10.0
        ):
            if (cur_px - box_lo) <= 1.65 * atr_m5:
                cert = min(97, 90 + int(min(5.0, abs(pressure) / 14.0)) + (2 if lower_wick_ratio >= 0.40 else 0))
                sl_anchor = min(post_lo, c_low) - (0.20 * atr_m5)
                return {
                    "approved": True,
                    "action": "BUY",
                    "setup_name": "FOMC_JUDAS_TRAP_REVERSAL",
                    "certainty_score": cert,
                    "structural_sl_anchor": round(sl_anchor, 2),
                    "runner_mode": True,
                    "tp_ratio": 3.20,
                    "summary_es": (
                        f"Trampa de Judas Cazadora BUY ({cert}% certeza): falso barrido bajo piso pre-noticia "
                        f"({box_lo:.2f} -> {post_lo:.2f}) desmentido por caída real de DXY/Bonos (Presión {pressure:+.1f})."
                    ),
                }

        # =====================================================================
        # GATILLO 2: FOMC_SECOND_WAVE_PULLBACK (Ruptura Genuina + Primer Micro-Pullback)
        # =====================================================================
        dist_ema9_atr = abs(cur_px - ema9_m1) / atr_m1

        # 2A) Segunda Ola Alcista (Oro rompió box_hi + DXY/Bonos caen + eficiencia limpia + precio en micro-pullback, NO en punta)
        if cur_px > box_hi and c_close > box_hi and pressure >= 34.0 and (dxy_z3 <= -0.35 or yield_z3 <= -0.35):
            if dist_ema9_atr > 1.35:
                return {
                    "approved": False,
                    "wait_reason_es": (
                        f"Ruptura alcista post-{event['title']} detectada, pero vela extendida ({dist_ema9_atr:.2f}x ATR de EMA9 M1): "
                        f"esperando micro-retroceso para no comprar la punta."
                    ),
                }
            near_retest = (cur_px - box_hi) <= 1.15 * atr_m5 or dist_ema9_atr <= 0.95
            if near_retest and er_m1 >= 0.28 and cur_px >= ema21_m1 and c_close > c_open and delta >= 11.0:
                cert = min(96, 89 + int(min(5.0, abs(pressure) / 15.0)) + (2 if er_m1 >= 0.42 else 0))
                sl_anchor = min(c_low, max(box_lo, box_hi - 0.55 * atr_m5)) - 0.15 * atr_m5
                return {
                    "approved": True,
                    "action": "BUY",
                    "setup_name": "FOMC_SECOND_WAVE_PULLBACK",
                    "certainty_score": cert,
                    "structural_sl_anchor": round(sl_anchor, 2),
                    "runner_mode": True,
                    "tp_ratio": 3.25,
                    "summary_es": (
                        f"Segunda Ola Institucional BUY ({cert}% certeza): ruptura confirmada sobre caja pre-noticia ({box_hi:.2f}) "
                        f"+ micro-pullback a EMA9 M1 con DXY/Bonos cayendo (Presión {pressure:+.1f})."
                    ),
                }

        # 2B) Segunda Ola Bajista (Oro rompió box_lo + DXY/Bonos suben + eficiencia limpia + micro-rebote a EMA9/box_lo)
        if cur_px < box_lo and c_close < box_lo and pressure <= -34.0 and (dxy_z3 >= 0.35 or yield_z3 >= 0.35):
            if dist_ema9_atr > 1.35:
                return {
                    "approved": False,
                    "wait_reason_es": (
                        f"Ruptura bajista post-{event['title']} detectada, pero vela extendida ({dist_ema9_atr:.2f}x ATR de EMA9 M1): "
                        f"esperando micro-rebote para no vender la punta."
                    ),
                }
            near_retest = (box_lo - cur_px) <= 1.15 * atr_m5 or dist_ema9_atr <= 0.95
            if near_retest and er_m1 >= 0.28 and cur_px <= ema21_m1 and c_close < c_open and delta <= -11.0:
                cert = min(96, 89 + int(min(5.0, abs(pressure) / 15.0)) + (2 if er_m1 >= 0.42 else 0))
                sl_anchor = max(c_high, min(box_hi, box_lo + 0.55 * atr_m5)) + 0.15 * atr_m5
                return {
                    "approved": True,
                    "action": "SELL",
                    "setup_name": "FOMC_SECOND_WAVE_PULLBACK",
                    "certainty_score": cert,
                    "structural_sl_anchor": round(sl_anchor, 2),
                    "runner_mode": True,
                    "tp_ratio": 3.25,
                    "summary_es": (
                        f"Segunda Ola Institucional SELL ({cert}% certeza): ruptura confirmada bajo caja pre-noticia ({box_lo:.2f}) "
                        f"+ micro-rebote agotado en EMA9 M1 con DXY/Bonos subiendo (Presión {pressure:+.1f})."
                    ),
                }

        return {
            "approved": False,
            "wait_reason_es": (
                f"Caja [{box_lo:.2f} – {box_hi:.2f}] bajo vigilancia post-{event['title']}: "
                f"esperando ruptura + micro-pullback o reversión de Trampa de Judas con confirmación DXY (Presión {pressure:+.1f})."
            ),
        }

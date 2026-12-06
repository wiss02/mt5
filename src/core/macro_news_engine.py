import logging
import threading
import time
import warnings
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests

warnings.filterwarnings("ignore", message=".*inplace keyword in DataFrame.*")

try:
    import yfinance as yf
except ImportError:
    yf = None

logger = logging.getLogger(__name__)


class MacroNewsEngine:
    """
    Motor Institucional de Correlaciones Macroeconómicas y Calendario de Noticias.
    Monitorea en tiempo real (con caché ultrarrápido de 60s):
      - DXY (Índice del Dólar: DX-Y.NYB / fallback UUP)
      - US10Y (Rendimiento del Bono del Tesoro EE.UU. a 10 Años: ^TNX)
      - VIX (Índice de Volatilidad y Miedo: ^VIX)
      - Calendario Macroeconómico (ForexFactory JSON feed) y titulares de Oro (GC=F)
    Calcula el sesgo macro institucional para XAUUSD (Oro) y pares Forex.
    """

    CALENDAR_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"

    HIGH_IMPACT_KEYWORDS = (
        "CPI",
        "NFP",
        "Non-Farm",
        "FOMC",
        "Powell",
        "Fed",
        "Interest Rate",
        "PCE",
        "Unemployment",
        "Retail Sales",
        "GDP",
        "ISM",
        "PPI",
        "ADP",
        "Jobless Claims",
        "Jackson Hole",
        "Treasury",
        "Inflation",
        "Geopolit",
        "War",
        "Tariff",
    )

    GOLD_BULLISH_NEWS_KEYWORDS = (
        "gold rises",
        "gold surges",
        "gold climbs",
        "safe haven",
        "safe-haven",
        "rate cut",
        "dovish",
        "geopolitical",
        "middle east",
        "central bank buying",
        "weaker dollar",
        "yields fall",
        "yields drop",
        "recession fear",
    )

    GOLD_BEARISH_NEWS_KEYWORDS = (
        "gold falls",
        "gold drops",
        "gold slides",
        "rate hike",
        "hawkish",
        "stronger dollar",
        "yields rise",
        "yields jump",
        "hot inflation",
        "strong jobs",
        "profit taking",
    )

    def __init__(self, cache_ttl_seconds: int = 60, calendar_ttl_seconds: int = 600):
        self.cache_ttl_seconds = max(10, int(cache_ttl_seconds))
        self.calendar_ttl_seconds = max(60, int(calendar_ttl_seconds))
        self._lock = threading.Lock()
        self._cached_base_snapshot: Optional[Dict[str, Any]] = None
        self._cache_timestamp: float = 0.0
        self._cached_calendar_raw: Optional[List[Dict[str, Any]]] = None
        self._calendar_cache_timestamp: float = 0.0
        self._cached_headlines: List[str] = []
        self._headlines_cache_timestamp: float = 0.0

    # -------------------------------------------------------------------------
    # Obtención de datos de mercado (DXY, US10Y, VIX)
    # -------------------------------------------------------------------------
    def _fetch_ticker_metrics(self, tickers: List[str]) -> Optional[Tuple[float, float, float]]:
        """
        Obtiene (precio_actual, cambio_pct_dia, tendencia_intradia_pct) para el primer ticker válido.
        No lanza excepciones.
        """
        if yf is None:
            return None

        for ticker_symbol in tickers:
            try:
                tk = yf.Ticker(ticker_symbol)
                hist_daily = tk.history(period="5d", interval="1d", auto_adjust=False)
                if hist_daily is None or hist_daily.empty or "Close" not in hist_daily.columns:
                    continue

                closes = hist_daily["Close"].dropna()
                if len(closes) < 1:
                    continue

                current_price = float(closes.iloc[-1])
                if len(closes) >= 2:
                    prev_close = float(closes.iloc[-2])
                else:
                    opens = hist_daily["Open"].dropna() if "Open" in hist_daily.columns else closes
                    prev_close = float(opens.iloc[-1]) if len(opens) > 0 else current_price

                if prev_close <= 0:
                    prev_close = current_price

                change_pct = ((current_price - prev_close) / prev_close) * 100.0 if prev_close else 0.0

                # Intenta refinar con velas intradía de 15m para medir impulso reciente
                intraday_pct = change_pct
                try:
                    hist_intra = tk.history(period="1d", interval="15m", auto_adjust=False)
                    if hist_intra is not None and not hist_intra.empty and "Close" in hist_intra.columns:
                        intra_closes = hist_intra["Close"].dropna()
                        if len(intra_closes) >= 2:
                            current_price = float(intra_closes.iloc[-1])
                            change_pct = ((current_price - prev_close) / prev_close) * 100.0 if prev_close else 0.0
                            lookback_idx = max(0, len(intra_closes) - 5)  # ~1 hora
                            ref_price = float(intra_closes.iloc[lookback_idx])
                            if ref_price > 0:
                                intraday_pct = ((current_price - ref_price) / ref_price) * 100.0
                except Exception:
                    pass

                return (round(current_price, 4), round(change_pct, 3), round(intraday_pct, 3))
            except Exception as exc:
                logger.debug(f"Fallo consultando ticker {ticker_symbol}: {exc}")
                continue

        return None

    def _analyze_dxy(self) -> Dict[str, Any]:
        """Analiza el Índice del Dólar (DXY: DX-Y.NYB, fallback UUP)."""
        default_dxy = {
            "price": 0.0,
            "change_pct": 0.0,
            "trend": "FLAT",
            "gold_effect": "NEUTRAL",
        }
        metrics = self._fetch_ticker_metrics(["DX-Y.NYB", "UUP"])
        if metrics is None:
            return default_dxy

        price, change_pct, intraday_pct = metrics
        effective_move = (change_pct * 0.7) + (intraday_pct * 0.3)

        if effective_move >= 0.12 or change_pct >= 0.15:
            trend = "BULLISH"
            gold_effect = "BEARISH"
        elif effective_move <= -0.12 or change_pct <= -0.15:
            trend = "BEARISH"
            gold_effect = "BULLISH"
        else:
            trend = "FLAT"
            gold_effect = "NEUTRAL"

        return {
            "price": round(float(price), 2),
            "change_pct": round(float(change_pct), 2),
            "trend": trend,
            "gold_effect": gold_effect,
        }

    def _analyze_us10y(self) -> Dict[str, Any]:
        """Analiza el Rendimiento de Bonos del Tesoro EE.UU. a 10 Años (^TNX)."""
        default_us10y = {
            "yield_pct": 0.0,
            "change_pct": 0.0,
            "trend": "FLAT",
            "gold_effect": "NEUTRAL",
        }
        metrics = self._fetch_ticker_metrics(["^TNX"])
        if metrics is None:
            return default_us10y

        raw_level, change_pct, intraday_pct = metrics
        # ^TNX suele cotizar como 43.50 (=4.35%) o directamente ~4.35% según el feed
        yield_pct = raw_level / 10.0 if raw_level > 15.0 else raw_level
        effective_move = (change_pct * 0.7) + (intraday_pct * 0.3)

        if effective_move >= 0.35 or change_pct >= 0.45:
            trend = "BULLISH"
            gold_effect = "BEARISH"
        elif effective_move <= -0.35 or change_pct <= -0.45:
            trend = "BEARISH"
            gold_effect = "BULLISH"
        else:
            trend = "FLAT"
            gold_effect = "NEUTRAL"

        return {
            "yield_pct": round(float(yield_pct), 3),
            "change_pct": round(float(change_pct), 2),
            "trend": trend,
            "gold_effect": gold_effect,
        }

    def _analyze_vix(self) -> Dict[str, Any]:
        """Analiza el Índice de Volatilidad VIX (^VIX) y la demanda de refugio seguro."""
        default_vix = {
            "level": 0.0,
            "change_pct": 0.0,
            "regime": "NORMAL",
            "gold_effect": "NEUTRAL",
        }
        metrics = self._fetch_ticker_metrics(["^VIX"])
        if metrics is None:
            return default_vix

        level, change_pct, _ = metrics
        if level <= 0:
            return default_vix

        if level < 15.0:
            regime = "CALM"
            gold_effect = "BEARISH" if change_pct < -2.0 else "NEUTRAL"
        elif level <= 22.0:
            regime = "NORMAL"
            gold_effect = "BULLISH" if change_pct >= 4.0 else "NEUTRAL"
        else:
            regime = "FEAR_SAFE_HAVEN"
            gold_effect = "BULLISH"

        return {
            "level": round(float(level), 2),
            "change_pct": round(float(change_pct), 2),
            "regime": regime,
            "gold_effect": gold_effect,
        }

    # -------------------------------------------------------------------------
    # Calendario Económico y Noticias
    # -------------------------------------------------------------------------
    def _fetch_calendar_raw(self) -> List[Dict[str, Any]]:
        """Consulta el calendario económico semanal con caché para evitar rate-limits."""
        now = time.time()
        if (
            self._cached_calendar_raw is not None
            and (now - self._calendar_cache_timestamp) < self.calendar_ttl_seconds
        ):
            return self._cached_calendar_raw

        try:
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) InstitutionalMacroEngine/1.0",
                "Accept": "application/json",
            }
            resp = requests.get(self.CALENDAR_URL, headers=headers, timeout=4)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, list):
                    self._cached_calendar_raw = data
                    self._calendar_cache_timestamp = now
                    return data
        except Exception as exc:
            logger.debug(f"No se pudo obtener calendario económico externo: {exc}")

        return self._cached_calendar_raw or []

    def _fetch_gold_headlines(self) -> List[str]:
        """Obtiene titulares recientes de futuros del Oro (GC=F) desde yfinance."""
        now = time.time()
        if self._cached_headlines and (now - self._headlines_cache_timestamp) < 300:
            return self._cached_headlines

        if yf is None:
            return []

        headlines: List[str] = []
        try:
            tk = yf.Ticker("GC=F")
            news_items = getattr(tk, "news", None) or []
            for item in news_items[:8]:
                if not isinstance(item, dict):
                    continue
                title = item.get("title")
                if not title and isinstance(item.get("content"), dict):
                    title = item["content"].get("title")
                if title and isinstance(title, str):
                    clean_title = title.strip()
                    if clean_title and clean_title not in headlines:
                        headlines.append(clean_title)
        except Exception as exc:
            logger.debug(f"No se pudieron obtener titulares de GC=F: {exc}")

        if headlines:
            self._cached_headlines = headlines
            self._headlines_cache_timestamp = now
        return self._cached_headlines

    def _evaluate_news_and_calendar(self) -> Dict[str, Any]:
        """
        Evalúa eventos de alto impacto en USD / Oro y titulares recientes.
        Determina status: 'CLEAR', 'CAUTION' o 'HIGH_IMPACT_BLOCK'.
        """
        calendar_data = self._fetch_calendar_raw()
        headlines = self._fetch_gold_headlines()
        now_utc = datetime.now(timezone.utc)

        high_impact_events: List[Dict[str, Any]] = []
        status = "CLEAR"
        imminent_event_titles: List[str] = []
        upcoming_caution_titles: List[str] = []

        for entry in calendar_data:
            if not isinstance(entry, dict):
                continue

            country = str(entry.get("country", "")).upper().strip()
            impact = str(entry.get("impact", "")).capitalize().strip()
            title = str(entry.get("title", "")).strip()
            date_str = str(entry.get("date", "")).strip()

            if not title or not date_str:
                continue

            is_relevant_country = country in ("USD", "ALL", "GLB", "EUR", "GBP", "JPY")
            if not is_relevant_country:
                continue

            is_keyword_match = any(kw.lower() in title.lower() for kw in self.HIGH_IMPACT_KEYWORDS)
            is_high_impact_usd = country == "USD" and (impact == "High" or (impact == "Medium" and is_keyword_match))
            is_major_global = country in ("EUR", "GBP", "JPY") and impact == "High" and is_keyword_match

            if not (is_high_impact_usd or is_major_global):
                continue

            try:
                event_dt = datetime.fromisoformat(date_str)
                if event_dt.tzinfo is None:
                    event_dt = event_dt.replace(tzinfo=timezone.utc)
                minutes_diff = (event_dt - now_utc).total_seconds() / 60.0
            except Exception:
                continue

            # Conservamos eventos entre -120 min (recién publicados) y +24 horas
            if -120.0 <= minutes_diff <= 1440.0:
                event_info = {
                    "title": title,
                    "country": country,
                    "impact": impact,
                    "date": date_str,
                    "minutes_to_event": int(round(minutes_diff)),
                    "forecast": str(entry.get("forecast", "") or ""),
                    "previous": str(entry.get("previous", "") or ""),
                }
                high_impact_events.append(event_info)

                # Bloqueo estricto si es High Impact en USD dentro de +/- 30 minutos
                if country == "USD" and impact == "High" and -30.0 <= minutes_diff <= 30.0:
                    status = "HIGH_IMPACT_BLOCK"
                    imminent_event_titles.append(f"{title} ({int(round(minutes_diff))}m)")
                elif -45.0 <= minutes_diff <= 180.0:
                    if status != "HIGH_IMPACT_BLOCK":
                        status = "CAUTION"
                    upcoming_caution_titles.append(f"{title} ({int(round(minutes_diff))}m)")

        high_impact_events.sort(key=lambda e: abs(e.get("minutes_to_event", 99999)))
        high_impact_events = high_impact_events[:8]

        # Construcción del resumen de titulares y calendario
        summary_parts: List[str] = []
        if imminent_event_titles:
            summary_parts.append(f"ALERTA ROJA MACRO (+/-30m): {', '.join(imminent_event_titles[:3])}")
        elif upcoming_caution_titles:
            summary_parts.append(f"Eventos próximos: {', '.join(upcoming_caution_titles[:3])}")
        elif high_impact_events:
            next_ev = high_impact_events[0]
            summary_parts.append(
                f"Próximo evento clave: {next_ev['title']} ({next_ev['country']}) en {next_ev['minutes_to_event']} min"
            )
        else:
            summary_parts.append("Sin eventos macroeconómicos de alto impacto inminentes en USD")

        if headlines:
            summary_parts.append(f"Titular Oro: {headlines[0]}")
            # Si un titular contiene palabras de choque geopolítico o Fed urgente y estamos en CLEAR, pasa a CAUTION
            top_joined = " | ".join(headlines[:3]).lower()
            if status == "CLEAR" and any(
                w in top_joined for w in ("breaking", "war", "emergency", "surprise", "shock", "powell")
            ):
                status = "CAUTION"

        headline_summary = " | ".join(summary_parts)

        return {
            "status": status,
            "headline_summary": headline_summary,
            "high_impact_events": high_impact_events,
        }

    # -------------------------------------------------------------------------
    # Cálculo de Score Macro e Interpretación Institucional
    # -------------------------------------------------------------------------
    def _compute_gold_macro_score(
        self,
        dxy: Dict[str, Any],
        us10y: Dict[str, Any],
        vix: Dict[str, Any],
        news: Dict[str, Any],
    ) -> Tuple[int, str]:
        """
        Calcula macro_score_for_gold de -100 (muy bajista) a +100 (muy alcista)
        y macro_bias_for_gold ('BULLISH', 'BEARISH', 'NEUTRAL').
        """
        score = 0.0

        # 1. DXY (peso hasta +/- 45 puntos): correlación inversa fuerte con XAUUSD
        dxy_change = float(dxy.get("change_pct", 0.0))
        score += max(-45.0, min(45.0, -dxy_change * 65.0))
        if dxy.get("gold_effect") == "BULLISH":
            score += 10.0
        elif dxy.get("gold_effect") == "BEARISH":
            score -= 10.0

        # 2. US10Y (peso hasta +/- 35 puntos): rendimientos reales cayendo impulsan al Oro
        us10y_change = float(us10y.get("change_pct", 0.0))
        score += max(-30.0, min(30.0, -us10y_change * 18.0))
        if us10y.get("gold_effect") == "BULLISH":
            score += 8.0
        elif us10y.get("gold_effect") == "BEARISH":
            score -= 8.0

        # 3. VIX (peso hasta +/- 20 puntos): miedo elevado activa flujo de refugio seguro hacia el Oro
        vix_regime = vix.get("regime", "NORMAL")
        vix_change = float(vix.get("change_pct", 0.0))
        if vix_regime == "FEAR_SAFE_HAVEN":
            score += 15.0 + max(0.0, min(5.0, vix_change * 0.5))
        elif vix_regime == "CALM":
            score -= 5.0
        else:
            if vix.get("gold_effect") == "BULLISH":
                score += 6.0

        # 4. Sentimiento de titulares de noticias del Oro (hasta +/- 10 puntos)
        headline_text = str(news.get("headline_summary", "")).lower()
        for kw in self.GOLD_BULLISH_NEWS_KEYWORDS:
            if kw in headline_text:
                score += 4.0
        for kw in self.GOLD_BEARISH_NEWS_KEYWORDS:
            if kw in headline_text:
                score -= 4.0

        final_score = int(round(max(-100.0, min(100.0, score))))

        if final_score >= 20:
            bias = "BULLISH"
        elif final_score <= -20:
            bias = "BEARISH"
        else:
            bias = "NEUTRAL"

        return final_score, bias

    def _build_symbol_alignment_text(
        self,
        symbol: str,
        dxy: Dict[str, Any],
        us10y: Dict[str, Any],
        vix: Dict[str, Any],
        news: Dict[str, Any],
        macro_score_for_gold: int,
        macro_bias_for_gold: str,
    ) -> str:
        """
        Construye una explicación institucional clara en español detallando cómo DXY,
        Bonos US10Y, VIX y las noticias afectan al símbolo consultado ahora mismo.
        """
        sym = (symbol or "XAUUSD").upper().strip()
        dxy_price = dxy.get("price", 0.0)
        dxy_chg = dxy.get("change_pct", 0.0)
        dxy_trend = dxy.get("trend", "FLAT")

        tnx_yield = us10y.get("yield_pct", 0.0)
        tnx_chg = us10y.get("change_pct", 0.0)
        tnx_trend = us10y.get("trend", "FLAT")

        vix_lvl = vix.get("level", 0.0)
        vix_regime = vix.get("regime", "NORMAL")

        news_status = news.get("status", "CLEAR")
        news_summary = news.get("headline_summary", "")

        dxy_desc = (
            f"DXY en {dxy_price:.2f} ({dxy_chg:+.2f}%, {dxy_trend})"
            if dxy_price > 0
            else "DXY sin cotización en línea (neutral)"
        )
        tnx_desc = (
            f"Bonos US10Y en {tnx_yield:.2f}% ({tnx_chg:+.2f}%, {tnx_trend})"
            if tnx_yield > 0
            else "Bonos US10Y sin cotización en línea (neutral)"
        )
        vix_desc = (
            f"VIX en {vix_lvl:.2f} (régimen {vix_regime})"
            if vix_lvl > 0
            else f"VIX en régimen {vix_regime}"
        )

        # Determinar impacto específico según el activo
        is_gold_or_silver = any(k in sym for k in ("XAU", "GOLD", "XAG", "SILVER", "GC"))
        if is_gold_or_silver:
            asset_effect = (
                f"Sesgo Macro para {sym}: {macro_bias_for_gold} (Score {macro_score_for_gold:+d}/100). "
                f"El efecto de DXY es {dxy.get('gold_effect', 'NEUTRAL')} y el de los rendimientos US10Y es "
                f"{us10y.get('gold_effect', 'NEUTRAL')}, con flujo de refugio VIX {vix.get('gold_effect', 'NEUTRAL')}."
            )
        elif sym.startswith("USD"):
            # Ej: USDJPY, USDCAD, USDCHF -> DXY alcista y US10Y alcista favorecen compras en USDXXX
            usd_score = -macro_score_for_gold
            usd_bias = "BULLISH" if usd_score >= 20 else ("BEARISH" if usd_score <= -20 else "NEUTRAL")
            asset_effect = (
                f"Sesgo Macro para {sym} (par con USD base): {usd_bias} (Score {usd_score:+d}/100). "
                f"Un DXY {dxy_trend} y rendimientos US10Y {tnx_trend} presionan directamente al alza/baja al dólar frente a la divisa cotizada."
            )
        elif sym.endswith("USD") or any(k in sym for k in ("EURUSD", "GBPUSD", "AUDUSD", "NZDUSD", "BTC", "ETH")):
            # Ej: EURUSD, GBPUSD -> Correlación inversa al DXY, similar en dirección al Oro frente al USD
            asset_effect = (
                f"Sesgo Macro para {sym} (cotizado en USD): {macro_bias_for_gold} (Score {macro_score_for_gold:+d}/100). "
                f"La dirección del dólar ({dxy_trend}) y de los bonos US10Y ({tnx_trend}) marca la presión institucional sobre el par."
            )
        else:
            asset_effect = (
                f"Referencia Macro General para {sym}: Sesgo Oro/USD {macro_bias_for_gold} "
                f"(Score {macro_score_for_gold:+d}/100)."
            )

        if news_status == "HIGH_IMPACT_BLOCK":
            news_clause = f"BLOQUEO POR NOTICIAS ({news_status}): Hay un evento de alto impacto en ventana de +/-30 min. {news_summary}."
        elif news_status == "CAUTION":
            news_clause = f"PRECAUCIÓN POR NOTICIAS ({news_status}): {news_summary}."
        else:
            news_clause = f"Calendario {news_status} (vía libre macro). {news_summary}."

        return f"{dxy_desc} | {tnx_desc} | {vix_desc}. {asset_effect} {news_clause}"

    # -------------------------------------------------------------------------
    # API Pública Principal
    # -------------------------------------------------------------------------
    def get_macro_snapshot(self, symbol: str = "XAUUSD") -> dict:
        """
        Devuelve una instantánea completa y serializable a JSON con las correlaciones
        institucionales (DXY, US10Y, VIX), estado de noticias y alineación macro para `symbol`.
        Usa caché de 60 segundos para respuesta ultrarrápida y nunca lanza excepciones.
        """
        now = time.time()
        base_snapshot: Optional[Dict[str, Any]] = None

        with self._lock:
            if (
                self._cached_base_snapshot is not None
                and (now - self._cache_timestamp) < self.cache_ttl_seconds
            ):
                base_snapshot = dict(self._cached_base_snapshot)

        if base_snapshot is None:
            dxy_data = {"price": 0.0, "change_pct": 0.0, "trend": "FLAT", "gold_effect": "NEUTRAL"}
            us10y_data = {"yield_pct": 0.0, "change_pct": 0.0, "trend": "FLAT", "gold_effect": "NEUTRAL"}
            vix_data = {"level": 0.0, "change_pct": 0.0, "regime": "NORMAL", "gold_effect": "NEUTRAL"}
            news_data = {
                "status": "CLEAR",
                "headline_summary": "Sin eventos macroeconómicos de alto impacto inminentes en USD",
                "high_impact_events": [],
            }

            try:
                with ThreadPoolExecutor(max_workers=4) as executor:
                    fut_dxy = executor.submit(self._analyze_dxy)
                    fut_us10y = executor.submit(self._analyze_us10y)
                    fut_vix = executor.submit(self._analyze_vix)
                    fut_news = executor.submit(self._evaluate_news_and_calendar)

                    for fut, target_name in (
                        (fut_dxy, "dxy"),
                        (fut_us10y, "us10y"),
                        (fut_vix, "vix"),
                        (fut_news, "news"),
                    ):
                        try:
                            res = fut.result(timeout=6)
                            if target_name == "dxy" and isinstance(res, dict):
                                dxy_data = res
                            elif target_name == "us10y" and isinstance(res, dict):
                                us10y_data = res
                            elif target_name == "vix" and isinstance(res, dict):
                                vix_data = res
                            elif target_name == "news" and isinstance(res, dict):
                                news_data = res
                        except Exception as exc:
                            logger.debug(f"Timeout o error en sub-tarea macro ({target_name}): {exc}")
            except Exception as exc:
                logger.debug(f"Error general ejecutando pool de MacroNewsEngine: {exc}")

            macro_score, macro_bias = self._compute_gold_macro_score(
                dxy=dxy_data,
                us10y=us10y_data,
                vix=vix_data,
                news=news_data,
            )

            base_snapshot = {
                "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "dxy": dxy_data,
                "us10y": us10y_data,
                "vix": vix_data,
                "news": news_data,
                "macro_score_for_gold": int(macro_score),
                "macro_bias_for_gold": str(macro_bias),
            }

            with self._lock:
                self._cached_base_snapshot = dict(base_snapshot)
                self._cache_timestamp = time.time()

        alignment_text = self._build_symbol_alignment_text(
            symbol=symbol,
            dxy=base_snapshot["dxy"],
            us10y=base_snapshot["us10y"],
            vix=base_snapshot["vix"],
            news=base_snapshot["news"],
            macro_score_for_gold=base_snapshot["macro_score_for_gold"],
            macro_bias_for_gold=base_snapshot["macro_bias_for_gold"],
        )

        result = {
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "dxy": dict(base_snapshot["dxy"]),
            "us10y": dict(base_snapshot["us10y"]),
            "vix": dict(base_snapshot["vix"]),
            "news": {
                "status": base_snapshot["news"]["status"],
                "headline_summary": base_snapshot["news"]["headline_summary"],
                "high_impact_events": list(base_snapshot["news"]["high_impact_events"]),
            },
            "macro_score_for_gold": int(base_snapshot["macro_score_for_gold"]),
            "macro_bias_for_gold": str(base_snapshot["macro_bias_for_gold"]),
            "symbol_macro_alignment": alignment_text,
        }
        return result

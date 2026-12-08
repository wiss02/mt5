"""Acceso serializado y de solo lectura al conector MT5 del panel.

La API de MetaTrader5 mantiene una conexión global por proceso. Compartimos un
único servicio entre sesiones del panel para evitar cambios concurrentes de
terminal dentro del proceso; no se realizan operaciones de trading aquí.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from math import isfinite
from threading import RLock
from time import monotonic
from uuid import uuid4

import MetaTrader5 as mt5

from src.core.mt5_connector import MT5Connector, TERMINAL_CONFIGS
from src.core.market_clock import feed_offset, quote_freshness
from src.core.risk_calculator import SYMBOL_ALIASES, RiskCalculator, _is_valid_broker_variant
from src.core.structure_change import analyze_quote_structure


CORE_ASSET_GROUPS = (
    ("XAUUSD", "GOLD"),
    ("NAS100", "USTEC", "US100", "NDX100"),
    ("USOIL", "XTIUSD", "USOUSD", "CL-OIL"),
    ("EURUSD",),
    ("GBPUSD",),
    ("USDJPY",),
    ("BTCUSD",),
)


def account_kind(trade_mode: int) -> str:
    """Describe el tipo informado por el servidor, no por la ruta elegida."""
    return {
        mt5.ACCOUNT_TRADE_MODE_DEMO: "DEMO",
        mt5.ACCOUNT_TRADE_MODE_CONTEST: "CONCURSO",
        mt5.ACCOUNT_TRADE_MODE_REAL: "REAL",
    }.get(trade_mode, "DESCONOCIDO")


def rank_catalog(items, now: datetime, offset: timedelta) -> dict:
    rows = []
    excluded = {"untradable": 0, "invalid_quote": 0, "stale": 0}
    for item in items:
        if (item.trade_mode not in (mt5.SYMBOL_TRADE_MODE_FULL, mt5.SYMBOL_TRADE_MODE_LONGONLY,
                                    mt5.SYMBOL_TRADE_MODE_SHORTONLY)
                or (item.trade_mode == mt5.SYMBOL_TRADE_MODE_LONGONLY and RiskCalculator.is_oil_symbol(item.name))):
            excluded["untradable"] += 1
            continue
        bid, ask = item.bid, item.ask
        if not (isfinite(bid) and isfinite(ask) and 0 < bid <= ask and item.time > 0):
            excluded["invalid_quote"] += 1
            continue
        quote_time = datetime.fromtimestamp(item.time, timezone.utc) - offset
        if quote_freshness(quote_time, now)[0] != "Reciente":
            excluded["stale"] += 1
            continue
        rows.append({"symbol": item.name, "bid": bid, "ask": ask,
                     "spread_bps": (ask - bid) / ((ask + bid) / 2) * 10000})
    rows.sort(key=lambda r: (r["spread_bps"], r["symbol"]))
    return {"total": len(items), "rows": rows, "excluded": excluded}


def resolve_catalog_symbol(target: str | None, names: list[str], prefer_cent: bool = False) -> str | None:
    """Resuelve un alias (ej. NAS100, USOIL, XAUUSD) al nombre exacto del catálogo del broker."""
    if not target or not names:
        return None
    available = set(names)
    if target in available and not (prefer_cent and not target.lower().endswith((".sc", ".pc"))):
        return target

    clean = target.upper()
    for suf in (".SC", ".PC", ".R", ".M", ".PRO", ".ECN", "+"):
        if len(clean) > 5 and clean.endswith(suf):
            clean = clean[: -len(suf)]
            break

    prefixes = SYMBOL_ALIASES.get(clean, [clean])
    candidates: list[tuple[int, int, int, str]] = []
    for idx, pref in enumerate(prefixes):
        for name in names:
            if _is_valid_broker_variant(name, pref):
                is_cent = name.lower().endswith((".sc", ".pc"))
                exact = name.upper() == pref.upper()
                rank = (0 if is_cent else 1) if prefer_cent else (0 if exact else (1 if not is_cent else 2))
                candidates.append((rank, idx, len(name), name))
    if candidates:
        candidates.sort()
        return candidates[0][3]
    return target if target in available else None


def suggested_symbols(names: list[str], limit: int = 7, prefer_cent: bool = False) -> list[str]:
    """Resuelve los 7 activos institucionales principales adaptados a los sufijos del broker."""
    chosen: list[str] = []
    for group in CORE_ASSET_GROUPS:
        match = None
        for alias in group:
            match = resolve_catalog_symbol(alias, names, prefer_cent=prefer_cent)
            if match:
                break
        if match and match not in chosen:
            chosen.append(match)
        if len(chosen) == limit:
            break
    return chosen or names[:limit]


class MT5ReadService:
    def __init__(self) -> None:
        self._lock = RLock()
        self.connector = MT5Connector()
        self.revision = 0
        self.last_message = "Selecciona un terminal y conecta para ver datos de MT5."
        self._symbols: list[str] = []
        self._symbols_checked = 0.0
        self._account_key = None
        self._account_context = None
        self._radar_context = None
        self._radar_seen = set()

    def scan_catalog_batch(self) -> dict:
        """Recorre el catálogo por rondas, priorizando el spread entre los pendientes."""
        with self._lock:
            radar = self.spread_radar()
            context = radar["account_context"]
            names = [row["symbol"] for row in radar["rows"]]
            if context != self._radar_context:
                self._radar_seen.clear()
                self._radar_context = context
            self._radar_seen.intersection_update(names)
            pending = [name for name in names if name not in self._radar_seen]
            if not pending:
                self._radar_seen.clear()
                pending = names
            candidates = []
            unavailable = 0
            batch = pending[:12]
            for name in batch:
                try:
                    result = self.symbol_structure(name)
                    if result["account_context"] != context:
                        raise ValueError("Cambió la cuenta durante el barrido.")
                    structure = result["structure"]
                    if structure["state"] == "SIN_DATOS":
                        unavailable += 1
                    elif structure["state"] in ("CONFIRMADO", "RUPTURA"):
                        candidates.append({"symbol": name, "spread_atr_pct": result.get("spread_atr_pct"), **structure})
                except (ValueError, OSError, OverflowError, RuntimeError):
                    unavailable += 1
            self._radar_seen.update(batch)
            return {"eligible": len(names), "reviewed": len(batch), "covered": len(self._radar_seen),
                    "unavailable": unavailable, "candidates": candidates}

    def connect(self, mode: str) -> bool:
        with self._lock:
            if mode not in TERMINAL_CONFIGS:
                self.last_message = "Terminal no válido."
                return False
            try:
                success = self.connector.connect(mode)
                if not success:
                    # El conector puede inicializar MT5 y fallar al consultar la cuenta.
                    mt5.shutdown()
                    self.last_message = (
                        getattr(self.connector, "last_error_message", "")
                        or "No se pudo conectar. Comprueba el terminal y la sesión de MT5."
                    )
                else:
                    self.last_message = "Terminal conectado."
            except Exception:
                mt5.shutdown()
                self.connector.is_connected = False
                self.last_message = "No se pudo conectar. Comprueba el terminal y la sesión de MT5."
                success = False
            self._symbols = []
            self._symbols_checked = 0.0
            self.revision += 1
            return success

    def disconnect(self) -> None:
        with self._lock:
            self.connector.disconnect()
            self._symbols = []
            self._symbols_checked = 0.0
            self.revision += 1
            self.last_message = "Terminal desconectado."

    def status(self) -> dict:
        with self._lock:
            result = {
                "connected": False,
                "terminal_mode": self.connector.active_mode,
                "message": self.last_message,
                "revision": self.revision,
            }
            if not self.connector.is_connected:
                self._account_key = self._account_context = None
                return result
            terminal = mt5.terminal_info()
            info = mt5.account_info()
            if not terminal or not terminal.connected or not info:
                self._account_key = self._account_context = None
                result["message"] = "MT5 no está conectado al servidor o no devuelve datos de cuenta."
                return result
            key = (self.revision, info.server, info.login)
            if key != self._account_key:
                self._account_key = key
                self._account_context = uuid4().hex
                self._symbols = []
            broker = f"{info.server} {getattr(info, 'company', '')}"
            result.update(
                connected=True,
                account_context=self._account_context,
                broker_clock_offset_sec=int(feed_offset(broker, datetime.now(timezone.utc)).total_seconds()),
                account_kind=account_kind(info.trade_mode),
                account={
                    "login": info.login,
                    "server": info.server,
                    "currency": info.currency,
                    "leverage": info.leverage,
                    "balance": info.balance,
                    "equity": info.equity,
                    "free_margin": info.margin_free,
                    "margin": info.margin,
                    "margin_level": info.margin_level,
                    "floating_profit": info.profit,
                    "algo_trading_enabled": bool(getattr(terminal, "trade_allowed", True)),
                },
            )
            return result

    def symbols(self) -> list[str]:
        with self._lock:
            if not self.status()["connected"]:
                return []
            if not self._symbols or monotonic() - self._symbols_checked > 60:
                items = mt5.symbols_get()
                if items is not None:
                    self._symbols = sorted({item.name for item in items})
                self._symbols_checked = monotonic()
            return self._symbols.copy()

    def spread_radar(self) -> dict:
        """Una consulta de catálogo para todas las cotizaciones, sin suscribir símbolos."""
        with self._lock:
            status = self.status()
            items = mt5.symbols_get() if status["connected"] else ()
            if items is None:
                raise ValueError("MT5 no devolvió el catálogo de esta cuenta.")
            now = datetime.now(timezone.utc)
            offset = timedelta(seconds=status.get("broker_clock_offset_sec", 0))
            return {"connected": status["connected"], "account_context": status.get("account_context"),
                    "captured_at": now.isoformat(), **rank_catalog(items, now, offset)}

    def symbol_structure(self, symbol: str) -> dict:
        with self._lock:
            status = self.status()
            if not status["connected"]:
                raise ValueError("Conecta el terminal para leer su estructura.")
            if symbol not in self.symbols():
                raise ValueError("El símbolo debe coincidir con el catálogo de la cuenta conectada.")
            info_before = mt5.symbol_info(symbol)
            was_visible = bool(getattr(info_before, "visible", True)) if info_before else True
            try:
                tick = self.connector.get_symbol_tick(symbol)
                offset = timedelta(seconds=status["broker_clock_offset_sec"])
                if (not tick or not (0 < tick["bid"] <= tick["ask"] and isfinite(tick["ask"]))
                        or quote_freshness(tick["time"] - offset)[0] != "Reciente"):
                    raise ValueError("El símbolo carece de cotización reciente y válida en esta cuenta.")
                m15 = self.connector.get_ohlcv(symbol, "M15", 80)
                m5 = self.connector.get_ohlcv(symbol, "M5", 80)
                return {"symbol": symbol, "account_context": status["account_context"],
                        **analyze_quote_structure(m15, m5, tick)}
            finally:
                # Evitar inflar MarketWatch con cientos de pares exóticos del radar secundario
                is_core = any(_is_valid_broker_variant(symbol, a) for g in CORE_ASSET_GROUPS for a in g)
                if not was_visible and not is_core:
                    pos = mt5.positions_get(symbol=symbol)
                    if not pos:
                        mt5.symbol_select(symbol, False)

    def dashboard(self, watch: list[str] | None, focus: str | None, timeframe: str) -> dict:
        """Resuelve los símbolos del terminal activo y toma una captura consistente."""
        with self._lock:
            st = self.status()
            prefer_cent = (st.get("account", {}) or {}).get("currency", "").upper() == "USC"
            names = self.symbols()
            available = set(names)
            if watch is None:
                selected = suggested_symbols(names, limit=7, prefer_cent=prefer_cent)
            else:
                resolved_watch = []
                for sym in watch:
                    hit = resolve_catalog_symbol(sym, names, prefer_cent=prefer_cent) if (prefer_cent or sym not in available) else sym
                    if hit and hit in available and hit not in resolved_watch:
                        resolved_watch.append(hit)
                selected = resolved_watch
            resolved_focus = resolve_catalog_symbol(focus, names, prefer_cent=prefer_cent) if focus else None
            active = resolved_focus if resolved_focus in available else next(iter(selected), None)
            result = self.snapshot(selected, active, timeframe)
            result.update(watch=selected, focus=active, period=timeframe)
            return result

    def snapshot(self, symbols: list[str], chart_symbol: str | None, timeframe: str) -> dict:
        with self._lock:
            result = self.status()
            result.update(quotes=[], positions=None, candles=None, captured_at=datetime.now())
            if not result["connected"]:
                return result
            for symbol in dict.fromkeys(symbols):
                try:
                    tick = self.connector.get_symbol_tick(symbol)
                except (ValueError, OverflowError, OSError, ZeroDivisionError):
                    # El broker puede exponer símbolos sin especificaciones válidas.
                    tick = None
                # Algunos brokers devuelven ticks vacíos con precio y fecha cero.
                # No los mostramos como una cotización operativa.
                if tick and tick["bid"] > 0 and tick["ask"] > 0 and tick["time"].year > 1970:
                    tick["time"] -= timedelta(seconds=result.get("broker_clock_offset_sec", 0))
                    tick["freshness"], tick["age_seconds"] = quote_freshness(tick["time"])
                    result["quotes"].append(tick)
                else:
                    result["quotes"].append({"symbol": symbol, "unavailable": True})
            positions = mt5.positions_get()
            if positions is not None:
                result["positions"] = [
                    {
                        "ticket": p.ticket,
                        "symbol": p.symbol,
                        "type": "COMPRA" if p.type == mt5.POSITION_TYPE_BUY else "VENTA",
                        "volume": p.volume,
                        "price_open": p.price_open,
                        "current_price": p.price_current,
                        "sl": p.sl,
                        "tp": p.tp,
                        "profit": p.profit,
                        "swap": p.swap,
                    }
                    for p in positions
                ]
            if chart_symbol:
                if chart_symbol not in symbols:
                    try:
                        self.connector.get_symbol_tick(chart_symbol)
                    except (ValueError, OverflowError, OSError, ZeroDivisionError):
                        pass
                result["candles"] = self.connector.get_ohlcv(chart_symbol, timeframe, 120)
            return result

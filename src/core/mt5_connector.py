"""
Módulo de Conexión y Gestión Dual con MetaTrader 5 (MT5).
Soporta alternar entre cuenta DEMO (Metatrader-2) y cuenta REAL (MetaTrader 5),
lectura de datos en vivo y ejecución robusta de órdenes compatible con modos FOK, IOC y RETURN.
"""

from contextlib import contextmanager
import ctypes
import ctypes.wintypes as wt
import json
import math
import os
from pathlib import Path
import subprocess
from threading import Lock
import time
from typing import Optional, Dict, Any, List
from datetime import datetime, timezone
from decimal import Decimal
import pandas as pd
import MetaTrader5 as mt5
from src.core.market_clock import feed_offset, quote_freshness

try:
    import msvcrt
except ImportError:
    msvcrt = None  # type: ignore[assignment]

TERMINAL_CONFIGS = {
    "DEMO": {
        "name": "Cuenta Demo",
        "path": r"C:\Program Files\Metatrader-2\terminal64.exe",
        "color": "green"
    },
    "REAL": {
        "name": "Cuenta Real",
        "path": r"C:\Program Files\MetaTrader 5\terminal64.exe",
        "color": "red"
    }
}

TIMEFRAMES = {
    "M1": mt5.TIMEFRAME_M1,
    "M5": mt5.TIMEFRAME_M5,
    "M15": mt5.TIMEFRAME_M15,
    "M30": mt5.TIMEFRAME_M30,
    "H1": mt5.TIMEFRAME_H1,
    "H4": mt5.TIMEFRAME_H4,
    "D1": mt5.TIMEFRAME_D1,
}

MAGIC_NUMBER = 998877  # Identificador único de órdenes algorítmicas Nexus (8000)
MAGIC_NUMBER_HFT = 998899  # Identificador exclusivo de Nexus HFT Gold Turbo (8020)
MAGIC_NUMBER_MACRO_SNIPER = 998910  # Identificador exclusivo del Bot Francotirador Macro Oro (8030)
MAGIC_NUMBER_V4_PRO = 998920  # Identificador exclusivo de Nexus Gold v4+ Institutional Pro (8040)
_ORDER_LOCK = Lock()
_ROOT_DIR = Path(__file__).resolve().parents[2]
_GLOBAL_ORDER_LOCK_FILE = _ROOT_DIR / "data" / "mt5_global_order.lock"
_GLOBAL_LAST_FILL_FILE = _ROOT_DIR / "data" / "mt5_last_fill.json"


@contextmanager
def _interprocess_mt5_order_lock():
    """
    Mutex atómico de doble nivel (Hilos + Procesos SO Windows) para sincronizar 8000, 8020, 8030 y 8040
    a 20 Hz e impedir que dos procesos Python independientes disparen `mt5.order_send` en el mismo milisegundo.
    """
    with _ORDER_LOCK:
        fh = None
        locked_os = False
        try:
            _GLOBAL_ORDER_LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
            fh = open(_GLOBAL_ORDER_LOCK_FILE, "a+b")
            fh.seek(0)
            if fh.tell() == 0:
                fh.write(b"0")
                fh.flush()
            fh.seek(0)
            if msvcrt is not None:
                msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
                locked_os = True
            yield
        finally:
            if fh is not None:
                try:
                    if locked_os and msvcrt is not None:
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                except Exception:
                    pass
                try:
                    fh.close()
                except Exception:
                    pass


def _is_genuine_live_mt5_session(account: Any) -> bool:
    try:
        ti = mt5.terminal_info()
        return (
            ti is not None
            and type(getattr(ti, "connected", None)) is bool
            and bool(getattr(ti, "connected", False))
            and account is not None
            and type(getattr(account, "login", None)) is int
        )
    except Exception:
        return False


def check_interprocess_same_tick_collision(
    *,
    login: int,
    clean_symbol: str,
    action: str,
    live_price: float,
    caller_magic: int,
    allow_layer2_freeroll: bool = False,
    ledger_path: Optional[Path] = None,
    now_epoch: Optional[float] = None,
) -> Optional[str]:
    """
    Evita colisión de milisegundos entre procesos 20 Hz (ej. 8020 y 8040 disparando en el mismo tick
    antes de que el servidor ECN del bróker refleje la 1.ª posición en `mt5.positions_get()`).
    """
    if allow_layer2_freeroll:
        return None
    target_file = Path(ledger_path) if ledger_path is not None else _GLOBAL_LAST_FILL_FILE
    if not target_file.exists():
        return None
    try:
        rec = json.loads(target_file.read_text(encoding="utf-8"))
        if not isinstance(rec, dict):
            return None
        if int(rec.get("login") or 0) != int(login):
            return None
        if str(rec.get("clean_symbol") or "").upper() != str(clean_symbol or "").upper():
            return None
        now_t = float(now_epoch if now_epoch is not None else time.time())
        age_sec = now_t - float(rec.get("epoch_ts") or 0.0)
        if age_sec < 0.0 or age_sec > 4.0:
            return None
        prev_act = str(rec.get("action") or "").upper()
        req_act = str(action or "").upper()
        prev_px = float(rec.get("price") or 0.0)
        prev_magic = int(rec.get("magic") or 0)
        if prev_act != req_act:
            return (
                f"Sincronización Multi-Proceso 20Hz: motor #{prev_magic} acaba de abrir {clean_symbol} {prev_act} "
                f"hace {int(age_sec * 1000)}ms; conflicto direccional bloqueado."
            )
        is_gold = "XAU" in clean_symbol.upper() or "GOLD" in clean_symbol.upper()
        if is_gold and prev_magic != int(caller_magic) and prev_px > 0 and live_price > 0:
            fav_adv = (live_price - prev_px) if req_act == "BUY" else (prev_px - live_price)
            if fav_adv >= 1.20:
                return None
        return (
            f"Sincronización Multi-Proceso 20Hz: motor #{prev_magic} acaba de abrir {clean_symbol} {req_act} "
            f"@ {prev_px} hace {int(age_sec * 1000)}ms; evitando doble disparo en el mismo tick."
        )
    except Exception:
        return None


def record_interprocess_fill(
    *,
    login: int,
    clean_symbol: str,
    action: str,
    price: float,
    magic: int,
    ledger_path: Optional[Path] = None,
    now_epoch: Optional[float] = None,
) -> None:
    target_file = Path(ledger_path) if ledger_path is not None else _GLOBAL_LAST_FILL_FILE
    try:
        target_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "login": int(login),
            "clean_symbol": str(clean_symbol).upper(),
            "action": str(action).upper(),
            "price": float(price),
            "magic": int(magic),
            "pid": os.getpid(),
            "epoch_ts": float(now_epoch if now_epoch is not None else time.time()),
        }
        tmp = target_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(tmp, target_file)
    except Exception:
        pass


def _tick_time_utc(tick: Any, account: Any, now: datetime) -> Optional[datetime]:
    if not account:
        return None
    broker = f"{getattr(account, 'server', '')} {getattr(account, 'company', '')}"
    try:
        timestamp = datetime.fromtimestamp(tick.time, timezone.utc)
    except (AttributeError, TypeError, ValueError, OverflowError, OSError):
        return None
    return timestamp - feed_offset(broker, now)


def get_pip_size(symbol: str, digits: int, point: float) -> float:
    """
    Devuelve el tamaño real de 1 pip adaptado a cada clase de activo y broker:
    - Oro (XAUUSD con 2 o 3 decimales): 1 pip = 0.10 USD
    - Petróleo (USOIL / XTIUSD / WTI): 1 pip = 0.01 USD
    - Índices / Cripto (NAS100, USTEC, US30, BTCUSD): 1 pip = 1.0 punto
    - Forex 5 o 3 decimales (EURUSD, USDJPY): 1 pip = 10 * point
    """
    s = (symbol or "").upper()
    if "XAU" in s or "GOLD" in s:
        return 0.10
    from src.core.risk_calculator import RiskCalculator

    if RiskCalculator.is_oil_symbol(s):
        return 0.01
    if any(tok in s for tok in ("NAS", "USTEC", "US100", "US30", "SPX", "US500", "BTC", "ETH")):
        return 1.0
    if point <= 0:
        return 0.0001
    return point * (10.0 if digits in (3, 5) else 1.0)


def _resolve_filling_modes(symbol_info: Any) -> List[int]:
    """
    En la API de MT5, symbol_info.filling_mode es una máscara de bits:
      1 = SYMBOL_FILLING_FOK  -> mt5.ORDER_FILLING_FOK (0)
      2 = SYMBOL_FILLING_IOC  -> mt5.ORDER_FILLING_IOC (1)
    Si ninguno está marcado (Market Execution puro), usa ORDER_FILLING_RETURN (2).
    Devuelve una lista ordenada de modos compatibles para fallback seguro.
    """
    mask = int(getattr(symbol_info, "filling_mode", 0) or 0)
    modes: List[int] = []
    if mask & 2:
        modes.append(mt5.ORDER_FILLING_IOC)
    if mask & 1:
        modes.append(mt5.ORDER_FILLING_FOK)
    modes.append(mt5.ORDER_FILLING_RETURN)
    for fallback in (mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK):
        if fallback not in modes:
            modes.append(fallback)
    return modes


def _get_current_desktop_name() -> str:
    """Devuelve el nombre del escritorio de Windows del proceso actual (ej. 'Default')."""
    if os.name != "nt":
        return "Default"
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        hdesk = user32.GetThreadDesktop(kernel32.GetCurrentThreadId())
        if not hdesk:
            return "Default"
        buf = ctypes.create_unicode_buffer(256)
        needed = wt.DWORD()
        if user32.GetUserObjectInformationW(hdesk, 2, buf, ctypes.sizeof(buf), ctypes.byref(needed)):
            return buf.value or "Default"
    except Exception:
        pass
    return "Default"


def detect_account_mode(account_info: Any) -> Optional[str]:
    """
    Devuelve "DEMO" o "REAL" según `account_info.trade_mode` del broker
    (0 = DEMO, 1 = CONTEST, 2 = REAL). Si el dato no es un entero fiable devuelve None.
    """
    trade_mode = getattr(account_info, "trade_mode", None)
    if isinstance(trade_mode, bool) or not isinstance(trade_mode, int):
        return None
    if trade_mode == 2:
        return "REAL"
    if trade_mode in (0, 1):
        return "DEMO"
    return None


def auto_trade_allowed_after_attach(saved_mode: str, attached_mode: str, saved_auto_trade: bool) -> bool:
    """
    Regla de seguridad del auto-acople: el Auto-Trade guardado solo se restaura si el bot
    se acopló exactamente al MISMO tipo de cuenta con el que el operador lo dejó activado.
    Si el Auto-Trade estaba encendido en DEMO y la única ventana abierta es la REAL (o al
    revés), el bot se conecta en modo observación y el operador debe re-activarlo a mano.
    """
    if not saved_auto_trade:
        return False
    return str(saved_mode or "").upper() == str(attached_mode or "").upper()


def _is_terminal_process_running(terminal_path: str) -> bool:
    """Comprueba en <2ms (vía Win32 nativo y sin bloquear) si terminal64.exe ya está abierto para esta ruta."""
    if not terminal_path:
        return False
    norm_target = os.path.normcase(os.path.abspath(terminal_path))

    # 1. Vía rápida Win32 nativa (CreateToolhelp32Snapshot + QueryFullProcessImageNameW, ~1ms)
    if os.name == "nt":
        try:
            TH32CS_SNAPPROCESS = 0x00000002
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

            class PROCESSENTRY32W(ctypes.Structure):
                _fields_ = [
                    ("dwSize", wt.DWORD),
                    ("cntUsage", wt.DWORD),
                    ("th32ProcessID", wt.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wt.DWORD),
                    ("cntThreads", wt.DWORD),
                    ("th32ParentProcessID", wt.DWORD),
                    ("pcPriClassBase", wt.LONG),
                    ("dwFlags", wt.DWORD),
                    ("szExeFile", wt.WCHAR * 260),
                ]

            kernel32 = ctypes.windll.kernel32
            h_snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
            if h_snap and h_snap != ctypes.c_void_p(-1).value:
                try:
                    pe = PROCESSENTRY32W()
                    pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
                    has_proc = kernel32.Process32FirstW(h_snap, ctypes.byref(pe))
                    while has_proc:
                        if pe.szExeFile.lower() == "terminal64.exe":
                            h_proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pe.th32ProcessID)
                            if h_proc:
                                try:
                                    buf = ctypes.create_unicode_buffer(1024)
                                    size = wt.DWORD(1024)
                                    if kernel32.QueryFullProcessImageNameW(h_proc, 0, buf, ctypes.byref(size)):
                                        if os.path.normcase(os.path.abspath(buf.value)) == norm_target:
                                            return True
                                finally:
                                    kernel32.CloseHandle(h_proc)
                        has_proc = kernel32.Process32NextW(h_snap, ctypes.byref(pe))
                finally:
                    kernel32.CloseHandle(h_snap)
        except Exception:
            pass

    # 2. Respaldo por PowerShell con timeout holgado si Win32 restringió lectura
    try:
        ps_cmd = (
            "Get-Process -Name 'terminal64' -ErrorAction SilentlyContinue | "
            "ForEach-Object { $_.Path }"
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        for line in (proc.stdout or "").splitlines():
            p_path = line.strip()
            if p_path and os.path.normcase(os.path.abspath(p_path)) == norm_target:
                return True
    except Exception:
        pass
    return False


class MT5Connector:
    def __init__(self, active_mode: str = "DEMO"):
        self.active_mode = active_mode.upper()
        self.is_connected = False
        self.last_error_message = ""
        self.account_mode_mismatch = ""
        self.terminal_path = TERMINAL_CONFIGS.get(self.active_mode, {}).get("path")

    def connect(self, mode: Optional[str] = None, timeout: int = 15000) -> bool:
        """Inicia la conexión con la terminal seleccionada (DEMO o REAL) sin ocultar ni cerrar sus ventanas."""
        self.last_error_message = ""
        if mode:
            self.active_mode = mode.upper()
            self.terminal_path = TERMINAL_CONFIGS.get(self.active_mode, {}).get("path")

        if self.is_connected:
            self.disconnect()

        init_kwargs = {"timeout": timeout}
        if self.terminal_path and os.path.exists(self.terminal_path):
            init_kwargs["path"] = self.terminal_path
        else:
            self.last_error_message = f"No se encontró el ejecutable de MT5 en: {self.terminal_path}"
            print(f"[ERROR MT5] {self.last_error_message}", flush=True)
            return False

        # Evitar que un proceso en un escritorio aislado lance un terminal64.exe oculto
        # que luego bloquee los accesos directos del usuario en su escritorio real.
        already_open = _is_terminal_process_running(self.terminal_path)
        desktop_name = _get_current_desktop_name()
        if not already_open and desktop_name.lower() != "default":
            shortcut_label = "Meta Trader 5 2 (DEMO)" if self.active_mode == "DEMO" else "MetaTrader 5 (REAL)"
            self.last_error_message = (
                f"Abre primero {shortcut_label} desde tu escritorio para que la ventana quede visible "
                f"e independiente, y luego vuelve a pulsar Conectar."
            )
            print(f"[AVISO MT5] {self.last_error_message}", flush=True)
            self.is_connected = False
            return False

        print(f"[MT5] Conectando a terminal {self.active_mode} ({self.terminal_path})...", flush=True)

        if not mt5.initialize(**init_kwargs):
            error_code, error_desc = mt5.last_error()
            self.last_error_message = f"Fallo al inicializar {self.active_mode}: ({error_code}) {error_desc}"
            print(f"[ERROR MT5] {self.last_error_message}", flush=True)
            self.is_connected = False
            return False

        account_info = mt5.account_info()
        if account_info is None:
            error_code, error_desc = mt5.last_error()
            self.last_error_message = f"No se pudo obtener info de cuenta: ({error_code}) {error_desc}"
            print(f"[ERROR MT5] {self.last_error_message}", flush=True)
            self.is_connected = False
            return False

        # Blindaje de identidad: el modo lo decide la CUENTA real del broker (trade_mode),
        # no la carpeta del terminal. Si alguien inicia sesión con la cuenta REAL dentro del
        # terminal "DEMO" (o al revés), el bot se etiqueta con el modo verdadero para que
        # las reglas de riesgo USC/USD, el diario DuckDB y los candados REAL sean los correctos.
        self.account_mode_mismatch = ""
        detected_mode = detect_account_mode(account_info)
        if detected_mode and detected_mode != self.active_mode:
            self.account_mode_mismatch = (
                f"El terminal {self.active_mode} tiene abierta una cuenta {detected_mode} "
                f"({account_info.login} @ {account_info.server}). Se opera con reglas {detected_mode}."
            )
            print(f"[AVISO MT5] {self.account_mode_mismatch}", flush=True)
            self.active_mode = detected_mode

        self.is_connected = True
        print(
            f"[MT5 CONECTADO] Modo: {self.active_mode} | Cuenta: {account_info.login} | "
            f"Servidor: {account_info.server} | Balance: {account_info.balance:.2f} {account_info.currency}",
            flush=True,
        )
        return True

    def is_alive(self) -> bool:
        """
        Verifica que la conexión siga viva de verdad (el terminal no se cerró por detrás).
        Evita reportar datos de cuenta "congelados" de una sesión MT5 que ya no existe.
        """
        if not self.is_connected:
            return False
        try:
            term = mt5.terminal_info()
            if term is None or mt5.account_info() is None:
                self.is_connected = False
                return False
        except Exception:
            self.is_connected = False
            return False
        if self.terminal_path and not _is_terminal_process_running(self.terminal_path):
            self.is_connected = False
            return False
        return True

    def switch_account(self, new_mode: str) -> bool:
        """Cambia entre modo DEMO y modo REAL de forma limpia."""
        new_mode = new_mode.upper()
        if new_mode not in TERMINAL_CONFIGS:
            print(f"[MT5] Modo no válido: {new_mode}. Usa 'DEMO' o 'REAL'.")
            return False
        return self.connect(mode=new_mode)

    def get_account_summary(self) -> Dict[str, Any]:
        """Devuelve un resumen completo del estado de la cuenta actual."""
        if not self.is_connected:
            return {}
        info = mt5.account_info()
        if not info:
            return {}
        term = mt5.terminal_info()
        algo_ok = bool(getattr(term, "trade_allowed", True)) if term is not None else True
        return {
            "mode": self.active_mode,
            "login": info.login,
            "server": info.server,
            "name": info.name,
            "currency": info.currency,
            "leverage": info.leverage,
            "balance": round(info.balance, 2),
            "equity": round(info.equity, 2),
            "margin": round(info.margin, 2),
            "free_margin": round(info.margin_free, 2),
            "margin_level": round(info.margin_level, 2) if info.margin_level else 0.0,
            "floating_profit": round(info.profit, 2),
            "trade_allowed": info.trade_allowed,
            "algo_trading_enabled": algo_ok,
        }

    def get_symbol_tick(self, symbol: str) -> Optional[Dict[str, Any]]:
        """Obtiene el último tick (bid, ask, spread) y especificaciones de lote/tick de un activo."""
        if not self.is_connected:
            return None

        if not mt5.symbol_select(symbol, True):
            return None

        tick = mt5.symbol_info_tick(symbol)
        info = mt5.symbol_info(symbol)
        for _ in range(5):
            if (
                tick
                and tick.bid > 0
                and tick.ask > 0
                and info
                and (getattr(info, "trade_tick_value_loss", None) or 0) > 0
            ):
                break
            time.sleep(0.06)
            tick = mt5.symbol_info_tick(symbol)
            info = mt5.symbol_info(symbol)

        if not tick or not info:
            return None
        account = mt5.account_info()
        tick_time_utc = _tick_time_utc(tick, account, datetime.now(timezone.utc))
        if tick_time_utc is None:
            return None

        pip_sz = get_pip_size(symbol, info.digits, info.point)
        spread_pips = (tick.ask - tick.bid) / pip_sz if pip_sz > 0 else 0.0
        return {
            "symbol": symbol,
            "bid": tick.bid,
            "ask": tick.ask,
            "spread_points": round(tick.ask - tick.bid, max(2, info.digits)),
            "spread_pips": round(max(0.0, spread_pips), 2),
            "pip_size": pip_sz,
            "time": datetime.fromtimestamp(tick.time),
            "broker_time": int(getattr(tick, "time", 0) or 0),
            "time_utc": tick_time_utc,
            "digits": info.digits,
            "point": info.point,
            "volume_min": info.volume_min,
            "volume_max": info.volume_max,
            "volume_step": info.volume_step,
            "trade_tick_size": info.trade_tick_size,
            "trade_tick_value": info.trade_tick_value,
            "trade_tick_value_loss": getattr(info, "trade_tick_value_loss", None),
            "trade_stops_level": getattr(info, "trade_stops_level", 0),
            "trade_freeze_level": getattr(info, "trade_freeze_level", 0),
            "trade_contract_size": info.trade_contract_size,
        }

    def get_recent_ticks(self, symbol: str, count: int = 250, lookback_sec: int = 120) -> List[Dict[str, Any]]:
        """
        Obtiene una ráfaga de ticks recientes anclada al reloj del propio tick del bróker
        para análisis de flujo de órdenes (Order Flow) sin desfase horario.
        """
        if not self.is_connected:
            return []

        if not mt5.symbol_select(symbol, True):
            return []

        latest = mt5.symbol_info_tick(symbol)
        if not latest or not (math.isfinite(getattr(latest, "bid", 0.0)) and math.isfinite(getattr(latest, "ask", 0.0))):
            return []
        if latest.bid <= 0 or latest.ask < latest.bid:
            return []

        fallback_tick = {
            "time": int(getattr(latest, "time", 0) or 0),
            "time_msc": int(getattr(latest, "time_msc", 0) or int(getattr(latest, "time", 0) or 0) * 1000),
            "bid": float(latest.bid),
            "ask": float(latest.ask),
            "volume": float(getattr(latest, "volume_real", 0.0) or getattr(latest, "volume", 1.0) or 1.0),
            "flags": int(getattr(latest, "flags", 0) or 0),
        }

        try:
            anchor_sec = max(0, int(latest.time) - max(10, int(lookback_sec)))
            start_dt = datetime.fromtimestamp(anchor_sec, tz=timezone.utc)
            fetch_count = max(int(count) * 2, 300)
            raw_ticks = mt5.copy_ticks_from(symbol, start_dt, fetch_count, mt5.COPY_TICKS_ALL)
        except Exception:
            raw_ticks = None

        if raw_ticks is None or len(raw_ticks) == 0:
            return [fallback_tick]

        normalized: List[Dict[str, Any]] = []
        tail_ticks = raw_ticks[-count:] if len(raw_ticks) > count else raw_ticks
        for row in tail_ticks:
            try:
                bid = float(row["bid"])
                ask = float(row["ask"])
                if not (math.isfinite(bid) and math.isfinite(ask) and 0 < bid <= ask):
                    continue
                t_sec = int(row["time"])
                t_msc = int(row["time_msc"]) if "time_msc" in row.dtype.names else t_sec * 1000
                vol_real = float(row["volume_real"]) if "volume_real" in row.dtype.names else 0.0
                vol_int = float(row["volume"]) if "volume" in row.dtype.names else 0.0
                flags = int(row["flags"]) if "flags" in row.dtype.names else 0
                normalized.append({
                    "time": t_sec,
                    "time_msc": t_msc,
                    "bid": bid,
                    "ask": ask,
                    "volume": vol_real if vol_real > 0 else (vol_int if vol_int > 0 else 1.0),
                    "flags": flags,
                })
            except Exception:
                continue

        return normalized if normalized else [fallback_tick]

    def get_ohlcv(self, symbol: str, timeframe: str = "M15", count: int = 150) -> Optional[pd.DataFrame]:
        """Obtiene velas históricas y las retorna en un DataFrame de pandas."""
        if not self.is_connected:
            return None

        mt5.symbol_select(symbol, True)
        tf = TIMEFRAMES.get(timeframe.upper(), mt5.TIMEFRAME_M15)
        rates = mt5.copy_rates_from_pos(symbol, tf, 0, count)
        if rates is None or len(rates) == 0:
            return None

        df = pd.DataFrame(rates)
        df["time"] = pd.to_datetime(df["time"], unit="s")
        df.rename(columns={"tick_volume": "volume"}, inplace=True)
        return df[["time", "open", "high", "low", "close", "volume"]]

    def get_open_positions(self, symbol: Optional[str] = None) -> List[Dict[str, Any]]:
        """Devuelve una lista con las posiciones actualmente abiertas."""
        if not self.is_connected:
            return []

        positions = mt5.positions_get(symbol=symbol) if symbol else mt5.positions_get()
        if positions is None:
            return []

        result = []
        for p in positions:
            result.append({
                "ticket": p.ticket,
                "symbol": p.symbol,
                "type": "BUY" if p.type == mt5.ORDER_TYPE_BUY else "SELL",
                "volume": p.volume,
                "price_open": p.price_open,
                "current_price": p.price_current,
                "sl": p.sl,
                "tp": p.tp,
                "profit": round(p.profit, 2),
                "swap": round(p.swap, 2),
                "magic": p.magic,
                "comment": p.comment,
                "open_time": datetime.fromtimestamp(p.time).strftime("%Y-%m-%d %H:%M:%S"),
            })
        return result

    def open_order(
        self,
        symbol: str,
        order_type: str,
        volume: float,
        sl: float,
        tp: float,
        comment: str = "AI-Trader",
        *,
        risk_pct: float = 2.0,
        expected_login: Optional[int] = None,
        magic: int = MAGIC_NUMBER,
        structural_confirmation: bool = False,
    ) -> Dict[str, Any]:
        """
        Ejecuta una orden a mercado (BUY o SELL) con SL y TP, probando automáticamente
        los modos de ejecución (IOC / FOK / RETURN) soportados por el broker.
        """
        from src.agents.risk_guardian import (
            RiskGuardian,
            global_mt5_cross_bot_discipline_veto,
            gold_or_duplicate_symbol_veto,
            non_gold_capacity_veto,
            usd_correlation_veto,
            usd_exposure_direction,
        )
        from src.core.risk_calculator import RiskCalculator

        with _interprocess_mt5_order_lock():
            if not self.is_connected:
                return {"success": False, "error": "MT5 no conectado"}

            action = order_type.upper()
            if action not in ("BUY", "SELL"):
                return {"success": False, "error": "Tipo de orden inválido"}
            is_buy = action == "BUY"
            if is_buy and RiskCalculator.is_oil_symbol(symbol):
                return {"success": False, "error": "Petróleo configurado SOLO EN VENTA (SELL)."}

            symbol_info = mt5.symbol_info(symbol)
            if not symbol_info:
                return {"success": False, "error": f"Símbolo {symbol} no encontrado"}
            if not symbol_info.visible and not mt5.symbol_select(symbol, True):
                return {"success": False, "error": f"No se pudo seleccionar {symbol}"}
            if not sl or not math.isfinite(sl):
                return {"success": False, "error": "La orden requiere un Stop Loss válido."}

            actual_sl = round(sl, symbol_info.digits)
            actual_tp = round(tp, symbol_info.digits) if tp else 0.0
            action_type = mt5.ORDER_TYPE_BUY if is_buy else mt5.ORDER_TYPE_SELL
            max_spread_pips = RiskGuardian()._max_spread_for(symbol)
            result = None
            for fill_mode in _resolve_filling_modes(symbol_info):
                account = mt5.account_info()
                if not account or (expected_login is not None and account.login != expected_login):
                    return {"success": False, "error": "La cuenta activa cambió o no se puede validar antes del envío."}
                target_usd = usd_exposure_direction(symbol, action)
                positions = mt5.positions_get()
                if positions is None:
                    return {"success": False, "error": "No se pudo comprobar la exposición de las posiciones abiertas."}
                pos_dicts = [
                    {
                        "symbol": pos.symbol,
                        "type": pos.type,
                        "price_open": getattr(pos, "price_open", 0.0),
                        "current_price": getattr(pos, "price_current", 0.0),
                        "profit": getattr(pos, "profit", 0.0),
                        "sl": getattr(pos, "sl", 0.0),
                        "magic": getattr(pos, "magic", 0),
                    }
                    for pos in positions
                ]
                cap_veto = non_gold_capacity_veto(symbol, pos_dicts, 4)
                if cap_veto:
                    return {"success": False, "error": cap_veto}
                if target_usd is not None:
                    correlation_veto = usd_correlation_veto(symbol, action, pos_dicts)
                    if correlation_veto:
                        return {"success": False, "error": correlation_veto}
                tick = mt5.symbol_info_tick(symbol)
                live_ref_px = (float(tick.ask) if is_buy else float(tick.bid)) if tick else 0.0
                is_v4_l2 = str(comment or "").upper().startswith("V4P-L2")
                live_mt5_session = _is_genuine_live_mt5_session(account)
                is_real_live_acct = bool(
                    live_mt5_session
                    and (
                        detect_account_mode(account) == "REAL"
                        or str(getattr(account, "currency", "") or "").upper() == "USC"
                    )
                )
                dup_veto = gold_or_duplicate_symbol_veto(
                    symbol,
                    action,
                    pos_dicts,
                    current_price=live_ref_px,
                    caller_magic=magic,
                    allow_same_magic_layer2=is_v4_l2,
                    require_risk_free=is_real_live_acct,
                )
                if dup_veto:
                    return {"success": False, "error": dup_veto}
                clean_sym_ip = RiskGuardian._clean_base_symbol(symbol)
                if live_mt5_session:
                    ip_veto = check_interprocess_same_tick_collision(
                        login=int(account.login),
                        clean_symbol=clean_sym_ip,
                        action=action,
                        live_price=live_ref_px,
                        caller_magic=int(magic),
                        allow_layer2_freeroll=is_v4_l2,
                    )
                    if ip_veto:
                        return {"success": False, "error": ip_veto}
                if getattr(account, "login", None) == getattr(mt5.account_info(), "login", object()):
                    cmt_up = str(comment or "").upper()
                    has_math_or_struct_proof = bool(
                        structural_confirmation
                        or magic == MAGIC_NUMBER_V4_PRO
                        or cmt_up.startswith(("V4P-", "CLI-"))
                    )
                    disc_veto = global_mt5_cross_bot_discipline_veto(
                        symbol,
                        action,
                        live_ref_px,
                        broker_anchor_ts=int(getattr(tick, "time", 0) or 0) if tick else None,
                        account_currency=str(getattr(account, "currency", "USD") or "USD"),
                        allow_layer2_freeroll=is_v4_l2,
                        confirmation_verified=has_math_or_struct_proof,
                    )
                    if disc_veto:
                        return {"success": False, "error": disc_veto}
                if not tick or not all(math.isfinite(value) and value > 0 for value in (tick.bid, tick.ask)) or tick.bid > tick.ask:
                    return {"success": False, "error": f"No se pudo obtener tick de {symbol}"}
                now = datetime.now(timezone.utc)
                tick_time_utc = _tick_time_utc(tick, account, now)
                if tick_time_utc is None or quote_freshness(tick_time_utc, now)[0] != "Reciente":
                    return {"success": False, "error": f"Cotización desactualizada o con hora no válida para {symbol}."}
                live_symbol_info = mt5.symbol_info(symbol)
                if not live_symbol_info:
                    return {"success": False, "error": f"No se pudieron verificar las condiciones de {symbol}"}
                pip_size = get_pip_size(symbol, live_symbol_info.digits, live_symbol_info.point)
                if not math.isfinite(pip_size) or pip_size <= 0:
                    return {"success": False, "error": f"No se pudo verificar el tamaño del pip de {symbol}."}
                spread_pips = (Decimal(str(tick.ask)) - Decimal(str(tick.bid))) / Decimal(str(pip_size))
                if spread_pips > Decimal(str(max_spread_pips)):
                    return {"success": False, "error": f"Spread elevado ({spread_pips:.2f} pips > límite {max_spread_pips} pips en {symbol})."}
                price = tick.ask if is_buy else tick.bid
                stop_distance = tick.bid - actual_sl if is_buy else actual_sl - tick.ask
                min_stop_distance = round(
                    getattr(live_symbol_info, "trade_stops_level", 0) * live_symbol_info.point, live_symbol_info.digits
                )
                if stop_distance <= 0 or round(stop_distance, live_symbol_info.digits) < min_stop_distance:
                    return {"success": False, "error": "Stop Loss incompatible con la cotización actual o la distancia mínima del bróker."}

                try:
                    order_volume, details = RiskCalculator.size_from_tick(
                        symbol, price, actual_sl, account.balance, risk_pct,
                        RiskCalculator.broker_tick_specs(live_symbol_info), requested_volume=volume,
                    )
                    try:
                        RiskCalculator.validate_broker_loss(
                            mt5.order_calc_profit(action_type, symbol, order_volume, price, actual_sl), details
                        )
                    except ValueError:
                        v_step = float(getattr(live_symbol_info, "volume_step", 0.01) or 0.01)
                        v_min = float(getattr(live_symbol_info, "volume_min", 0.01) or 0.01)
                        trimmed = round(order_volume - v_step, 4)
                        if volume is None and trimmed >= v_min - 1e-9:
                            order_volume, details = RiskCalculator.size_from_tick(
                                symbol, price, actual_sl, account.balance, risk_pct,
                                RiskCalculator.broker_tick_specs(live_symbol_info), requested_volume=trimmed,
                            )
                            RiskCalculator.validate_broker_loss(
                                mt5.order_calc_profit(action_type, symbol, order_volume, price, actual_sl), details
                            )
                        else:
                            raise
                except ValueError as error:
                    return {"success": False, "error": str(error)}

                is_fast_gold = (
                    int(magic) in (MAGIC_NUMBER_HFT, MAGIC_NUMBER_V4_PRO)
                    and ("XAU" in symbol.upper() or "GOLD" in symbol.upper())
                )
                request = {
                    "action": mt5.TRADE_ACTION_DEAL,
                    "symbol": symbol,
                    "volume": order_volume,
                    "type": action_type,
                    "price": price,
                    "sl": actual_sl,
                    "tp": actual_tp,
                    "deviation": 22 if is_fast_gold else 30,
                    "magic": int(magic),
                    "comment": str(comment)[:31],
                    "type_time": mt5.ORDER_TIME_GTC,
                    "type_filling": fill_mode,
                }
                result = mt5.order_send(request)
                if result is not None and result.retcode in (mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_DONE_PARTIAL):
                    filled_px = float(result.price or price)
                    if live_mt5_session:
                        record_interprocess_fill(
                            login=int(account.login),
                            clean_symbol=clean_sym_ip,
                            action=action,
                            price=filled_px,
                            magic=int(magic),
                        )
                    return {
                        "success": True,
                        "ticket": result.order,
                        "volume": result.volume,
                        "price": filled_px,
                        "sl": actual_sl,
                        "tp": actual_tp,
                        "comment": comment,
                        "calculation_details": details,
                    }
                if result is None or result.retcode != getattr(mt5, "TRADE_RETCODE_INVALID_FILL", 10030):
                    break

            error_code = result.retcode if result else mt5.last_error()
            error_comment = result.comment if result else "Sin respuesta de MT5"
            return {"success": False, "error": f"Error orden ({error_code}): {error_comment}"}

    def modify_position(self, ticket: int, sl: float, tp: float) -> bool:
        """Modifica el Stop Loss o Take Profit de una posición activa (Candado 1:2 / Trailing)."""
        if not self.is_connected:
            return False

        positions = mt5.positions_get(ticket=ticket)
        if not positions:
            return False

        position = positions[0]
        symbol_info = mt5.symbol_info(position.symbol)
        if not symbol_info:
            return False

        request = {
            "action": mt5.TRADE_ACTION_SLTP,
            "position": ticket,
            "symbol": position.symbol,
            "sl": round(sl, symbol_info.digits) if sl else 0.0,
            "tp": round(tp, symbol_info.digits) if tp else 0.0,
        }

        result = mt5.order_send(request)
        if result is not None and result.retcode == mt5.TRADE_RETCODE_DONE:
            self.last_modify_error = None
            return True
        code = result.retcode if result is not None else mt5.last_error()
        cmt = result.comment if result is not None else "Sin respuesta de MT5"
        self.last_modify_error = f"retcode={code} ({cmt})"
        return False

    def close_position(self, ticket: int, magic: Optional[int] = None) -> bool:
        """Cierra una posición abierta por su ticket con soporte multi-filling."""
        if not self.is_connected:
            return False

        positions = mt5.positions_get(ticket=ticket)
        if not positions:
            return False

        pos = positions[0]
        symbol_info = mt5.symbol_info(pos.symbol)
        tick = mt5.symbol_info_tick(pos.symbol)
        if not tick or not symbol_info:
            return False

        is_buy = pos.type == mt5.ORDER_TYPE_BUY
        close_type = mt5.ORDER_TYPE_SELL if is_buy else mt5.ORDER_TYPE_BUY
        price = tick.bid if is_buy else tick.ask
        close_magic = int(magic) if magic is not None else (int(getattr(pos, "magic", 0) or 0) or MAGIC_NUMBER)
        close_comment = "Close-HFT-Gold" if close_magic == MAGIC_NUMBER_HFT else "Close-Nexus"

        for fill_mode in _resolve_filling_modes(symbol_info):
            request = {
                "action": mt5.TRADE_ACTION_DEAL,
                "position": ticket,
                "symbol": pos.symbol,
                "volume": pos.volume,
                "type": close_type,
                "price": price,
                "deviation": 30,
                "magic": close_magic,
                "comment": close_comment,
                "type_time": mt5.ORDER_TIME_GTC,
                "type_filling": fill_mode,
            }
            result = mt5.order_send(request)
            if result is not None and result.retcode == mt5.TRADE_RETCODE_DONE:
                return True
            if result is not None and result.retcode != getattr(mt5, "TRADE_RETCODE_INVALID_FILL", 10030):
                break
        return False

    def close_all_positions(self) -> int:
        """Cierra de emergencia todas las posiciones abiertas. Retorna cuántas cerró."""
        positions = self.get_open_positions()
        closed_count = 0
        for p in positions:
            if self.close_position(p["ticket"]):
                closed_count += 1
        return closed_count

    def disconnect(self):
        """Cierra la conexión con MT5."""
        if self.is_connected:
            mt5.shutdown()
            self.is_connected = False
            print(f"[MT5] Conexión cerrada para {self.active_mode}.", flush=True)

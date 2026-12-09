"""
Guardián de Bots Nexus (Puerto 8090)
====================================

Supervisor independiente que mantiene vivos los 6 paneles del proyecto sin intervención:

* Arranca cada panel como proceso **desacoplado** (no muere si se cierra la consola,
  el IDE o la sesión del agente que lo lanzó).
* Guarda la salida de cada bot en ``logs/bots/<bot>.log`` (antes se perdía porque los
  paneles corrían minimizados sin registro).
* Vigila cada panel por HTTP; si un bot se cae o se cuelga lo reinicia con espera
  progresiva (5 s → 10 s → 20 s … máx. 5 min).
* Mantiene Windows despierto mientras el Guardián corre (el portátil entraba en
  *Modern Standby* por inactividad y congelaba los bots).
* Publica un tablero en ``http://127.0.0.1:8090`` y ``data/supervisor_status.json``.

Reglas de seguridad respetadas:
* Jamás toca ``terminal64.exe`` (solo termina el PID de Python que él mismo lanzó, sin
  matar el árbol de procesos).
* No cambia modos DEMO/REAL ni el Auto-Trade de ningún bot: solo los mantiene vivos.
* El bot Bybit solo recibe ``--auto`` si ``BYBIT_ACTIVE_MODE`` no es ``REAL``.

Uso::

    .venv\\Scripts\\pythonw.exe -m src.supervisor.guardian          # arrancar
    .venv\\Scripts\\python.exe  -m src.supervisor.guardian --stop   # detener todo
"""
from __future__ import annotations

import argparse
import html
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "data"
LOG_DIR = ROOT / "logs" / "bots"
STATUS_FILE = DATA_DIR / "supervisor_status.json"
SUPERVISOR_PORT = 8090

HEALTH_INTERVAL_S = 15.0
HEALTH_TIMEOUT_S = 15.0
STARTUP_GRACE_S = 90.0
MAX_HEALTH_FAILS = 4
BACKOFF_BASE_S = 5.0
BACKOFF_MAX_S = 300.0
STABLE_RESET_S = 600.0
LOG_ROTATE_BYTES = 8 * 1024 * 1024

# Banderas de creación de procesos en Windows
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000

# SetThreadExecutionState
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002

log = logging.getLogger("guardian")


# ---------------------------------------------------------------------------
# Especificación de bots
# ---------------------------------------------------------------------------
@dataclass
class BotSpec:
    key: str
    name: str
    port: int
    args: List[str]
    state_file: Optional[str] = None
    health_path: str = "/"


def read_env_value(name: str, env_path: Optional[Path] = None) -> str:
    """Lee una variable de ``.env`` sin cargar ni exponer el resto de credenciales."""
    if os.environ.get(name):
        return str(os.environ[name]).strip()
    path = env_path or (ROOT / ".env")
    try:
        for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == name:
                return v.strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def build_bot_specs(bybit_mode: Optional[str] = None) -> List[BotSpec]:
    mode = (bybit_mode if bybit_mode is not None else read_env_value("BYBIT_ACTIVE_MODE")).upper() or "DEMO"
    bybit_args = ["src/bybit_desk/web_app.py", "--port", "8050"]
    if mode != "REAL":
        bybit_args.append("--auto")
    return [
        BotSpec("nexus_8000", "Sala Principal Nexus", 8000, ["src/web/app.py", "--port", "8000"], "live_state.json"),
        BotSpec("radar_8010", "Radar Secundario", 8010, ["scripts/radar_secundario.py"]),
        BotSpec("hft_8020", "HFT Oro (v1/v2/v3)", 8020, ["src/hft/web_app.py", "--port", "8020"], "hft_live_state.json"),
        BotSpec("macro_8030", "Francotirador Macro Oro", 8030, ["src/macro_sniper/web_app.py", "--port", "8030"], "macro_sniper_state.json"),
        BotSpec("v4pro_8040", "v4+ Quantum Math Pro", 8040, ["src/v4_pro/web_app.py", "--port", "8040"], "v4_pro_state.json"),
        BotSpec("bybit_8050", f"Nexus Bybit v5 ({mode})", 8050, bybit_args, "bybit_desk_state.json"),
    ]


def compute_backoff(consecutive_crashes: int) -> float:
    """Espera progresiva antes de reiniciar: 5, 10, 20, 40 … hasta 300 s."""
    n = max(0, int(consecutive_crashes) - 1)
    return float(min(BACKOFF_MAX_S, BACKOFF_BASE_S * (2 ** min(n, 10))))


def summarize_bot_state(state: Dict[str, Any]) -> Dict[str, Any]:
    """Extrae del archivo de estado del bot lo que el operador necesita ver de un vistazo."""
    if not isinstance(state, dict):
        return {}
    account = state.get("account") if isinstance(state.get("account"), dict) else {}
    out = {
        "mode": str(state.get("mode") or account.get("mode") or "").upper(),
        "auto_trade": bool(state.get("auto_trade", False)),
        "connected": bool(state.get("connected", False)) if "connected" in state else None,
        "last_update": state.get("last_update") or state.get("captured_at") or "",
    }
    if account:
        out["login"] = account.get("login")
        out["balance"] = account.get("balance")
        out["currency"] = account.get("currency")
    positions = state.get("open_positions")
    if isinstance(positions, list):
        out["open_positions"] = len(positions)
    return out


# ---------------------------------------------------------------------------
# Utilidades de sistema
# ---------------------------------------------------------------------------
def port_is_listening(port: int, host: str = "127.0.0.1", timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def http_healthy(port: int, path: str = "/", timeout: float = HEALTH_TIMEOUT_S) -> bool:
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers={"Host": f"127.0.0.1:{port}"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= int(resp.status) < 500
    except urllib.error.HTTPError as exc:
        return 200 <= int(exc.code) < 500
    except Exception:
        return False


def set_keep_awake(enable: bool, keep_display: bool = True) -> None:
    if os.name != "nt":
        return
    try:
        import ctypes

        flags = ES_CONTINUOUS
        if enable:
            flags |= ES_SYSTEM_REQUIRED
            if keep_display:
                # En portátiles con Modern Standby, apagar la pantalla por inactividad
                # suspende el equipo aunque se pida ES_SYSTEM_REQUIRED.
                flags |= ES_DISPLAY_REQUIRED
        ctypes.windll.kernel32.SetThreadExecutionState(flags)
    except Exception:
        pass


def tail_file(path: Path, max_lines: int = 200, max_bytes: int = 64 * 1024) -> str:
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - max_bytes))
            data = fh.read().decode("utf-8", errors="replace")
        return "\n".join(data.splitlines()[-max_lines:])
    except OSError:
        return ""


def rotate_log(path: Path, max_bytes: int = LOG_ROTATE_BYTES) -> None:
    try:
        if path.exists() and path.stat().st_size > max_bytes:
            old = path.with_suffix(path.suffix + ".1")
            if old.exists():
                old.unlink()
            path.rename(old)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Supervisor
# ---------------------------------------------------------------------------
@dataclass
class BotRuntime:
    spec: BotSpec
    proc: Optional[subprocess.Popen] = None
    status: str = "PENDIENTE"
    external: bool = False
    enabled: bool = True
    started_at: float = 0.0
    restarts: int = 0
    consecutive_crashes: int = 0
    health_fails: int = 0
    next_start_at: float = 0.0
    last_health_at: float = 0.0
    last_exit_code: Optional[int] = None
    last_event: str = ""
    events: List[str] = field(default_factory=list)

    @property
    def log_path(self) -> Path:
        return LOG_DIR / f"{self.spec.key}.log"

    def note(self, msg: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.last_event = f"{stamp} {msg}"
        self.events.insert(0, self.last_event)
        del self.events[25:]
        log.info("[%s] %s", self.spec.key, msg)


class BotGuardian:
    def __init__(self, specs: List[BotSpec], python_exe: Optional[str] = None, keep_display: bool = True):
        self.bots: Dict[str, BotRuntime] = {s.key: BotRuntime(spec=s) for s in specs}
        self.python_exe = python_exe or self._default_python()
        self.keep_display = keep_display
        self.started_at = time.time()
        self._lock = threading.RLock()
        self._stop = threading.Event()

    @staticmethod
    def _default_python() -> str:
        venv_py = ROOT / ".venv" / "Scripts" / "python.exe"
        if venv_py.exists():
            return str(venv_py)
        exe = Path(sys.executable)
        if exe.name.lower() == "pythonw.exe":
            alt = exe.with_name("python.exe")
            if alt.exists():
                return str(alt)
        return str(exe)

    # -- arranque ------------------------------------------------------------
    def _spawn(self, bot: BotRuntime) -> None:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        rotate_log(bot.log_path)
        env = dict(os.environ)
        env.update({"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"})
        cmd = [self.python_exe, "-X", "utf8", *bot.spec.args]
        logf = open(bot.log_path, "ab", buffering=0)
        header = f"\n===== {datetime.now():%Y-%m-%d %H:%M:%S} Guardián inicia: {' '.join(bot.spec.args)} =====\n"
        logf.write(header.encode("utf-8"))
        kwargs: Dict[str, Any] = dict(cwd=str(ROOT), env=env, stdout=logf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        try:
            if os.name == "nt":
                base = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
                try:
                    proc = subprocess.Popen(cmd, creationflags=base | CREATE_BREAKAWAY_FROM_JOB, **kwargs)
                except OSError:
                    proc = subprocess.Popen(cmd, creationflags=base, **kwargs)
            else:
                proc = subprocess.Popen(cmd, start_new_session=True, **kwargs)
        finally:
            logf.close()  # el hijo conserva su propio handle
        bot.proc = proc
        bot.external = False
        bot.started_at = time.time()
        bot.health_fails = 0
        bot.status = "ARRANCANDO"
        bot.note(f"Proceso iniciado (PID {proc.pid}).")

    def _terminate_own(self, bot: BotRuntime, reason: str) -> None:
        """Termina SOLO el PID de Python lanzado por el Guardián (nunca terminal64.exe)."""
        proc = bot.proc
        if proc is None or proc.poll() is not None:
            return
        bot.note(f"Deteniendo PID {proc.pid}: {reason}")
        try:
            proc.terminate()
            proc.wait(timeout=10)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def start_all(self) -> None:
        with self._lock:
            for bot in self.bots.values():
                self._ensure_started(bot, initial=True)

    def _ensure_started(self, bot: BotRuntime, initial: bool = False) -> None:
        if not bot.enabled:
            bot.status = "PAUSADO"
            return
        if port_is_listening(bot.spec.port):
            if bot.proc is None or bot.proc.poll() is not None:
                bot.external = True
                bot.proc = None
                bot.status = "EN LÍNEA (externo)"
                if initial:
                    bot.note("Ya estaba corriendo fuera del Guardián: se vigila sin duplicarlo.")
            return
        self._spawn(bot)

    # -- vigilancia ----------------------------------------------------------
    def check_once(self) -> None:
        now = time.time()
        with self._lock:
            for bot in self.bots.values():
                try:
                    self._check_bot(bot, now)
                except Exception:
                    log.exception("Error vigilando %s", bot.spec.key)

    def _check_bot(self, bot: BotRuntime, now: float) -> None:
        if not bot.enabled:
            bot.status = "PAUSADO"
            return

        # 1) Proceso propio caído
        if bot.proc is not None and bot.proc.poll() is not None:
            bot.last_exit_code = bot.proc.returncode
            bot.proc = None
            bot.consecutive_crashes += 1
            wait = compute_backoff(bot.consecutive_crashes)
            bot.next_start_at = now + wait
            bot.status = "CAÍDO"
            last_lines = tail_file(bot.log_path, max_lines=3).replace("\n", " | ")[-300:]
            bot.note(f"Se cayó (código {bot.last_exit_code}). Reinicio en {int(wait)} s. Últimas líneas: {last_lines}")
            return

        # 2) Esperando reinicio programado
        if bot.proc is None and not bot.external:
            if now >= bot.next_start_at:
                if port_is_listening(bot.spec.port):
                    bot.external = True
                    bot.status = "EN LÍNEA (externo)"
                    return
                bot.restarts += 1 if bot.started_at else 0
                self._spawn(bot)
            return

        # 3) Salud HTTP (propio o externo)
        if now - bot.last_health_at < HEALTH_INTERVAL_S:
            return
        bot.last_health_at = now
        in_grace = (not bot.external) and (now - bot.started_at < STARTUP_GRACE_S)
        healthy = http_healthy(bot.spec.port, bot.spec.health_path)
        if healthy:
            bot.health_fails = 0
            bot.status = "EN LÍNEA (externo)" if bot.external else "EN LÍNEA"
            if bot.consecutive_crashes and now - bot.started_at > STABLE_RESET_S:
                bot.consecutive_crashes = 0
            return
        if in_grace:
            bot.status = "ARRANCANDO"
            return
        bot.health_fails += 1
        bot.status = f"SIN RESPUESTA ({bot.health_fails}/{MAX_HEALTH_FAILS})"
        if bot.health_fails < MAX_HEALTH_FAILS:
            return
        bot.health_fails = 0
        if bot.external:
            if not port_is_listening(bot.spec.port):
                bot.external = False
                bot.next_start_at = now
                bot.note("El panel externo dejó de existir: el Guardián lo relanza.")
            else:
                bot.note("El panel externo no responde, pero no es del Guardián: no se toca.")
            return
        self._terminate_own(bot, "colgado (no responde por HTTP)")
        bot.proc = None
        bot.consecutive_crashes += 1
        bot.next_start_at = now + compute_backoff(bot.consecutive_crashes)
        bot.status = "REINICIANDO"

    # -- acciones manuales ---------------------------------------------------
    def restart(self, key: str) -> bool:
        with self._lock:
            bot = self.bots.get(key)
            if not bot:
                return False
            bot.enabled = True
            if bot.external:
                bot.note("Reinicio pedido, pero el proceso no es del Guardián: ciérralo tú y se relanzará solo.")
                return False
            self._terminate_own(bot, "reinicio manual")
            bot.proc = None
            bot.consecutive_crashes = 0
            bot.next_start_at = time.time() + 2
            bot.status = "REINICIANDO"
            return True

    def pause(self, key: str) -> bool:
        with self._lock:
            bot = self.bots.get(key)
            if not bot:
                return False
            bot.enabled = False
            self._terminate_own(bot, "pausa manual")
            bot.proc = None
            bot.status = "PAUSADO"
            return True

    def resume(self, key: str) -> bool:
        with self._lock:
            bot = self.bots.get(key)
            if not bot:
                return False
            bot.enabled = True
            bot.consecutive_crashes = 0
            bot.next_start_at = time.time()
            bot.status = "PENDIENTE"
            return True

    def stop_all(self) -> None:
        with self._lock:
            for bot in self.bots.values():
                bot.enabled = False
                self._terminate_own(bot, "apagado del Guardián")
                bot.proc = None
                bot.status = "DETENIDO"
        self._stop.set()

    # -- estado --------------------------------------------------------------
    def snapshot(self) -> Dict[str, Any]:
        now = time.time()
        rows = []
        with self._lock:
            for bot in self.bots.values():
                state_summary: Dict[str, Any] = {}
                if bot.spec.state_file:
                    try:
                        raw = json.loads((DATA_DIR / bot.spec.state_file).read_text(encoding="utf-8"))
                        state_summary = summarize_bot_state(raw)
                    except Exception:
                        state_summary = {}
                rows.append({
                    "key": bot.spec.key,
                    "name": bot.spec.name,
                    "port": bot.spec.port,
                    "url": f"http://127.0.0.1:{bot.spec.port}",
                    "status": bot.status,
                    "external": bot.external,
                    "enabled": bot.enabled,
                    "pid": bot.proc.pid if bot.proc is not None and bot.proc.poll() is None else None,
                    "uptime_s": int(now - bot.started_at) if bot.started_at and bot.proc is not None else None,
                    "restarts": bot.restarts,
                    "last_exit_code": bot.last_exit_code,
                    "last_event": bot.last_event,
                    "events": list(bot.events[:10]),
                    "bot_state": state_summary,
                })
        return {
            "supervisor": {
                "port": SUPERVISOR_PORT,
                "pid": os.getpid(),
                "started_at": datetime.fromtimestamp(self.started_at).isoformat(timespec="seconds"),
                "keep_awake": True,
                "keep_display": self.keep_display,
                "updated_at": datetime.now().isoformat(timespec="seconds"),
            },
            "bots": rows,
        }

    def write_status(self) -> None:
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            tmp = STATUS_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.snapshot(), ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, STATUS_FILE)
        except Exception:
            pass

    def run_forever(self) -> None:
        self.start_all()
        last_awake = 0.0
        while not self._stop.wait(5.0):
            if time.time() - last_awake > 30:
                set_keep_awake(True, self.keep_display)
                last_awake = time.time()
            self.check_once()
            self.write_status()
        set_keep_awake(False)
        self.write_status()


# ---------------------------------------------------------------------------
# Tablero web 8090
# ---------------------------------------------------------------------------
STATUS_COLORS = {
    "EN LÍNEA": "#16a34a",
    "EN LÍNEA (externo)": "#0ea5e9",
    "ARRANCANDO": "#eab308",
    "REINICIANDO": "#f97316",
    "CAÍDO": "#dc2626",
    "PAUSADO": "#6b7280",
    "DETENIDO": "#6b7280",
}


def render_dashboard(snap: Dict[str, Any]) -> str:
    rows_html = []
    for b in snap["bots"]:
        color = STATUS_COLORS.get(b["status"], "#dc2626" if "SIN RESPUESTA" in b["status"] else "#6b7280")
        st = b.get("bot_state") or {}
        mode = st.get("mode") or "—"
        mode_color = "#dc2626" if mode == "REAL" else ("#16a34a" if mode == "DEMO" else "#9ca3af")
        auto = "—" if not st else ("ON" if st.get("auto_trade") else "OFF")
        mt5 = "—" if st.get("connected") is None else ("Conectado" if st.get("connected") else "Sin MT5")
        uptime = b.get("uptime_s")
        up_txt = f"{uptime // 3600}h {(uptime % 3600) // 60}m" if uptime else "—"
        key = html.escape(b["key"])
        rows_html.append(f"""
<tr>
 <td><a href="{b['url']}" target="_blank">{html.escape(b['name'])}</a><div class="sub">:{b['port']}</div></td>
 <td><span class="pill" style="background:{color}">{html.escape(b['status'])}</span></td>
 <td style="color:{mode_color};font-weight:700">{html.escape(mode)}</td>
 <td>{auto}</td><td>{mt5}</td>
 <td>{b['pid'] or '—'}</td><td>{up_txt}</td><td>{b['restarts']}</td>
 <td class="ev">{html.escape(b.get('last_event') or '')}</td>
 <td class="acts">
  <form method="post" action="/api/restart/{key}"><button>Reiniciar</button></form>
  {'<form method="post" action="/api/pause/' + key + '"><button>Pausar</button></form>' if b['enabled'] else '<form method="post" action="/api/resume/' + key + '"><button>Reanudar</button></form>'}
  <a href="/log/{key}" target="_blank">Log</a>
 </td>
</tr>""")
    sup = snap["supervisor"]
    return f"""<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta http-equiv="refresh" content="10"><title>Guardián de Bots Nexus · 8090</title>
<style>
body{{font-family:Segoe UI,Arial,sans-serif;background:#0b1220;color:#e5e7eb;margin:24px}}
h1{{margin:0 0 4px}} .muted{{color:#9ca3af;font-size:13px}}
table{{border-collapse:collapse;width:100%;margin-top:16px;font-size:14px}}
th,td{{border-bottom:1px solid #1f2937;padding:8px;text-align:left;vertical-align:top}}
th{{color:#9ca3af;font-weight:600}} a{{color:#60a5fa}}
.pill{{padding:3px 8px;border-radius:999px;color:#fff;font-size:12px;white-space:nowrap}}
.sub{{color:#6b7280;font-size:12px}} .ev{{max-width:420px;color:#cbd5e1;font-size:12px}}
.acts form{{display:inline}} button{{background:#1f2937;color:#e5e7eb;border:1px solid #374151;border-radius:6px;padding:3px 8px;cursor:pointer;margin:0 2px 4px 0}}
.danger{{background:#7f1d1d;border-color:#991b1b}}
</style></head><body>
<h1>🛡️ Guardián de Bots Nexus</h1>
<div class="muted">Vigila y relanza automáticamente los paneles · PID {sup['pid']} · activo desde {sup['started_at']} ·
Windows se mantiene despierto{' (pantalla encendida)' if sup['keep_display'] else ''} · actualizado {sup['updated_at']}</div>
<table><tr><th>Panel</th><th>Estado</th><th>Cuenta</th><th>Auto-Trade</th><th>MT5/Exchange</th><th>PID</th><th>Activo</th><th>Reinicios</th><th>Último evento</th><th>Acciones</th></tr>
{''.join(rows_html)}
</table>
<p class="muted">El Guardián nunca cambia DEMO/REAL ni enciende el Auto-Trade: eso se decide en cada panel.
Nunca toca las ventanas de MetaTrader 5.</p>
<form method="post" action="/api/stop" onsubmit="return confirm('¿Detener el Guardián y todos los bots que lanzó?')">
<button class="danger">Detener todo</button></form>
</body></html>"""


class GuardianHandler(BaseHTTPRequestHandler):
    server: "GuardianServer"

    def log_message(self, fmt: str, *args: Any) -> None:  # silencio en consola
        return

    def _local(self) -> bool:
        return self.headers.get("Host") in {f"127.0.0.1:{SUPERVISOR_PORT}", f"localhost:{SUPERVISOR_PORT}"}

    def _send(self, body: str, ctype: str = "text/html; charset=utf-8", status: int = 200) -> None:
        payload = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:  # noqa: N802
        if not self._local():
            self._send("Forbidden", "text/plain", 403)
            return
        path = urlsplit(self.path).path
        g = self.server.guardian
        if path == "/":
            self._send(render_dashboard(g.snapshot()))
        elif path == "/api/status":
            self._send(json.dumps(g.snapshot(), ensure_ascii=False), "application/json; charset=utf-8")
        elif path.startswith("/log/"):
            key = path.split("/", 2)[2]
            bot = g.bots.get(key)
            if not bot:
                self._send("No existe", "text/plain; charset=utf-8", 404)
                return
            self._send(tail_file(bot.log_path, 300) or "(sin registros todavía)", "text/plain; charset=utf-8")
        else:
            self._send("No encontrado", "text/plain; charset=utf-8", 404)

    def do_POST(self) -> None:  # noqa: N802
        if not self._local():
            self._send("Forbidden", "text/plain", 403)
            return
        path = urlsplit(self.path).path
        g = self.server.guardian
        parts = path.strip("/").split("/")
        ok = False
        if path == "/api/stop":
            self._send("Guardián detenido. Puedes cerrar esta pestaña.", "text/plain; charset=utf-8")
            threading.Thread(target=self.server.shutdown_all, daemon=True).start()
            return
        if len(parts) == 3 and parts[0] == "api":
            action, key = parts[1], parts[2]
            if action == "restart":
                ok = g.restart(key)
            elif action == "pause":
                ok = g.pause(key)
            elif action == "resume":
                ok = g.resume(key)
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", "/")
        self.send_header("X-Guardian-Ok", "1" if ok else "0")
        self.end_headers()


class GuardianServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"

    def __init__(self, guardian: BotGuardian, port: int = SUPERVISOR_PORT):
        self.guardian = guardian
        super().__init__(("127.0.0.1", port), GuardianHandler)

    def shutdown_all(self) -> None:
        self.guardian.stop_all()
        self.shutdown()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _setup_logging() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    rotate_log(LOG_DIR / "guardian.log", 4 * 1024 * 1024)
    handlers: List[logging.Handler] = [logging.FileHandler(LOG_DIR / "guardian.log", encoding="utf-8")]
    if sys.stdout is not None:
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=handlers)


def request_stop(port: int = SUPERVISOR_PORT) -> bool:
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/stop", data=b"", method="POST")
        with urllib.request.urlopen(req, timeout=15):
            return True
    except Exception:
        return False


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Guardián de Bots Nexus (8090)")
    parser.add_argument("--stop", action="store_true", help="Detiene el Guardián y los bots que lanzó")
    parser.add_argument("--status", action="store_true", help="Muestra el estado actual en JSON")
    parser.add_argument("--permitir-pantalla-apagada", action="store_true",
                        help="Solo impide la suspensión del sistema, no el apagado de pantalla")
    parser.add_argument("--solo", nargs="*", default=None,
                        help="Lanzar solo estos bots (claves, p. ej. hft_8020 v4pro_8040)")
    args = parser.parse_args(argv)

    if args.stop:
        ok = request_stop()
        print("Guardián detenido." if ok else "No había un Guardián corriendo en 8090.")
        return 0
    if args.status:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{SUPERVISOR_PORT}/api/status", timeout=10) as resp:
                print(resp.read().decode("utf-8"))
            return 0
        except Exception:
            print("El Guardián no está corriendo.")
            return 1

    _setup_logging()
    specs = build_bot_specs()
    if args.solo:
        wanted = set(args.solo)
        specs = [s for s in specs if s.key in wanted]
    guardian = BotGuardian(specs, keep_display=not args.permitir_pantalla_apagada)
    try:
        server = GuardianServer(guardian)
    except OSError:
        log.info("Ya hay un Guardián corriendo en el puerto %s; no se lanza otro.", SUPERVISOR_PORT)
        return 0
    threading.Thread(target=server.serve_forever, daemon=True, name="guardian-http").start()
    log.info("Guardián de Bots Nexus activo en http://127.0.0.1:%s", SUPERVISOR_PORT)
    try:
        guardian.run_forever()
    except KeyboardInterrupt:
        guardian.stop_all()
    finally:
        try:
            server.server_close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())

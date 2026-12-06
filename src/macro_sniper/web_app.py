"""
Servidor Web Independiente del Bot Francotirador Macro Lead-Lag (`Puerto 8030` por defecto).
Sirve el Centro de Mando Radar Lead-Lag (`XAUUSD` vs `DXY + US10Y + VIX`).
"""

from __future__ import annotations

import argparse
import json
import logging
import mimetypes
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.macro_sniper.engine import GoldMacroSniperEngine, _json_clean, handle_sniper_chat, load_sniper_chat

STATIC_DIR = Path(__file__).resolve().parent / "static"
SHARED_HFT_STATIC = ROOT / "src" / "hft" / "static"
SHARED_PLOTLY_JS = ROOT / "src" / "web" / "static" / "vendor" / "plotly-2.35.2.min.js"


class MacroSniperServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, port: int = 8030):
        self.engine = GoldMacroSniperEngine(risk_pct=2.0, profile="balanced", auto_trade=False)
        self.engine.try_auto_connect_visible_terminal()
        self.engine.start_background_threads()
        super().__init__(("127.0.0.1", port), MacroSniperHandler)

    def server_close(self) -> None:
        self.engine.stop_background_threads()
        super().server_close()


class MacroSniperHandler(BaseHTTPRequestHandler):
    server: MacroSniperServer

    def log_message(self, format: str, *args: object) -> None:
        return

    def send_json(self, payload: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
        raw = json.dumps(_json_clean(payload), ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def send_file(self, path: Path) -> None:
        if not path.is_file():
            self.send_json({"message": "Archivo no encontrado."}, HTTPStatus.NOT_FOUND)
            return
        raw = path.read_bytes()
        ctype, _ = mimetypes.guess_type(str(path))
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype or "application/octet-stream")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def _same_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True
        p = urlparse(origin)
        return p.scheme in ("http", "https") and p.hostname in ("127.0.0.1", "localhost")

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        p = parsed.path
        qs = parse_qs(parsed.query)

        if p == "/":
            self.send_file(STATIC_DIR / "index.html")
            return
        if p == "/assets/plotly.js":
            self.send_file(SHARED_PLOTLY_JS)
            return
        if p.startswith("/assets/vendor/"):
            rel = p.removeprefix("/assets/vendor/")
            cand = (SHARED_HFT_STATIC / "vendor" / rel).resolve()
            if cand.is_relative_to((SHARED_HFT_STATIC / "vendor").resolve()):
                self.send_file(cand)
                return
        if p.startswith("/assets/"):
            rel = p.removeprefix("/assets/")
            cand = (STATIC_DIR / rel).resolve()
            if cand.is_relative_to(STATIC_DIR.resolve()):
                self.send_file(cand)
                return

        if p == "/api/sniper/state":
            tf = (qs.get("period", ["M5"])[0] or "M5").upper()
            self.send_json(self.server.engine.get_snapshot(timeframe=tf))
            return

        self.send_json({"message": "Ruta no encontrada."}, HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        if not self._same_origin():
            self.send_json({"message": "Origen no permitido."}, HTTPStatus.FORBIDDEN)
            return
        try:
            payload = self.read_json()
        except Exception:
            self.send_json({"message": "JSON inválido."}, HTTPStatus.BAD_REQUEST)
            return

        eng = self.server.engine
        try:
            if self.path == "/api/terminal":
                mode = str(payload.get("mode", "DEMO")).upper()
                ok = eng.connect(mode)
                if ok:
                    eng.scan_lead_lag(auto_execute=False)
                self.send_json(
                    {
                        "success": ok,
                        "message": f"Conectado a MT5 {mode} (Francotirador Macro Oro)." if ok else (eng.last_error or "No se pudo conectar."),
                    },
                    HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST,
                )
                return

            if self.path == "/api/sniper/profile":
                res = eng.set_profile(str(payload.get("profile", "balanced")))
                if eng.connector.is_connected:
                    eng.scan_lead_lag(auto_execute=False)
                self.send_json({"success": True, **res, "message": f"Perfil activo: {res['label']}."})
                return

            if self.path == "/api/sniper/auto_trade":
                enabled = bool(payload.get("enabled", False))
                risk_pct = payload.get("risk_pct")
                st = eng.set_auto_trade(enabled, float(risk_pct) if risk_pct is not None else None)
                self.send_json({
                    "success": True,
                    **st,
                    "message": f"Piloto Francotirador Macro {'ACTIVADO' if st['auto_trade'] else 'PAUSADO'} (Riesgo <= {st['risk_pct']:.2f}%).",
                })
                return

            if self.path == "/api/sniper/scan":
                res = eng.scan_lead_lag(auto_execute=False)
                self.send_json(res, HTTPStatus.OK if res.get("success") else HTTPStatus.BAD_REQUEST)
                return

            if self.path == "/api/sniper/execute":
                act = str(payload.get("action", "AUTO")).upper()
                risk_pct = float(payload.get("risk_pct", eng.risk_pct))
                res = eng.execute_sniper(action=act, risk_pct=risk_pct)
                self.send_json(res, HTTPStatus.OK if res.get("success") else HTTPStatus.BAD_REQUEST)
                return

            if self.path == "/api/sniper/close":
                if payload.get("all") is True:
                    res = eng.close_gold_positions(ticket=None)
                else:
                    res = eng.close_gold_positions(ticket=int(payload.get("ticket", 0)))
                self.send_json(res, HTTPStatus.OK if res.get("success") else HTTPStatus.BAD_REQUEST)
                return

            if self.path == "/api/sniper/chat":
                reply = handle_sniper_chat(eng, str(payload.get("message", "")))
                self.send_json({"success": True, "message": reply, "history": load_sniper_chat(limit=40)})
                return

            self.send_json({"message": "Endpoint no encontrado."}, HTTPStatus.NOT_FOUND)
        except Exception as exc:
            logging.exception("Error POST en Francotirador Macro")
            self.send_json({"success": False, "message": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default=8030, type=int)
    args = parser.parse_args()
    with MacroSniperServer(args.port) as server:
        print(f"Nexus Gold Macro Sniper: http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.engine.disconnect()


if __name__ == "__main__":
    main()

"""
Servidor Web de `Nexus Gold v4+ Institutional Pro` (`Puerto 8040`).
Muestra en tiempo real y en palabras simples qué está viendo, por qué filtra o dispara,
los muros de $10/$50, la aceleración Bid/Ask y la Pirámide de Riesgo Cero.
"""

from __future__ import annotations

import argparse
import json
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

from src.v4_pro.orchestrator import GoldV4ProOrchestrator, _json_clean

STATIC_DIR = Path(__file__).resolve().parent / "static"
SHARED_VENDOR = ROOT / "src" / "hft" / "static" / "vendor"
SHARED_PLOTLY = ROOT / "src" / "web" / "static" / "vendor" / "plotly-2.35.2.min.js"


class V4ProServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, port: int = 8040):
        self.engine = GoldV4ProOrchestrator(risk_pct=2.0, auto_trade=False)
        self.engine.try_auto_connect_visible_terminal()
        self.engine.start_background_threads()
        super().__init__(("127.0.0.1", port), V4ProHandler)

    def server_close(self) -> None:
        self.engine.stop_background_threads()
        super().server_close()


class V4ProHandler(BaseHTTPRequestHandler):
    server: V4ProServer

    def log_message(self, format: str, *args: object) -> None:
        return

    def send_json(self, data: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
        raw = json.dumps(_json_clean(data), ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def send_file(self, path: Path) -> None:
        if not path.is_file():
            self.send_json({"message": "No encontrado."}, HTTPStatus.NOT_FOUND)
            return
        raw = path.read_bytes()
        ctype, _ = mimetypes.guess_type(str(path))
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype or "application/octet-stream")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        p = parsed.path
        qs = parse_qs(parsed.query)
        if p == "/":
            self.send_file(STATIC_DIR / "index.html")
            return
        if p == "/assets/plotly.js":
            self.send_file(SHARED_PLOTLY)
            return
        if p.startswith("/assets/vendor/"):
            rel = p.removeprefix("/assets/vendor/")
            cand = (SHARED_VENDOR / rel).resolve()
            if cand.is_relative_to(SHARED_VENDOR.resolve()):
                self.send_file(cand)
                return
        if p == "/api/v4/state":
            tf = (qs.get("period", ["M1"])[0] or "M1").upper()
            self.send_json(self.server.engine.get_snapshot(timeframe=tf))
            return
        self.send_json({"message": "Ruta no encontrada."}, HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        origin = self.headers.get("Origin")
        if origin:
            pu = urlparse(origin)
            if pu.hostname not in ("127.0.0.1", "localhost"):
                self.send_json({"message": "Origen no permitido."}, HTTPStatus.FORBIDDEN)
                return
        length = int(self.headers.get("Content-Length", "0") or 0)
        payload = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
        eng = self.server.engine

        if self.path == "/api/terminal":
            mode = str(payload.get("mode", "DEMO")).upper()
            ok = eng.connect(mode)
            if ok:
                eng.scan_and_evaluate(auto_execute=False)
            self.send_json(
                {"success": ok, "message": f"Conectado a MT5 {mode} (v4+ Institutional Pro)." if ok else eng.last_error},
                HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST,
            )
            return
        if self.path == "/api/v4/auto_trade":
            st = eng.set_auto_trade(bool(payload.get("enabled", False)), payload.get("risk_pct"))
            self.send_json({"success": True, **st, "message": f"Piloto v4+ {'ACTIVO' if st['auto_trade'] else 'EN PAUSA'} (<= {st['risk_pct']:.2f}%)."})
            return
        if self.path == "/api/v4/scan":
            res = eng.scan_and_evaluate(auto_execute=False)
            self.send_json(res, HTTPStatus.OK if res.get("success") else HTTPStatus.BAD_REQUEST)
            return
        if self.path == "/api/v4/execute":
            res = eng.execute_manual(str(payload.get("action", "AUTO")), payload.get("risk_pct"))
            self.send_json(res, HTTPStatus.OK if res.get("success") else HTTPStatus.BAD_REQUEST)
            return
        if self.path == "/api/v4/close":
            res = eng.close_gold_positions(None if payload.get("all") else int(payload.get("ticket", 0)))
            self.send_json(res, HTTPStatus.OK if res.get("success") else HTTPStatus.BAD_REQUEST)
            return
        self.send_json({"message": "No encontrado."}, HTTPStatus.NOT_FOUND)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default=8040, type=int)
    args = parser.parse_args()
    with V4ProServer(args.port) as srv:
        print(f"Nexus Gold v4+ Institutional Pro: http://127.0.0.1:{srv.server_port}", flush=True)
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            srv.engine.disconnect()


if __name__ == "__main__":
    main()

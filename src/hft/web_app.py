"""
Servidor Web Local de Nexus HFT Turbo (Puerto 8020).
Interfaz institucional de alta frecuencia con gráfico M1/M5/M15/H1 + VWAP + EMAs,
Radar de Order Flow (Ticks/s, Tick Delta %), vector Precio A -> Precio B,
Comité HFT de 5 nodos y gestión ultrarrápida de posiciones (lazo 200ms).
"""

from __future__ import annotations

import argparse
import gzip
import json
import logging
import os
import sys
from functools import lru_cache
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlsplit

from plotly.offline import get_plotlyjs

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.hft.engine import NexusHFTEngine, _json_clean
from src.hft.gold_isolation import handle_hft_gold_chat, load_hft_chat_history

HFT_STATIC = Path(__file__).resolve().parent / "static"
VENDOR_STATIC = ROOT / "src" / "web" / "static" / "vendor"

ASSETS = {
    "/": (HFT_STATIC / "index.html", "text/html; charset=utf-8", "no-store"),
    "/assets/hft.css": (HFT_STATIC / "hft.css", "text/css; charset=utf-8", "no-store"),
    "/assets/hft.js": (HFT_STATIC / "hft.js", "text/javascript; charset=utf-8", "no-store"),
    "/assets/vendor/bootstrap.min.css": (VENDOR_STATIC / "bootstrap.min.css", "text/css; charset=utf-8", "private, max-age=86400"),
    "/assets/vendor/bootstrap.bundle.min.js": (VENDOR_STATIC / "bootstrap.bundle.min.js", "text/javascript; charset=utf-8", "private, max-age=86400"),
    "/assets/vendor/bootstrap-icons.min.css": (VENDOR_STATIC / "bootstrap-icons.min.css", "text/css; charset=utf-8", "private, max-age=86400"),
    "/assets/vendor/fonts/bootstrap-icons.woff2": (VENDOR_STATIC / "fonts" / "bootstrap-icons.woff2", "font/woff2", "private, max-age=86400"),
}


@lru_cache(maxsize=2)
def plotly_bundle(compressed: bool) -> bytes:
    bundle = get_plotlyjs().encode("utf-8")
    return gzip.compress(bundle, compresslevel=5) if compressed else bundle


class HFTPanelServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"

    def __init__(
        self,
        port: int = 8020,
        engine: Optional[NexusHFTEngine] = None,
        *,
        start_background: bool = True,
        auto_connect_visible: bool = True,
    ):
        self.engine = engine or NexusHFTEngine()
        super().__init__(("127.0.0.1", port), HFTPanelHandler)
        if auto_connect_visible:
            try:
                self.engine.try_auto_connect_visible_terminal()
            except Exception:
                pass
        if start_background:
            self.engine.start_background_threads()

    def server_close(self) -> None:
        self.engine.stop_background_threads()
        super().server_close()


class HFTPanelHandler(BaseHTTPRequestHandler):
    server: HFTPanelServer
    timeout = 15

    def log_request(self, code="-", size="-"):
        if str(code).startswith("5"):
            super().log_request(code, size)

    def local_host(self) -> bool:
        port = self.server.server_port
        return self.headers.get("Host") in {f"127.0.0.1:{port}", f"localhost:{port}"}

    def send_body(self, payload: bytes, content_type: str, status=HTTPStatus.OK, cache="no-store", encoding=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
        )
        if encoding:
            self.send_header("Content-Encoding", encoding)
            self.send_header("Vary", "Accept-Encoding")
        self.end_headers()
        self.wfile.write(payload)

    def send_json(self, data, status=HTTPStatus.OK):
        payload = json.dumps(_json_clean(data), ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_body(payload, "application/json; charset=utf-8", status)

    def _read_json_body(self) -> dict:
        length = int(self.headers.get("Content-Length", 0) or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}

    def do_GET(self):
        if not self.local_host():
            self.send_json({"message": "Dirección local requerida."}, HTTPStatus.FORBIDDEN)
            return
        target = urlsplit(self.path)
        path = target.path
        try:
            if path == "/api/hft/state":
                q = parse_qs(target.query, keep_blank_values=True, max_num_fields=6)
                focus = q.get("symbol", [None])[0]
                tf = q.get("period", ["M1"])[0]
                snap = self.server.engine.get_snapshot(focus=focus, timeframe=tf)
                snap["chat_history"] = load_hft_chat_history(limit=40)
                self.send_json(snap)
            elif path == "/assets/plotly.js":
                compress = "gzip" in self.headers.get("Accept-Encoding", "")
                self.send_body(
                    plotly_bundle(compress),
                    "text/javascript; charset=utf-8",
                    cache="private, max-age=3600",
                    encoding="gzip" if compress else None,
                )
            elif path in ASSETS:
                file_path, mime, cache = ASSETS[path]
                self.send_body(file_path.read_bytes(), mime, cache=cache)
            else:
                self.send_json({"message": "Ruta no encontrada."}, HTTPStatus.NOT_FOUND)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            logging.exception("Error GET en Nexus HFT")
            self.send_json({"message": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self):
        if not self.local_host() or self.headers.get("Origin") != f"http://{self.headers.get('Host')}":
            self.send_json({"message": "Origen no permitido."}, HTTPStatus.FORBIDDEN)
            return
        try:
            payload = self._read_json_body()
            engine = self.server.engine

            if self.path == "/api/terminal":
                mode = str(payload.get("mode", "")).strip()
                if mode == "disconnect":
                    engine.disconnect()
                    self.send_json({"success": True, "message": "Terminal desconectado."})
                elif mode in ("DEMO", "REAL"):
                    if engine.connect(mode):
                        snap = engine.scan_all_microstructure(auto_execute=False)
                        self.send_json({"success": True, "message": f"Conectado a MT5 {mode}.", "state": snap})
                    else:
                        self.send_json(
                            {"success": False, "message": engine.last_error or "No se pudo conectar a MT5."},
                            HTTPStatus.SERVICE_UNAVAILABLE,
                        )
                else:
                    self.send_json({"success": False, "message": "Modo inválido."}, HTTPStatus.BAD_REQUEST)
                return

            if self.path == "/api/hft/strategy":
                ver = str(payload.get("version", "v1")).strip().lower()
                res = engine.set_strategy_version(ver)
                lbl_map = {
                    "v1": "v1 (Original Viernes Base · 5 Hz)",
                    "v2": "v2 (Oro Optimizado H4 · 5 Hz)",
                    "v3": "v3 (Apex Quantum · 20 Hz Ultra-Frecuencia M1)",
                }
                self.send_json({"success": True, **res, "message": f"Motor HFT activo: {lbl_map.get(res['strategy_version'], 'v1')}."})
                return

            if self.path == "/api/hft/auto_trade":
                enabled = bool(payload.get("enabled", False))
                risk_pct = float(payload["risk_pct"]) if payload.get("risk_pct") is not None else None
                res = engine.set_auto_trade(enabled, risk_pct=risk_pct)
                self.send_json({
                    "success": True,
                    **res,
                    "message": f"Piloto HFT {'ACTIVADO' if res['auto_trade'] else 'PAUSADO'} (Riesgo {res['risk_pct']:.2f}%).",
                })
                return

            if self.path == "/api/hft/scan":
                snap = engine.scan_all_microstructure(auto_execute=False)
                self.send_json({"success": bool(snap.get("connected", True)), "state": snap})
                return

            if self.path == "/api/hft/execute":
                symbol = str(payload.get("symbol", "XAUUSD"))
                action = str(payload.get("action", "AUTO")).upper()
                risk_pct = float(payload["risk_pct"]) if payload.get("risk_pct") is not None else None
                preview = bool(payload.get("preview_only", False))
                res = engine.execute_manual_or_auto_scalp(
                    symbol=symbol,
                    action=action,
                    risk_pct=risk_pct,
                    preview_only=preview,
                )
                status = HTTPStatus.OK if res.get("success") else HTTPStatus.BAD_REQUEST
                self.send_json(res, status)
                return

            if self.path == "/api/hft/close":
                if not engine.connector.is_connected:
                    self.send_json({"success": False, "message": "MT5 no conectado."}, HTTPStatus.BAD_REQUEST)
                    return
                if payload.get("all") is True:
                    res = engine.close_gold_positions(ticket=None)
                    self.send_json(res, HTTPStatus.OK if res.get("success") else HTTPStatus.BAD_REQUEST)
                else:
                    ticket = int(payload.get("ticket", 0))
                    if ticket <= 0:
                        self.send_json({"success": False, "message": "Ticket inválido."}, HTTPStatus.BAD_REQUEST)
                        return
                    res = engine.close_gold_positions(ticket=ticket)
                    self.send_json(res, HTTPStatus.OK if res.get("success") else HTTPStatus.BAD_REQUEST)
                return

            if self.path == "/api/hft/chat":
                user_msg = str(payload.get("message", "")).strip()
                reply = handle_hft_gold_chat(engine, user_msg)
                self.send_json({"success": True, "message": reply, "history": load_hft_chat_history(limit=40)})
                return

            self.send_json({"message": "Endpoint no encontrado."}, HTTPStatus.NOT_FOUND)
        except Exception as exc:
            logging.exception("Error POST en Nexus HFT")
            self.send_json({"success": False, "message": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default=8020, type=int)
    args = parser.parse_args()
    with HFTPanelServer(args.port) as server:
        print(f"Nexus HFT Turbo: http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.engine.disconnect()


if __name__ == "__main__":
    main()

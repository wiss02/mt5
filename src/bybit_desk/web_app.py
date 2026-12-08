"""
Servidor Web Independiente de Nexus Bybit v5 (`http://127.0.0.1:8050`).
Expone la Sala de Mando del Enjambre IA de Emboscadas + Motor Cuántico de Libro de Órdenes L2.
"""

from __future__ import annotations

import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plotly.offline import get_plotlyjs

from src.bybit_desk.orchestrator import BybitQuantumOrchestrator, _json_clean

STATIC_DIR = Path(__file__).resolve().parent / "static"
VENDOR_STATIC = ROOT / "src" / "web" / "static" / "vendor"
_PLOTLY_BYTES: bytes | None = None
_ORCHESTRATOR: BybitQuantumOrchestrator | None = None


def get_orchestrator() -> BybitQuantumOrchestrator:
    global _ORCHESTRATOR
    if _ORCHESTRATOR is None:
        _ORCHESTRATOR = BybitQuantumOrchestrator(
            risk_pct=2.0,
            auto_trade=False,
            mirror_capital_usdt=100.0,
            max_leverage=4.0,
        )
    return _ORCHESTRATOR


class BybitDeskHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _send_json(self, payload: Dict[str, Any], status: int = 200) -> None:
        raw = json.dumps(_json_clean(payload), ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _check_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True
        parsed = urlparse(origin)
        return parsed.hostname in ("127.0.0.1", "localhost")

    def _read_body(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(min(length, 65_536)).decode("utf-8", errors="replace")
        try:
            data = json.loads(raw)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        orch = get_orchestrator()
        if path in ("/", "/index.html"):
            html = (STATIC_DIR / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
            return

        if path == "/bybit_ui.css" and (STATIC_DIR / "bybit_ui.css").exists():
            css = (STATIC_DIR / "bybit_ui.css").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/css; charset=utf-8")
            self.send_header("Content-Length", str(len(css)))
            self.end_headers()
            self.wfile.write(css)
            return

        if path == "/bybit_ui.js" and (STATIC_DIR / "bybit_ui.js").exists():
            js = (STATIC_DIR / "bybit_ui.js").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(js)))
            self.end_headers()
            self.wfile.write(js)
            return

        if path == "/assets/plotly.js":
            global _PLOTLY_BYTES
            if _PLOTLY_BYTES is None:
                _PLOTLY_BYTES = get_plotlyjs().encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(_PLOTLY_BYTES)))
            self.send_header("Cache-Control", "private, max-age=86400")
            self.end_headers()
            self.wfile.write(_PLOTLY_BYTES)
            return

        vendor_map = {
            "/assets/vendor/bootstrap.min.css": (VENDOR_STATIC / "bootstrap.min.css", "text/css; charset=utf-8"),
            "/assets/vendor/bootstrap.bundle.min.js": (VENDOR_STATIC / "bootstrap.bundle.min.js", "application/javascript; charset=utf-8"),
            "/assets/vendor/bootstrap-icons.min.css": (VENDOR_STATIC / "bootstrap-icons.min.css", "text/css; charset=utf-8"),
            "/assets/vendor/fonts/bootstrap-icons.woff2": (VENDOR_STATIC / "fonts" / "bootstrap-icons.woff2", "font/woff2"),
        }
        if path in vendor_map and vendor_map[path][0].exists():
            raw_v = vendor_map[path][0].read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", vendor_map[path][1])
            self.send_header("Content-Length", str(len(raw_v)))
            self.send_header("Cache-Control", "private, max-age=86400")
            self.end_headers()
            self.wfile.write(raw_v)
            return

        if path == "/api/bybit/state":
            self._send_json(orch.build_state_snapshot())
            return

        if path == "/api/bybit/focus":
            qs = parse_qs(parsed.query)
            sym = (qs.get("symbol") or [None])[0]
            tf = (qs.get("tf") or ["M5"])[0]
            self._send_json(orch.get_symbol_focus_inspect(sym, timeframe=tf))
            return

        self._send_json({"error": "Ruta no encontrada."}, status=404)

    def do_POST(self) -> None:
        if not self._check_origin():
            self._send_json({"success": False, "error": "Origen no autorizado."}, status=403)
            return

        path = urlparse(self.path).path
        body = self._read_body()
        orch = get_orchestrator()

        if path == "/api/bybit/controls":
            res = orch.set_controls(
                auto_trade=body["auto_trade"] if "auto_trade" in body else None,
                risk_pct=body.get("risk_pct"),
                mirror_capital_usdt=body["mirror_capital_usdt"] if "mirror_capital_usdt" in body else -1.0,
                ai_ambush_enabled=body["ai_ambush_enabled"] if "ai_ambush_enabled" in body else None,
                ai_provider_mode=body.get("ai_provider_mode"),
            )
            self._send_json({"success": True, **res})
            return

        if path == "/api/bybit/mode":
            mode = str(body.get("mode") or "DEMO").upper()
            ok = orch.connect(mode)
            self._send_json({
                "success": ok,
                "mode": orch.connector.active_mode,
                "error": orch.last_error if not ok else "",
            })
            return

        if path == "/api/bybit/demo_funds":
            amt = float(body.get("amount_usdt") or 100.0)
            res = orch.connector.apply_demo_funds(amt)
            if res.get("success"):
                orch.scan_universe()
            self._send_json(res)
            return

        if path == "/api/bybit/scan":
            snap = orch.scan_universe()
            self._send_json({"success": True, "state": snap})
            return

        if path == "/api/bybit/execute":
            sym = str(body.get("symbol") or "")
            act = body.get("action")
            res = orch.execute_manual_order(sym, act)
            self._send_json(res)
            return

        if path == "/api/bybit/close":
            sym = str(body.get("symbol") or "")
            res = orch.close_symbol_position(sym)
            self._send_json(res)
            return

        self._send_json({"success": False, "error": "Ruta POST no encontrada."}, status=404)


def main() -> None:
    parser = argparse.ArgumentParser(description="Nexus Bybit v5 Quantum & AI Ambush Desk")
    parser.add_argument("--port", type=int, default=8050)
    parser.add_argument("--auto", action="store_true", help="Iniciar con Auto-Trade activado")
    args = parser.parse_args()

    orch = get_orchestrator()
    if args.auto:
        orch.set_controls(auto_trade=True)
    orch.connect()
    orch.start_background_loops()

    server = ThreadingHTTPServer(("127.0.0.1", args.port), BybitDeskHandler)
    print(f"Nexus Bybit v5 Quantum & AI Ambush Desk activo en: http://127.0.0.1:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        orch.stop()
        server.server_close()


if __name__ == "__main__":
    main()

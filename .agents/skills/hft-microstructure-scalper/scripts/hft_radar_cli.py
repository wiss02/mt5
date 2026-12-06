"""
CLI cuantitativo para la skill `hft-microstructure-scalper`.
Lee data/hft_live_state.json o escanea MT5 en vivo con Order Flow y Microestructura.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
if not (ROOT / "src").exists():
    for parent in Path(__file__).resolve().parents:
        if (parent / "src").exists():
            ROOT = parent
            break
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from src.hft.engine import HFT_STATE_FILE, NexusHFTEngine


def main() -> None:
    parser = argparse.ArgumentParser(description="Radar HFT de Order Flow y Microestructura (MT5).")
    parser.add_argument("--symbol", default="ALL", help="Símbolo (XAUUSD, NAS100, USOIL, etc.) o ALL.")
    parser.add_argument("--mode", default="DEMO", choices=["DEMO", "REAL"], help="Terminal MT5 (DEMO o REAL).")
    parser.add_argument("--live", action="store_true", help="Conectar a MT5 en vivo en lugar de leer el estado guardado.")
    args = parser.parse_args()

    if not args.live:
        if HFT_STATE_FILE.exists():
            data = json.loads(HFT_STATE_FILE.read_text(encoding="utf-8"))
            if args.symbol.upper() != "ALL":
                assets = [
                    a for a in data.get("assets", [])
                    if str(a.get("symbol", "")).upper() == args.symbol.upper()
                    or str(a.get("broker_symbol", "")).upper() == args.symbol.upper()
                ]
                data = {"mode": data.get("mode"), "last_update": data.get("last_update"), "assets": assets}
            print(json.dumps(data, indent=2, ensure_ascii=False))
            return
        print(json.dumps({"error": "No existe data/hft_live_state.json todavía. Usa --live con MT5 abierto."}, indent=2, ensure_ascii=False))
        return

    engine = NexusHFTEngine()
    with contextlib.redirect_stdout(io.StringIO()):
        ok = engine.connect(args.mode)
    if not ok:
        print(json.dumps({"success": False, "error": engine.last_error or "No se pudo conectar a MT5."}, indent=2, ensure_ascii=False))
        return
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            if args.symbol.upper() == "ALL":
                res = engine.scan_all_microstructure(auto_execute=False)
            else:
                res = engine.scan_symbol(args.symbol.upper())
        print(json.dumps(res, indent=2, ensure_ascii=False, default=str))
    finally:
        with contextlib.redirect_stdout(io.StringIO()):
            engine.disconnect()


if __name__ == "__main__":
    main()

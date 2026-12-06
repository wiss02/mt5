"""
Ejecutor CLI de Nexus HFT Gold Turbo (Exclusivo Oro XAUUSD · Order Flow + Microestructura).
Escanea XAUUSD en MT5 (DEMO o REAL) y muestra la tabla en vivo.
"""

from __future__ import annotations

import argparse
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from src.hft.engine import NexusHFTEngine

console = Console()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", default="DEMO", choices=["DEMO", "REAL"], help="Terminal MT5 (DEMO o REAL).")
    parser.add_argument("--risk", default=2.0, type=float, help="Riesgo por operación <= 2.0%%.")
    parser.add_argument("--auto-trade", action="store_true", help="Habilitar ejecución automática si pasa el comité.")
    args = parser.parse_args()

    console.print(
        Panel.fit(
            f"[bold gold1]🥇 Nexus HFT Gold Turbo — Exclusivo Oro (XAUUSD)[/bold gold1]\n"
            f"Modo: {args.mode} | Riesgo máx.: {min(2.0, max(0.25, args.risk)):.2f}% | Auto-Trade: {'ON' if args.auto_trade else 'OFF'}",
            border_style="yellow",
        )
    )

    engine = NexusHFTEngine(risk_pct=args.risk, auto_trade=args.auto_trade, gold_only=True)
    if not engine.connect(args.mode):
        console.print(f"[bold red]❌ Error conectando a MT5 {args.mode}: {engine.last_error}[/bold red]")
        return

    try:
        snap = engine.scan_all_microstructure(auto_execute=args.auto_trade)
        table = Table(title="🥇 Radar HFT Oro (XAUUSD · Order Flow + Precio A -> Precio B)", style="yellow")
        table.add_column("Símbolo", style="bold white")
        table.add_column("Ticks/s", justify="right")
        table.add_column("Delta %", justify="right")
        table.add_column("Estado Cinta")
        table.add_column("Rango 6h", justify="right")
        table.add_column("Precio A -> Precio B")
        table.add_column("SL / 1:2 / TP")
        table.add_column("Lote <=2%", justify="right")
        table.add_column("Veredicto", style="bold")

        for a in snap.get("assets", []):
            fl = a.get("tick_flow", {})
            mc = a.get("microstructure", {})
            pl = a.get("entry_plan", {})
            verdict = a.get("verdict", "HOLD")
            v_style = "[green]BUY[/green]" if verdict == "BUY" else ("[red]SELL[/red]" if verdict == "SELL" else "[dim]HOLD[/dim]")
            delta = float(fl.get("tick_delta_pct", 0.0) or 0.0)
            sl_tp = (
                f"{pl.get('optimal_sl')} / {pl.get('target_1_to_2')} / {pl.get('optimal_tp')}"
                if pl.get("success")
                else "-"
            )
            table.add_row(
                str(a.get("broker_symbol") or a.get("symbol")),
                f"{fl.get('ticks_per_sec', 0):.2f}",
                f"{delta:+.1f}%",
                str(fl.get("absorption_state", "-")),
                f"{mc.get('range_pos_pct', '-')}%",
                f"{a.get('price_a', '-')} -> {a.get('price_b', '-')}",
                sl_tp,
                str(pl.get("recommended_lot", "-")),
                f"{v_style} ({a.get('hft_score', 0)})",
            )
        console.print(table)
        console.print(f"\n[bold green]✅ Estado HFT guardado en {engine.state_file}[/bold green]")
    finally:
        engine.disconnect()


if __name__ == "__main__":
    main()

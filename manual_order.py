"""
Script Interactivo para el Bot Gestor de Entrada y Riesgo al 2%.
1. Analiza profundamente la estructura (H1, M15, M5, Swings, ATR y Spread).
2. Ubica el Stop Loss estructural óptimo (o usa los pips indicados si se pasan manualmente).
3. Calcula el lotaje exacto al 2% del balance.
4. Fija bloqueo de rentabilidad en 1:2 (+1.2R asegurado) y TP amplio (1:3) para dejar correr.
"""

import sys
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from src.core.mt5_connector import MT5Connector
from src.core.manual_trader import ManualTrader

console = Console()

def run_manual_trade():
    console.print(Panel.fit(
        "[bold green]🤖 BOT GESTOR DE ENTRADA Y RIESGO AL 2%[/bold green]\n"
        "Análisis profundo Multi-Temporal + Candado 1:2 + Seguimiento Dinámico de Mercado",
        border_style="green"
    ))

    mode = "DEMO"
    if len(sys.argv) > 1 and sys.argv[1].upper() in ["DEMO", "REAL"]:
        mode = sys.argv[1].upper()

    connector = MT5Connector(active_mode=mode)
    if not connector.connect():
        console.print("[bold red]❌ No se pudo conectar a MT5.[/bold red]")
        return

    account = connector.get_account_summary()
    balance = account.get("balance", 0.0)
    currency = account.get("currency", "")

    console.print(f"Cuenta Activa: [cyan]{account.get('login')}[/cyan] ({mode}) | Balance: [bold green]{balance:.2f} {currency}[/bold green]")

    trader = ManualTrader(connector, risk_pct=2.0)

    symbol = sys.argv[2] if len(sys.argv) > 2 else "EURUSD"
    action = sys.argv[3].upper() if len(sys.argv) > 3 else "AUTO"
    sl_pips = float(sys.argv[4]) if len(sys.argv) > 4 else None

    console.print(f"\n[yellow]🔍 Analizando profundamente la estructura de {symbol} (H1 + M15 + M5)...[/yellow]")
    preview = trader.preview_entry(symbol=symbol, action=None if action == "AUTO" else action, risk_pct=2.0, tp_ratio=3.0)
    if preview.get("success"):
        console.print(
            f" • Dirección Óptima: [bold cyan]{preview['action']}[/bold cyan] (Calidad: {preview['entry_quality_score']}/100)\n"
            f" • Entrada: [white]{preview['entry_price']}[/white] | SL Estructural: [red]{preview['optimal_sl']}[/red] ({preview['sl_pips']} pips)\n"
            f" • Meta Candado 1:2: [yellow]{preview['target_1_to_2']}[/yellow] (asegura SL en {preview['locked_profit_sl_at_1_2']})\n"
            f" • Take Profit Inicial (1:3): [green]{preview['optimal_tp']}[/green] | Lote al 2%: [bold green]{preview['recommended_lot']}[/bold green]"
        )

    res = trader.execute_order(
        symbol=symbol,
        action=action,
        sl_pips=sl_pips,
        tp_ratio=3.0,
        risk_pct=2.0
    )

    if not res.get("success"):
        console.print(f"\n[bold red]❌ Operación no ejecutada:[/bold red] {res.get('error')}")
    else:
        console.print("\n[bold green]✅ ¡ENTRADA INTELIGENTE EJECUTADA Y BAJO GESTIÓN DINÁMICA![/bold green]")
        table = Table(title="Detalles de la Operación Protegida", style="green")
        table.add_column("Propiedad", style="cyan")
        table.add_column("Valor", style="white")
        for k, v in res.items():
            if k != "success":
                table.add_row(k.replace("_", " ").title(), str(v))
        console.print(table)

    connector.disconnect()

if __name__ == "__main__":
    run_manual_trade()

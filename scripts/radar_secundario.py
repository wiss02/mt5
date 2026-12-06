"""Panel local de investigación que utiliza trader-scanner sin conectar a MT5."""
import json
import subprocess
import sys
import threading
import time
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from datetime import datetime, timezone
from urllib.parse import urlencode, urlsplit
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import radar_historial as history
from src.core.risk_calculator import RiskCalculator
SCANNER = ROOT / "data/day-trader-skill/trader-scanner/scan.py"
DATA = ROOT / "data/radar_secundario"
UNIVERSE = DATA / "universe.txt"
JOURNAL = DATA / "seguimiento.sqlite3"
LOCK = threading.Lock()
CFD = {"status": "Esperando catálogo MT5", "rows": [], "total": 0, "time": ""}
STATE = {"status": "Preparando el catálogo", "total": 0, "processed": 0,
         "scanned": 0, "failed": 0, "hits": [], "date": "Pendiente"}


def nexus_read(path):
    with urlopen("http://127.0.0.1:8000/api/" + path, timeout=8) as response:
        return json.load(response)


def analyze_broker():
    db = history.connect(JOURNAL)
    last_watch = {}
    context = None
    records = {}
    while True:
        try:
            catalog = nexus_read("spread-radar")
            if not catalog.get("connected") or not catalog.get("account_context"):
                raise ValueError("MT5 desconectado")
            if context != catalog["account_context"]:
                records.clear()
                context = catalog["account_context"]
                db.execute("UPDATE signals SET outcome='Indeterminado · cambió la conexión' WHERE account<>? AND outcome IS NULL", (context,))
                db.commit()
            quotes = {r["symbol"]: r for r in catalog["rows"]}
            records = {k: v for k, v in records.items() if k in quotes}
            pending = sorted(quotes, key=lambda name: records.get(name, {}).get("time", ""))
            bucket = int(time.time()) // 300
            active = [row[0] for row in db.execute(
                "SELECT DISTINCT symbol FROM signals WHERE account=? AND outcome IS NULL", (context,))
                if last_watch.get((context, row[0])) != bucket]
            for name in dict.fromkeys(active + pending[:4]):
                stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
                try:
                    data = nexus_read("structure?" + urlencode({"symbol": name}))
                except (OSError, ValueError):
                    records[name] = {"time": stamp, "state": "SIN_DATOS", "summary": "Consulta de velas pendiente."}
                    if name in active:
                        history.observe(db, JOURNAL, context, name, {}, nexus_read)
                        last_watch[context, name] = bucket
                    continue
                if data.get("account_context") != context:
                    raise ValueError("Cambió la cuenta MT5")
                records[name] = {**data["structure"], "cost": data.get("spread_atr_pct"), "time": stamp}
                if not (RiskCalculator.is_oil_symbol(name) and data["structure"].get("direction") == "BULLISH"):
                    history.observe(db, JOURNAL, context, name, data["structure"], nexus_read)
                elif name in active:
                    history.observe(db, JOURNAL, context, name, {}, nexus_read)
                last_watch[context, name] = bucket
            priority = {"CONFIRMADO": 0, "RUPTURA": 1, "SIN_CAMBIO": 2}
            rows = sorted((dict(record, **quotes[name]) for name, record in records.items() if name in quotes),
                          key=lambda r: (priority.get(r["state"], 3), r["spread_bps"]))
            with LOCK:
                CFD.update(status="Conectado a Nexus", rows=rows, total=len(quotes), time=catalog["captured_at"])
        except (OSError, ValueError, KeyError) as error:
            records.clear()
            with LOCK:
                CFD.update(status=f"Esperando datos del bróker · {error}", rows=[], total=0, time="")
        time.sleep(15)


def broker_view(data):
    cards = []
    for r in data["rows"]:
        cost = "pendiente" if r.get("cost") is None else f"{r['cost']:g}% del ATR M15"
        cards.append(f"""<article><header><b>{escape(r['symbol'])}</b> · {escape(r['state'].replace('_', ' ').lower())}</header>
          <p>{escape(r['summary'])}</p><small>Bid {r['bid']:g} · Ask {r['ask']:g} · Spread {r['spread_bps']:.2f} pb
          · Coste relativo: {cost}<br>Revisión: {escape(r['time'])}</small></article>""")
    return f"""<h1>Radar de CFD</h1><strong>{escape(data['status'])}</strong>
    <p>{len(cards)} de {data['total']} instrumentos con cotización válida revisados.
    Catálogo MT5: {escape(data['time'])}</p>
    <details><summary>Cómo se analiza cada instrumento</summary><p>El radar busca un cierre de 15 minutos
    que rompa la secuencia previa de máximos y mínimos. Comprueba después si el precio volvió al nivel
    y cerró a favor en 5 minutos. Muestra primero los retesteos confirmados, luego las rupturas pendientes.
    El porcentaje de ATR compara el spread con el recorrido típico de una vela de 15 minutos.</p></details>
    <section>{''.join(cards)}</section>"""


def run_scanner(*args):
    return subprocess.run([sys.executable, str(SCANNER), *args], cwd=DATA,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=150)


def analyze():
    DATA.mkdir(exist_ok=True)
    while True:
        try:
            if not UNIVERSE.exists() or time.time() - UNIVERSE.stat().st_mtime > 86400:
                temp = DATA / "universe.new"
                result = run_scanner("universe", "--out", str(temp), "--json")
                if result.returncode == 0 and temp.stat().st_size:
                    temp.replace(UNIVERSE)
                elif not UNIVERSE.exists():
                    raise ValueError("Nasdaq Trader no devolvió el catálogo.")
            symbols = [line.split("|")[0] for line in UNIVERSE.read_text(encoding="utf-8").splitlines() if line]
            if not symbols:
                raise ValueError("Catálogo vacío.")
            with LOCK:
                STATE.update(total=len(symbols), processed=0, scanned=0, failed=0,
                             hits=[], date="Pendiente", status="Analizando cierres diarios")
            for offset in range(0, len(symbols), 100):
                batch = symbols[offset:offset + 100]
                result = run_scanner("daily", "--symbols", ",".join(batch), "--json", "--no-write")
                doc = json.loads(result.stdout)
                if doc["failed"] == len(batch):
                    raise ValueError("Yahoo no devolvió gráficos para el lote.")
                with LOCK:
                    STATE["processed"] += len(batch)
                    STATE["scanned"] += doc["scanned"]
                    STATE["failed"] += doc["failed"]
                    STATE["hits"].extend(doc["hits"])
                    if doc["as_of"]:
                        STATE["date"] = doc["as_of"]
                time.sleep(3)
            with LOCK:
                STATE["status"] = "Ronda completa · próxima revisión en 6 horas"
            time.sleep(21600)
        except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
            with LOCK:
                STATE["status"] = f"Datos pendientes · reintento en un minuto ({error})"
            time.sleep(60)


class Panel(BaseHTTPRequestHandler):
    def do_GET(self):
        with LOCK:
            snapshot = json.dumps(STATE, ensure_ascii=False)
            broker = dict(CFD)
        if self.path == "/api/estado":
            body, mime = snapshot, "application/json"
        elif self.path == "/api/cfd":
            body, mime = json.dumps(broker, ensure_ascii=False), "application/json"
        elif urlsplit(self.path).path == "/":
            s = json.loads(snapshot)
            with history.connect(JOURNAL) as db:
                journal_html = history.history_view(db)
            rows = "".join(f"<tr><th>{escape(h['symbol'])}</th><td>{h['price']:.2f}</td>"
                           f"<td>{escape(', '.join(h['setups']))}</td></tr>" for h in s["hits"])
            body = f"""<!doctype html><html lang="es"><meta charset="utf-8">
            <meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="refresh" content="30">
            <title>Radar de CFD y acciones</title><style>body{{font:16px system-ui;background:#111b25;color:#eef5f5;
            max-width:850px;margin:auto;padding:4vw}} h1{{font-size:2.6rem}} p{{line-height:1.6}}
            table{{border-collapse:collapse;width:100%}}td,th{{padding:.7rem;text-align:left;border-bottom:1px solid #38505a}}
            section{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,270px),1fr));gap:12px;margin:18px 0}}
            article{{padding:16px;background:#1a2a36;border-radius:8px}} small{{color:#bfd1d7}}
            strong,a{{color:#7de1c2}}</style><nav><a href="#acciones">Ver escáner de acciones ↓</a></nav>
            {broker_view(broker)}{journal_html}<h2 id="acciones">Acciones · escáner de GitHub</h2><strong>{escape(s['status'])}</strong>
            <p>{s['processed']} de {s['total']} símbolos consultados · {s['scanned']} gráficos analizados ·
            {s['failed']} sin cotización recuperada.</p><p>Último cierre informado por el lote: {escape(s['date'])}.
            Fuente: Yahoo Finance · Mercado: acciones cotizadas en EE. UU.</p>
            <h2>Coincidencias de la ronda ({len(s['hits'])})</h2>
            <table><tr><th>Símbolo</th><th>Cierre (USD)</th><th>Patrón del escáner</th></tr>
            {rows or '<tr><td colspan="3">Todavía no hay coincidencias en esta ronda.</td></tr>'}</table></html>"""
            mime = "text/html"
        else:
            self.send_error(404)
            return
        payload = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


if __name__ == "__main__":
    with ThreadingHTTPServer(("127.0.0.1", 8010), Panel) as server:
        DATA.mkdir(exist_ok=True)
        with history.connect(JOURNAL) as db:
            history.initialize(db)
        threading.Thread(target=analyze, daemon=True).start()
        threading.Thread(target=analyze_broker, daemon=True).start()
        server.serve_forever()

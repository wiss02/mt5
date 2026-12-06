"""Registro prospectivo del radar. Los niveles y la cotización inicial quedan congelados."""
import json
import sqlite3
from pathlib import Path
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from html import escape
from urllib.parse import urlencode

WORKER = ThreadPoolExecutor(max_workers=1)
SKILLS = Path(__file__).resolve().parents[1] / ".agents" / "skills"


def panel_signals(path, context):
    if not context or not path.is_file():
        return []
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("""SELECT symbol,phase,entry,sl,tp,opened,outcome,reviews FROM signals
                             WHERE account=? ORDER BY id DESC LIMIT 12""", (context,))
        return [dict(row, reviews=json.loads(row["reviews"])) for row in rows]


def utc(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def connect(path):
    db = sqlite3.connect(path, timeout=8)
    db.row_factory = sqlite3.Row
    return db


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS signals (
        id INTEGER PRIMARY KEY, account TEXT, symbol TEXT, broken TEXT, side INTEGER,
        level REAL, opened INTEGER, deadline INTEGER, session TEXT, entry REAL, sl REAL,
        tp REAL, obstacle REAL, spread REAL, phase TEXT, outcome TEXT, cursor INTEGER,
        chart TEXT, events TEXT, reviews TEXT, UNIQUE(account,symbol,broken))""")
    db.commit()


def review(path, signal_id, event, dossier):
    from src.core.agy_bridge import get_agy_bridge
    from src.core.ai_profiles import load_bridge_status
    model = "sin modelo"
    try:
        bridge = get_agy_bridge()
        if not load_bridge_status().get("enabled") or not bridge.is_available():
            comment = "Puente pausado o no disponible."
        else:
            names = ["smc-liquidity-lens", "dynamic-sl-tp-architect", "risk-correlation-shield"]
            guides = "\n".join((SKILLS / name / "SKILL.md").read_text(encoding="utf-8") for name in names)
            prompt = ("Eres BearCritic del radar informativo. Aplica estas guías al dossier. "
                      "Indica en español qué observas sobre estructura, niveles y riesgo. "
                      "Identifica cualquier dato que falte sin inventarlo. "
                      "qué confirma o invalida esta señal. Usa solo estos datos. No uses herramientas. "
                      + guides + "\nDossier observado:\n" + json.dumps(dossier, ensure_ascii=False))
            # Usar rol ligero macro_radar (Gemini 3.8 Flash) respetando _bg_lock para no agotar Claude Opus ni competir con gatillos reales
            with bridge._bg_lock:
                response = bridge.invoke_with_fallback(
                    role_key="macro_radar",
                    prompt=prompt,
                    busy_label=f"Radar 8010 · {dossier.get('symbol', 'CFD')}",
                    timeout_sec=40,
                )
            model = response.get("model_label") or response.get("model_id") or "macro_radar"
            if response.get("success") and response.get("text"):
                comment = response["text"][:1200]
            else:
                comment = response.get("error") or "Sin respuesta del modelo."
    except Exception as err:
        comment = f"Revisión pendiente: {type(err).__name__}"
    with connect(path) as db:
        reviews = json.loads(db.execute("SELECT reviews FROM signals WHERE id=?", (signal_id,)).fetchone()[0])
        reviews.append(f"{utc(time.time())} · BearCritic · {model} · {event}: {comment}")
        db.execute("UPDATE signals SET reviews=? WHERE id=?", (json.dumps(reviews), signal_id))


def bars_from(snapshot, now):
    bars = []
    for b in snapshot["candles"]:
        stamp = datetime.fromisoformat(b["time"]).replace(tzinfo=timezone.utc).timestamp()
        start = int(stamp) - snapshot["broker_clock_offset_sec"]
        if start + 300 <= now:
            bars.append((start, b["open"], b["high"], b["low"], b["close"]))
    return sorted(bars)


def observe(db, path, ctx, symbol, signal, read):
    now = int(time.time())
    active = db.execute("SELECT * FROM signals WHERE account=? AND symbol=? AND outcome IS NULL",
                        (ctx, symbol)).fetchall()
    fresh = signal.get("state") in ("RUPTURA", "CONFIRMADO") and not db.execute(
        "SELECT 1 FROM signals WHERE account=? AND symbol=? AND broken=?",
        (ctx, symbol, signal.get("break_time"))).fetchone()
    if not active and not fresh:
        return
    snap = read("snapshot?" + urlencode(dict(symbol=symbol, watch=symbol, period="M5")))
    if snap.get("account_context") != ctx or snap.get("focus") != symbol:
        return
    bars = bars_from(snap, now)
    for row in active:
        advance(db, path, row, bars, now)
    if not fresh or len(bars) < 15 or now - bars[-1][0] > 600:
        return
    quote = next((q for q in snap["quotes"] if q.get("symbol") == symbol and q.get("freshness") == "Reciente"), None)
    if not quote:
        return
    side = 1 if signal["direction"] == "BULLISH" else -1
    spread = quote["ask"] - quote["bid"]
    entry = quote["ask"] if side == 1 else quote["bid"]
    level = signal["level"]
    last = bars[-5:]
    sl = min(level, *(b[3] for b in last)) if side == 1 else max(level, *(b[2] for b in last)) + spread
    distance = (entry - sl) * side
    if distance <= 0:
        return
    tp = entry + side * 2 * distance
    pivots = []
    for prev, mid, nxt in zip(bars, bars[1:], bars[2:]):
        field = 2 if side == 1 else 3
        price = mid[field]
        if (price-prev[field])*side > 0 and (price-nxt[field])*side > 0 and (price-entry)*side > 0:
            pivots.append(price)
    obstacle = min(pivots, key=lambda p: abs(entry-p)) if pivots else None
    hour = datetime.fromtimestamp(now, timezone.utc).hour
    boundary = next(h for h in (8,16,24) if h > hour)
    session = {8:"00–08 UTC",16:"08–16 UTC",24:"16–24 UTC"}[boundary]
    phase = signal["state"]
    event = f"{utc(now)} · {phase}"
    cur = db.execute("""INSERT INTO signals(account,symbol,broken,side,level,opened,deadline,session,
        entry,sl,tp,obstacle,spread,phase,cursor,chart,events,reviews)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (ctx,symbol,signal["break_time"],side,level,now,now//86400*86400+boundary*3600,session,
         entry,sl,tp,obstacle,spread,phase,(now+299)//300*300,json.dumps([b[4] for b in bars[-30:]]),
         json.dumps([event]),"[]"))
    db.commit()
    WORKER.submit(review,path,cur.lastrowid,phase,dict(symbol=symbol,structure=signal,entry=entry,
                                                      sl=sl,tp=tp,obstacle=obstacle,spread=spread))


def advance(db,path,row,bars,now):
    cursor, phase = row["cursor"], row["phase"]
    events, chart = json.loads(row["events"]), json.loads(row["chart"])
    outcome = None
    side = row["side"]
    for start, op, high, low, close in bars:
        if start < cursor or start >= row["deadline"]:
            continue
        if start != cursor:
            outcome = "Indeterminado · faltan velas"
            break
        cursor += 300
        chart.append(close)
        # MT5 proporciona velas bid; ask de salida corta se aproxima con el spread inicial.
        adj = row["spread"] if side == -1 else 0
        hit_tp = high >= row["tp"] if side == 1 else low+adj <= row["tp"]
        hit_sl = low <= row["sl"] if side == 1 else high+adj >= row["sl"]
        if hit_tp or hit_sl:
            outcome = "Indeterminado · misma vela" if hit_tp and hit_sl else ("TP primero" if hit_tp else "SL primero")
            break
        if phase == "RUPTURA" and (close-row["level"])*side <= 0:
            phase = "NIVEL PERDIDO"
        elif phase == "RUPTURA" and low <= row["level"] <= high and (close-op)*side > 0:
            phase = "CONFIRMADO"
        if phase != row["phase"] and not events[-1].endswith(phase):
            events.append(f"{utc(cursor)} · {phase}")
    if not outcome and now >= row["deadline"]:
        outcome = "Ninguno" if cursor >= row["deadline"] else "Indeterminado · faltan velas"
    if outcome:
        events.append(f"{utc(min(cursor,row['deadline']))} · {outcome}")
    db.execute("UPDATE signals SET cursor=?,phase=?,outcome=?,chart=?,events=? WHERE id=?",
               (cursor,phase,outcome,json.dumps(chart),json.dumps(events),row["id"]))
    db.commit()
    if phase != row["phase"]:
        WORKER.submit(review,path,row["id"],phase,dict(symbol=row["symbol"],phase=phase,level=row["level"],
                                                       entry=row["entry"],sl=row["sl"],tp=row["tp"]))


def history_view(db):
    summary = db.execute("""SELECT symbol,session,count(*) n,outcome FROM signals
                            GROUP BY symbol,session,outcome ORDER BY symbol,session""")
    stats = "".join(f"<li>{escape(r['symbol'])} · {r['session']} · {r['outcome'] or 'En vigilancia'}: {r['n']}</li>" for r in summary)
    cards = []
    for r in db.execute("SELECT * FROM signals ORDER BY id DESC LIMIT 60"):
        prices = json.loads(r["chart"])
        levels = {"Entrada":r["entry"],"SL":r["sl"],"TP":r["tp"],"Ruptura":r["level"]}
        if r["obstacle"] is not None:
            levels["Pivote"] = r["obstacle"]
        lo,hi = min(prices+list(levels.values())),max(prices+list(levels.values()))
        def y(p):
            return 92-84*(p-lo)/(hi-lo or 1)
        lines = "".join(f'<line x1="0" x2="240" y1="{y(p)}" y2="{y(p)}" stroke="{color}" stroke-dasharray="3 3"/><text x="243" y="{y(p)+3}" fill="{color}" font-size="8">{name}</text>' for (name,p),color in zip(levels.items(),["white","salmon","turquoise","orange","silver"]))
        points = " ".join(f"{i*240/max(1,len(prices)-1):.1f},{y(p):.1f}" for i,p in enumerate(prices))
        notes = "<br>".join(escape(x) for x in json.loads(r["events"])+json.loads(r["reviews"]))
        cards.append(f"""<details><summary>{utc(r['opened'])} · {escape(r['symbol'])} · {r['outcome'] or r['phase']}</summary>
        <p>{'Alcista' if r['side']==1 else 'Bajista'} · {r['session']} · Spread inicial {r['spread']:g}</p>
        <svg viewBox="0 0 280 100" role="img" aria-label="Cierres M5 y niveles del escenario">{lines}<polyline points="{points}" fill="none" stroke="#7de1c2"/></svg>
        <p>{' · '.join(f'{k} {v:g}' for k,v in levels.items())}</p><p>{notes}</p></details>""")
    return ("<h2>Seguimiento e historial CFD</h2><p>Escenario simulado desde la detección. SL en el extremo de cinco velas M5 o el nivel roto; objetivo 2R. "
            "La evaluación empieza en la primera vela completa posterior. Las ventas usan el spread inicial para estimar el ask. "
            "Sin comisiones ni deslizamiento. Ventanas de estudio fijas de ocho horas UTC.</p><ul>"+stats+"</ul>"
            +("".join(cards) or "<p>Esperando la primera ruptura observable.</p>"))

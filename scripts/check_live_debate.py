import urllib.request, json

data = json.loads(urllib.request.urlopen("http://127.0.0.1:8000/api/agents").read())
snap = data.get("snapshot") or {}
print("AUTO_TRADE_ENABLED:", data.get("auto_trade"))
print("LAST_UPDATE:", snap.get("last_update"))
debates = snap.get("debates") or {}
for sym in ["XAUUSD", "NAS100"]:
    d = debates.get(sym) or {}
    print(f"\n==================== ACTIVO: {sym} ====================")
    print(f"Veredicto: {d.get('verdict')} | Consenso: {d.get('consensus_score')}%")
    for msg in d.get("debate", []):
        print(f"[{msg.get('avatar')} {msg.get('agent')}] ({msg.get('role')}):")
        print(f"  \"{msg.get('text')}\"\n")

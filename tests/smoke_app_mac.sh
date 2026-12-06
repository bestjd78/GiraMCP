#!/bin/bash
# Nur für CI (beendet am Ende die App): startet „Gira MCP.app“ wie per Doppelklick und prüft, dass sie läuft.
#   bash tests/smoke_app_mac.sh "/pfad/Gira MCP.app"
set -euo pipefail
APP="$1"
DATA="$HOME/Library/Application Support/GiraMCP"
fail() { echo "FEHLER: $*"; echo "--- app.log"; cat "$DATA/app.log" 2>/dev/null || echo "(kein app.log)"; exit 1; }

open "$APP"
for _ in $(seq 60); do [ -f "$DATA/app.json" ] && break; sleep 1; done
[ -f "$DATA/app.json" ] || fail "App ist nicht gestartet"
PORT="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["port"])' "$DATA/app.json")"
PID="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["pid"])' "$DATA/app.json")"
curl -fsS "http://127.0.0.1:$PORT/api/ping" || fail "Oberfläche antwortet nicht"

sleep 75   # mindestens zwei Aktualisierungen des Menüleisten-Symbols
kill -0 "$PID" || fail "App ist beendet worden"
curl -fsS "http://127.0.0.1:$PORT/api/ping" || fail "Oberfläche antwortet nach 75 s nicht"

open "$APP"   # zweiter „Doppelklick“: darf keine zweite Instanz starten
sleep 8
N="$(pgrep -f 'Contents/MacOS/gira-mcp' | wc -l | tr -d ' ')"
[ "$N" = "1" ] || fail "$N Instanzen statt 1"
if grep -E "Traceback|nicht verfügbar|nicht abgefangen|konnte nicht" "$DATA/app.log"; then fail "Fehler im Protokoll"; fi
echo; echo "App ok (Port $PORT)"; cat "$DATA/app.log"
kill "$PID"

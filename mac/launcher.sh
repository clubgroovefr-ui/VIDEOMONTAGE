#!/bin/bash
# Lanceur de « Groove Cut.app » : copie le code dans Application Support puis démarre l'interface.
RES="$(cd "$(dirname "$0")/../Resources" && pwd)"
SUP="$HOME/Library/Application Support/GrooveCut"
mkdir -p "$SUP"
if curl -s -m 1 http://127.0.0.1:8765/api/ping >/dev/null 2>&1; then
  open "http://127.0.0.1:8765/"; exit 0
fi
BV=$(cat "$RES/code/BUILD" 2>/dev/null || echo 0)
IV=$(cat "$SUP/code/BUILD" 2>/dev/null || echo 0)
if [ ! -f "$SUP/code/groovecut/app_server.py" ] || [ "$BV" -gt "$IV" ]; then
  rm -rf "$SUP/code"; cp -R "$RES/code" "$SUP/code"
fi
PY=/usr/bin/python3
[ -x "$PY" ] || PY="$(command -v python3)"
if [ -z "$PY" ]; then
  osascript -e 'display alert "Groove Cut" message "Python 3 est introuvable. Installe-le depuis python.org puis relance Groove Cut."'
  exit 1
fi
cd "$SUP/code" && exec "$PY" -m groovecut.app_server >> "$SUP/app.log" 2>&1

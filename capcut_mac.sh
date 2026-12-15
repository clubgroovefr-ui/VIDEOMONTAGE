#!/bin/bash
# Propose les extraits d'un event puis les exporte en clips numérotés pour CapCut.
# Usage : bash capcut_mac.sh "/Volumes/DISQUE/MON_EVENT" [--leger]
set -e
cd "$(dirname "$0")"
ICI="$(pwd)"
export PATH="$ICI/bin:$PATH"
if [ ! -x .venv/bin/python ] || [ ! -x bin/ffmpeg -a -z "$(command -v ffmpeg)" ]; then
  echo "Premiere utilisation : lance d'abord lancer_mac.sh"; exit 1
fi
ev="$1"; shift
PYTHONPATH="$ICI" .venv/bin/python -m groovecut extraits "$ev"
PYTHONPATH="$ICI" .venv/bin/python -m groovecut capcut "$ev" "$@"
open "$ev/groovecut/capcut"

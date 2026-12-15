#!/bin/bash
# Fabrique des Reels 9:16 prets a poster pour un event.
# Usage : bash reels_mac.sh "/Volumes/DD ESCU/NANNA" [--duree 25] [--son musique.mp3]
set -e
cd "$(dirname "$0")"
ICI="$(pwd)"
export PATH="$ICI/bin:$PATH"
if [ ! -x .venv/bin/python ]; then
  echo "Premiere utilisation : lance d'abord lancer_mac.sh"; exit 1
fi
ev="$1"; shift
debut=$(date +%s)
PYTHONPATH="$ICI" .venv/bin/python -m groovecut reels "$ev" "$@"
echo "Temps total : $(( $(date +%s) - debut )) s"
open "$ev/groovecut/reels"

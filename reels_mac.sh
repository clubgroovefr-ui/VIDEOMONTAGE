#!/bin/bash
# Fabrique des Reels 9:16 prets a poster pour un event.
# Usage : bash reels_mac.sh "/Volumes/DISQUE/MON_EVENT" [--duree 25] [--son musique.mp3]
set -e
cd "$(dirname "$0")"
ICI="$(pwd)"
export PATH="$ICI/bin:$PATH"
if [ ! -x .venv/bin/python ]; then
  echo "Premiere utilisation : lance d'abord lancer_mac.sh"; exit 1
fi
.venv/bin/python -c "import cv2" 2>/dev/null || .venv/bin/python -m pip install -q --only-binary :all: "opencv-python-headless<5" || echo "(detection de visages indisponible, recadrage sur le mouvement seulement)"
ev="$1"; shift
debut=$(date +%s)
PYTHONPATH="$ICI" .venv/bin/python -m groovecut reels "$ev" "$@"
echo "Temps total : $(( $(date +%s) - debut )) s"
open "$ev/groovecut/reels"

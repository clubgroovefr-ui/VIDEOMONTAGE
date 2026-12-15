#!/bin/bash
# Installe (si besoin) et lance groovecut sur un ou plusieurs dossiers d'event.
# Usage : bash lancer_mac.sh "/Volumes/DISQUE/MON_EVENT" "/Volumes/DISQUE/AUTRE_EVENT"
set -e
cd "$(dirname "$0")"
ICI="$(pwd)"
mkdir -p bin
export PATH="$ICI/bin:$PATH"

# 1. ffmpeg / ffprobe (binaires statiques Intel, pas de Homebrew)
for outil in ffmpeg ffprobe; do
  if ! command -v "$outil" >/dev/null 2>&1; then
    echo "Telechargement de ${outil} ..."
    # Builds statiques Intel d'evermeet.cx (l'API getrelease a ete supprimee : URL directe versionnee).
    curl -fL "https://evermeet.cx/ffmpeg/${outil}-9.1.zip" -o "bin/${outil}.zip"
    unzip -o -q "bin/${outil}.zip" -d bin && rm "bin/${outil}.zip"
    chmod +x "bin/${outil}"
  fi
done
ffmpeg -version | head -1

# 2. Python >= 3.8
PY=""
for c in "$HOME/anaconda3/bin/python3" "$HOME/opt/anaconda3/bin/python3" "$HOME/miniconda3/bin/python3" python3 /usr/bin/python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' 2>/dev/null; then PY="$c"; break; fi
done
if [ -z "$PY" ]; then echo "Aucun Python 3.8+ trouvé. Installe-le depuis python.org puis relance."; exit 1; fi
echo "Python : $("$PY" --version)"

# 3. Environnement isole (numpy seulement ; le code est lu directement depuis ce dossier,
#    donc remplacer les fichiers suffit pour mettre a jour)
if [ ! -x .venv/bin/python ]; then
  "$PY" -m venv .venv
  .venv/bin/python -m pip install -q --upgrade pip
fi
.venv/bin/python -c "import numpy" 2>/dev/null || .venv/bin/python -m pip install -q "numpy>=1.20"
.venv/bin/python -c "import cv2" 2>/dev/null || .venv/bin/python -m pip install -q --only-binary :all: "opencv-python-headless<5" || echo "(detection de visages indisponible, recadrage sur le mouvement seulement)"

# 4. Analyse de chaque event
for ev in "$@"; do
  echo; echo "=== $ev ==="
  debut=$(date +%s)
  PYTHONPATH="$ICI" .venv/bin/python -m groovecut extraits "$ev"
  echo "Temps total : $(( $(date +%s) - debut )) s"
done
[ -n "$1" ] && open "$1/groovecut/extraits.html"

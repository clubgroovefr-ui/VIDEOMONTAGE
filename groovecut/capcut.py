"""Export des extraits en clips séparés, numérotés dans l'ordre, prêts à glisser dans CapCut."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import List

from .select import Extract


def _slug(text: str) -> str:
    text = text.lower().replace("é", "e").replace("è", "e").replace("à", "a")
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")[:30]


def export(extracts: List[Extract], out_dir: Path, leger: bool = False) -> List[Path]:
    """Découpe chaque extrait dans le fichier HQ (ou le proxy s'il n'y a pas de HQ).

    - Par défaut : copie sans réencodage (instantané, qualité d'origine). La coupe se cale
      sur l'image clé la plus proche, donc le clip peut démarrer une fraction de seconde plus tôt.
    - leger=True : réencode en 1080p H.264, plus fluide à monter sur un petit Mac, coupe exacte.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.mp4"):
        old.unlink()
    written = []
    for i, e in enumerate(extracts, 1):
        src = e.hq or e.source
        raison = _slug(e.raisons[0]) if e.raisons else "moment"
        dst = out_dir / f"{i:02d}_{raison}_{e.clip}.mp4"
        dur = f"{e.end - e.start:.2f}"
        if leger:
            cmd = ["ffmpeg", "-v", "error", "-y", "-ss", f"{e.start:.2f}", "-i", src, "-t", dur,
                   "-map", "0:v:0", "-map", "0:a:0?", "-vf", "scale=-2:1080",
                   "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
                   "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(dst)]
        else:
            cmd = ["ffmpeg", "-v", "error", "-y", "-ss", f"{e.start:.2f}", "-i", src, "-t", dur,
                   "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy",
                   "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", str(dst)]
        print(f"  [{i}/{len(extracts)}] {dst.name}", flush=True)
        subprocess.run(cmd, check=False)
        if dst.exists():
            written.append(dst)
    return written

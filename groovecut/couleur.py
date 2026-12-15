"""Colorimétrie : correction automatique plan par plan, puis un « look » commun à tout le Reel.

Ordre : LUT (rushs en D-Log M) -> correction auto (exposition, dominante) -> look -> netteté / bruit / vignettage.
Tout est appliqué après le recadrage (moins de pixels = plus rapide sur un petit Mac).
"""
from __future__ import annotations

import subprocess
from typing import Optional

import numpy as np

# Looks : (nom affiché, description) ; les réglages sont dans _look().
LOOKS = {
    "aucun": ("Aucun", "image d'origine"),
    "naturel": ("Naturel", "un peu plus de contraste et de couleur"),
    "club": ("Club", "punchy : contraste, couleurs vives, noirs profonds"),
    "neon": ("Néon", "magenta / cyan poussés, ambiance boîte"),
    "cine": ("Ciné chaud", "ombres bleutées, peaux chaudes, vignettage"),
    "nb": ("Noir & blanc", "contrasté avec du grain"),
}
DEFAUT = {"look": "club", "force": 2, "auto": True, "nettete": True, "bruit": False, "vignette": False, "lut": ""}


def stats(path: str, t: float) -> Optional[dict]:
    """Moyennes R, G, B et luminance d'une image du plan (petite, depuis le proxy)."""
    out = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, t):.2f}", "-i", path, "-map", "0:v:0",
                          "-frames:v", "1", "-vf", "scale=64:36", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True, check=False)
    a = np.frombuffer(out.stdout, np.uint8)
    if a.size < 64 * 36 * 3:
        return None
    a = a[: 64 * 36 * 3].reshape(-1, 3).astype(np.float32) / 255.0
    r, g, b = a.mean(axis=0)
    y = float((0.2126 * a[:, 0] + 0.7152 * a[:, 1] + 0.0722 * a[:, 2]).mean())
    return {"r": round(float(r), 4), "g": round(float(g), 4), "b": round(float(b), 4), "y": round(y, 4)}


def _auto(st: Optional[dict]) -> list:
    """Égalise les plans entre eux : exposition vers une cible, dominante corrigée à 35 % seulement
    (les lumières colorées du club font partie de l'ambiance)."""
    if not st:
        return []
    f = []
    y = max(0.02, st["y"])
    target = 0.30  # soirée : plutôt sombre, mais lisible
    gamma = float(np.clip((np.log(target) / np.log(y)), 0.75, 1.45)) if 0.02 < y < 0.98 else 1.0
    if abs(gamma - 1) > 0.04:
        f.append(f"eq=gamma={1 / gamma:.3f}")
    m = (st["r"] + st["g"] + st["b"]) / 3 + 1e-4
    k = 0.35
    gains = [1 + k * (m / max(1e-3, c) - 1) for c in (st["r"], st["g"], st["b"])]
    gains = [float(np.clip(x, 0.8, 1.25)) for x in gains]
    if max(abs(x - 1) for x in gains) > 0.02:
        f.append("colorchannelmixer=rr={:.3f}:gg={:.3f}:bb={:.3f}".format(*gains))
    return f


def _look(name: str, force: int) -> list:
    s = {1: 0.5, 2: 1.0, 3: 1.6}.get(int(force), 1.0)

    def lin(base, d):  # valeur neutre + écart * intensité
        return base + d * s
    if name == "naturel":
        return [f"eq=contrast={lin(1, .06):.3f}:saturation={lin(1, .10):.3f}"]
    if name == "club":
        return [f"curves=all='0/0 0.25/{0.25 - 0.04 * s:.3f} 0.75/{0.75 + 0.04 * s:.3f} 1/1'",
                f"eq=contrast={lin(1, .10):.3f}:saturation={lin(1, .12):.3f}",
                f"vibrance=intensity={0.25 * s:.3f}"]
    if name == "neon":
        return [f"colorbalance=rs={0.06 * s:.3f}:bs={0.10 * s:.3f}:gm={-0.05 * s:.3f}:rh={0.05 * s:.3f}:bh={0.04 * s:.3f}",
                f"eq=contrast={lin(1, .12):.3f}:saturation={lin(1, .28):.3f}",
                f"vibrance=intensity={0.35 * s:.3f}"]
    if name == "cine":
        return [f"colorbalance=rs={-0.05 * s:.3f}:bs={0.07 * s:.3f}:rh={0.07 * s:.3f}:bh={-0.05 * s:.3f}",
                f"eq=contrast={lin(1, .10):.3f}:saturation={lin(1, .05):.3f}",
                f"curves=all='0/{0.03 * s:.3f} 1/1'"]
    if name == "nb":
        return ["hue=s=0", f"eq=contrast={lin(1, .22):.3f}", f"noise=alls={int(5 * s)}:allf=t"]
    return []


def filtre(cfg: Optional[dict], st: Optional[dict], hd: bool = True) -> str:
    """Chaîne de filtres ffmpeg à mettre après le recadrage (commence par une virgule, ou vide)."""
    if not cfg:
        return ""
    f = []
    if cfg.get("lut"):
        lut = cfg["lut"].replace("\\", "/").replace(":", "\\:").replace("'", "")
        f.append(f"lut3d=file='{lut}'")
    if cfg.get("auto", True):
        f += _auto(st)
    f += _look(cfg.get("look", "aucun"), cfg.get("force", 2))
    if cfg.get("bruit") and hd:
        f.append("hqdn3d=2:1.5:4:3")
    if cfg.get("nettete") and cfg.get("look") != "nb":
        f.append("unsharp=5:5:0.6:5:5:0" if hd else "unsharp=3:3:0.4:3:3:0")
    if cfg.get("vignette") or cfg.get("look") == "cine":
        f.append("vignette=angle=PI/5")
    return ("," + ",".join(f)) if f else ""

"""Multicam : caler les caméras d'un event entre elles grâce au son, puis trouver « le même instant, autre angle ».

Les heures des fichiers ne suffisent pas (à la seconde près, horloges des caméras décalées). On suppose un décalage
constant par caméra sur la soirée : on le mesure en comparant le son des rushs qui se chevauchent
(enveloppe d'attaques à 100 Hz, corrélation croisée), puis on garde la médiane des paires concordantes.
"""
from __future__ import annotations

import json
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np

SR = 8000
ENV_HZ = 100
MARGE = 180.0  # écart d'horloge maximal cherché entre deux caméras (s)
NON_CAM = {"01_rushes", "rushes", "rushs"}
RACINE = "Principale"  # rushs posés directement dans l'event (1re caméra importée sans dossier)


def _epoch(ct: str) -> Optional[float]:
    if not ct:
        return None
    try:
        return datetime.fromisoformat(ct.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def cameras(clips) -> Dict[str, list]:
    out: Dict[str, list] = {}
    for c in clips:
        cam = c.camera or RACINE
        if cam.lower() in NON_CAM:
            continue
        out.setdefault(cam, []).append(c)
    return out if len(out) >= 2 else {}


def _enveloppe(path: str, start: float = 0.0, dur: Optional[float] = None) -> np.ndarray:
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{max(0.0, start):.2f}"]
    if dur:
        cmd += ["-t", f"{dur:.2f}"]
    cmd += ["-i", path, "-vn", "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"]
    raw = subprocess.run(cmd, capture_output=True).stdout
    x = np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0
    hop = SR // ENV_HZ
    n = len(x) // hop
    if n < 50:
        return np.zeros(0, np.float32)
    e = np.sqrt((x[: n * hop].reshape(n, hop) ** 2).mean(axis=1) + 1e-9)
    e = np.log(e)
    on = np.maximum(0, np.diff(e, prepend=e[:1]))  # attaques (kicks, claps) : bien marquées dans les deux micros
    on = on - np.convolve(on, np.ones(50) / 50, mode="same")
    return (on / (on.std() + 1e-6)).astype(np.float32)


def _correler(a: np.ndarray, b: np.ndarray, lag0: float, marge: float):
    """Décalage d (s) tel que a(t) ≈ b(t - d), cherché autour de lag0 ± marge. Retourne (d, confiance)."""
    n = len(a) + len(b)
    m = 1 << int(np.ceil(np.log2(n)))
    fa, fb = np.fft.rfft(a, m), np.fft.rfft(b, m)
    cc = np.fft.irfft(fa * np.conj(fb), m)
    lags = np.arange(m)
    lags[lags > m // 2] -= m
    lag_s = lags / ENV_HZ
    ok = np.abs(lag_s - lag0) <= marge
    if not ok.any():
        return None, 0.0
    v = np.where(ok, cc, -np.inf)
    k = int(np.argmax(v))
    pic = cc[k]
    # deuxième meilleur pic hors du voisinage (±0,3 s) : un pic net = synchro sûre
    v2 = v.copy()
    v2[np.abs(lag_s - lag_s[k]) < 0.3] = -np.inf
    deux = np.max(v2[np.isfinite(v2)]) if np.isfinite(v2).any() else 0.0
    # interpolation parabolique (précision < 10 ms)
    d = lag_s[k]
    if 0 < k < m - 1:
        y0, y1, y2 = cc[k - 1], cc[k], cc[k + 1]
        den = y0 - 2 * y1 + y2
        if den:
            d += 0.5 * (y0 - y2) / den / ENV_HZ
    conf = float(1 - deux / pic) if pic > 0 else 0.0
    return float(d), max(0.0, min(1.0, conf))


def synchroniser(clips, log=print) -> dict:
    """Décalage de chaque caméra par rapport à la première. Retourne le contenu de multicam.json."""
    cams = cameras(clips)
    audio = {k: [c for c in v if c.audio_channels and not c.slowmo and _epoch(c.creation_time)] for k, v in cams.items()}
    audio = {k: v for k, v in audio.items() if v}
    if len(audio) < 2:
        return {"cameras": sorted(cams), "ref": "", "decalages": {}, "confiance": {}}
    noms = sorted(audio, key=lambda k: -sum(c.duration for c in audio[k]))
    ref = noms[0]
    dec, conf = {ref: 0.0}, {ref: 1.0}
    cache: Dict[str, np.ndarray] = {}

    def env(c):
        if c.name not in cache:
            cache[c.name] = _enveloppe(str(c.analysis_path))
        return cache[c.name]
    for cam in noms[1:]:
        mesures = []
        for a in audio[ref]:
            ta = _epoch(a.creation_time)
            for b in audio[cam]:
                tb = _epoch(b.creation_time)
                # chevauchement possible (avec la marge d'horloge) ?
                if tb > ta + a.duration + MARGE or tb + b.duration < ta - MARGE:
                    continue
                ea, eb = env(a), env(b)
                if len(ea) < 500 or len(eb) < 500:
                    continue
                # a(t) = b(t - lag) : lag attendu d'après les horloges = tb - ta
                d, cf = _correler(ea, eb, tb - ta, MARGE)
                if d is None or cf < 0.15:
                    continue
                # décalage d'horloge de la caméra : instant réel = horloge + offset
                mesures.append((d - (tb - ta), cf))
        if not mesures:
            log(f"  {cam} : pas de son commun assez net avec {ref}, synchro sur l'horloge seulement.")
            dec[cam], conf[cam] = 0.0, 0.0
            continue
        offs = np.array([m[0] for m in mesures])
        med = float(np.median(offs))
        bons = [m for m in mesures if abs(m[0] - med) < 0.1]
        dec[cam] = round(float(np.average([m[0] for m in bons], weights=[m[1] for m in bons])), 3)
        conf[cam] = round(min(1.0, len(bons) / max(1, len(mesures)) * float(np.mean([m[1] for m in bons])) * 1.6), 2)
        log(f"  {cam} calée sur {ref} : {dec[cam]:+.2f} s ({len(bons)}/{len(mesures)} passages concordants)")
    return {"cameras": sorted(cams), "ref": ref, "decalages": dec, "confiance": conf}


def chronologie(clips, mc: dict) -> Dict[str, float]:
    """Instant réel (s, sur l'horloge de la caméra de référence) du début de chaque rush."""
    out = {}
    for c in clips:
        t = _epoch(c.creation_time)
        cam = c.camera or RACINE
        if t is None or cam not in mc.get("decalages", {}):
            continue
        out[c.name] = t + mc["decalages"][cam]
    return out


def autre_angle(clip: str, start: float, dur: float, clips: dict, t0: Dict[str, float]):
    """Le même instant vu par la caméra suivante (A -> B -> C -> A) : (clip, start) ou None.

    clips : nom -> objet avec .camera / .duration / .slowmo.
    """
    if clip not in t0:
        return None
    t = t0[clip] + start
    cam = clips[clip].camera or RACINE
    cands = []
    for n, c in clips.items():
        cc = c.camera or RACINE
        if n == clip or cc == cam or n not in t0 or c.slowmo:
            continue
        s = t - t0[n]
        if s >= 0 and s + dur <= (c.duration or 0) - 0.05:
            cands.append((cc <= cam, cc, n, s))  # d'abord les caméras « après » la caméra actuelle
    if not cands:
        return None
    cands.sort()
    _, _, n, s = cands[0]
    return n, round(s, 3)


def lire(gc: Path) -> dict:
    f = gc / "multicam.json"
    try:
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    except ValueError:
        return {}

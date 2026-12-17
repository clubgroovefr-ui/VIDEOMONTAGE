"""Reels verticaux 9:16 automatiques, calés sur les temps de la musique.

Principe d'un Reel :
1. Le son : un passage de la musique de l'event autour d'un drop (ou un son fourni).
2. La grille : tempo + temps détectés sur ce son ; une coupe tous les N temps.
3. Les plans : les meilleurs moments de l'event, dans un ordre qui monte en énergie ;
   au moment du drop, on garde la vraie image synchronisée avec le son.
4. Le cadre : recadrage 9:16 centré sur l'endroit de l'image où ça bouge le plus.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np

from . import beats, couleur
from .analyze import HOP
from .probe import Clip
from .select import Extract

W, H, FPS = 1080, 1920, 30


@dataclass
class Shot:
    clip: Clip
    start: float
    dur: float
    cx: float = 0.5  # centre horizontal du recadrage (0..1)
    mode: str = "serre"  # 'serre' (9:16) ou 'large' (carré sur fond flouté)


def _best_window(z: Dict[str, np.ndarray], a: float, b: float, d: float) -> float:
    """Début du meilleur passage de durée d dans [a, b] (selon le score)."""
    tot = z["total"]
    ia, ib, n = int(a / HOP), int(b / HOP), max(1, int(d / HOP))
    if ib - ia <= n:
        return max(0.0, min(a, (b - d)))
    c = np.convolve(tot[ia:ib], np.ones(n) / n, mode="valid")
    return (ia + int(np.argmax(c))) * HOP


def _best_window_libre(z, a: float, b: float, d: float, clip: str, evite: list) -> float:
    """Comme _best_window, mais en évitant les passages déjà utilisés (repli sur le meilleur sinon)."""
    tot = z["total"]
    ia, ib, n = int(a / HOP), int(b / HOP), max(1, int(d / HOP))
    if ib - ia <= n or not evite:
        return _best_window(z, a, b, d)
    c = np.convolve(tot[ia:ib], np.ones(n) / n, mode="valid").astype(float)
    for m in evite:
        if m["clip"] != clip:
            continue
        lo = int((m["start"] - d - 1) / HOP) - ia
        hi = int((m["start"] + m["dur"] + 1) / HOP) - ia
        c[max(0, lo):max(0, hi)] = -np.inf
    if not np.isfinite(c).any():
        return _best_window(z, a, b, d)
    return (ia + int(np.argmax(c))) * HOP


def _frames(clip: Clip, start: float, dur: float, w: int, h: int, fps: float) -> np.ndarray:
    out = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", f"{start:.2f}", "-i", str(clip.analysis_path), "-map", "0:v:0",
         "-t", f"{max(dur, 0.5):.2f}", "-an", "-vf", f"fps={fps},scale={w}:{h},format=gray",
         "-f", "rawvideo", "-"], capture_output=True, check=False)
    fr = np.frombuffer(out.stdout, np.uint8)
    k = len(fr) // (w * h)
    return fr[: k * w * h].reshape(k, h, w)


def _faces(frames: np.ndarray) -> list:
    """Visages détectés (x_centre_relatif, largeur_relative) avec OpenCV, si installé."""
    try:
        import cv2
    except ImportError:
        return []
    if not hasattr(cv2, "CascadeClassifier"):
        return []
    casc = [cv2.CascadeClassifier(cv2.data.haarcascades + n)
            for n in ("haarcascade_frontalface_default.xml", "haarcascade_profileface.xml")]
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    found = []
    idx = np.linspace(0, len(frames) - 1, min(4, len(frames))).astype(int)
    for i in idx:
        g = clahe.apply(frames[i])
        W = g.shape[1]
        for c in casc:
            for flip in (False, True):
                img = g[:, ::-1] if flip else g
                for (x, y, fw, fh) in c.detectMultiScale(img, 1.15, 5, minSize=(22, 22)):
                    cx = (x + fw / 2) / W
                    found.append((1 - cx if flip else cx, fw / W))
                if c is casc[0]:
                    break  # le visage de face n'a pas besoin du miroir
    return found


def framing(clip: Clip, start: float, dur: float) -> tuple:
    """Choisit le cadrage d'un plan : ('serre', cx) recadrage 9:16, ou ('large', cx) cadre carré sur fond flouté.

    1. Visages : on centre sur eux ; s'ils sont trop étalés pour tenir dans le 9:16 -> large.
    2. Sinon mouvement des personnes : on ignore les lumières (pixels saturés, flashs globaux).
       Mouvement concentré -> serré ; mouvement étalé ou trop faible -> large.
    """
    vw, vh = clip.width or 16, clip.height or 9
    crop_frac = (vh * 9 / 16) / vw if vw > vh else 1.0
    big = _frames(clip, start, dur, 320, 180, 4)
    if len(big) == 0:
        return "large", 0.5
    faces = _faces(big)
    if faces:
        xs = np.array([f[0] for f in faces])
        ws = np.array([f[1] for f in faces])
        lo, hi = np.percentile(xs, 10), np.percentile(xs, 90)
        if hi - lo <= crop_frac * 0.8:
            cx = float(np.average(xs, weights=ws))
            return "serre", cx
        return "large", float((lo + hi) / 2)

    fr = big[:, ::4, ::4].astype(np.float32)  # 80x45
    if len(fr) < 2:
        return "large", 0.5
    # Neutralise les flashs : chaque image normalisée par sa luminosité moyenne.
    fr = fr / (fr.mean(axis=(1, 2), keepdims=True) + 1.0) * 100
    bright = (big[:, ::4, ::4] > 215)  # LEDs / spots : on ne les compte pas
    d = np.abs(np.diff(fr, axis=0))
    d[bright[1:] | bright[:-1]] = 0
    prof = d.mean(axis=(0, 1))
    prof = np.convolve(prof, np.ones(7) / 7, mode="same")
    if prof.sum() < 1e-3:
        return "large", 0.5
    w = len(prof)
    win = max(1, int(w * crop_frac))
    sc = np.convolve(prof, np.ones(win), mode="valid")
    k = int(np.argmax(sc))
    share = float(sc[k] / (prof.sum() + 1e-6))  # part du mouvement qui tient dans le cadre serré
    cx = (k + win / 2) / w
    if share < 0.55:
        # Action étalée : cadre large centré sur le barycentre du mouvement.
        cx = float((np.arange(w) * prof).sum() / prof.sum() / w)
        return "large", cx
    return "serre", float(cx)


def _crop_filter(clip: Clip, mode: str, cx: float, w: int = W, h: int = H) -> str:
    vw = clip.hq_width or clip.width
    vh = clip.hq_height or clip.height
    if mode == "plein" or w > h:  # format horizontal 16:9
        if vw and vh and vh > vw:  # rush vertical : posé au centre sur la même image floutée
            bw, bh = max(2, w // 4) // 2 * 2, max(2, h // 4) // 2 * 2
            r = max(2, min(12, bh // 8))
            return (f"split[a][b];[a]scale={bw}:{bh}:force_original_aspect_ratio=increase,crop={bw}:{bh},"
                    f"boxblur={r}:2,eq=brightness=-0.08,scale={w}:{h}[bg];"
                    f"[b]scale=-2:{h}:flags=lanczos[fg];[bg][fg]overlay=(W-w)/2:0")
        return f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,crop={w}:{h}"
    if vw and vh and vh >= vw:  # déjà vertical
        return f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"
    if mode == "large":
        # Cadre carré (garde 56 % de la largeur) posé sur la même image floutée en fond.
        x = f"max(0\\,min(iw-ih\\,{cx:.4f}*iw-ih/2))"
        bw, bh = max(2, w // 4) // 2 * 2, max(2, h // 4) // 2 * 2
        r = max(2, min(12, bw // 8))
        return (f"split[a][b];[a]scale={bw}:{bh}:force_original_aspect_ratio=increase,crop={bw}:{bh},"
                f"boxblur={r}:2,eq=brightness=-0.08,scale={w}:{h}[bg];"
                f"[b]crop=ih:ih:{x}:0,scale={w}:{w}:flags=lanczos[fg];[bg][fg]overlay=0:({h}-{w})/2")
    return (f"crop=ih*9/16:ih:max(0\\,min(iw-ih*9/16\\,{cx:.4f}*iw-ih*9/32)):0,"
            f"scale={w}:{h}:flags=lanczos")


# Aperçu : rendu depuis les proxys, petite taille, très rapide.
APERCU_W, APERCU_H = 360, 640


FORMATS = {"9:16": {"hd": (W, H), "apercu": (APERCU_W, APERCU_H), "vignette": (180, 320)},
           "16:9": {"hd": (1920, 1080), "apercu": (640, 360), "vignette": (320, 180)}}


def _render_shot(shot: Shot, frames: int, dst: Path, fade_out: bool = False, apercu: bool = False,
                 fmt: str = "9:16", col: str = "") -> None:
    size = FORMATS.get(fmt, FORMATS["9:16"])
    if apercu:
        src = str(shot.clip.analysis_path)
        vf = _crop_filter(shot.clip, shot.mode, shot.cx, *size["apercu"])
        enc = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "30"]
    else:
        src = str(shot.clip.hq_path or shot.clip.analysis_path)
        vf = _crop_filter(shot.clip, shot.mode, shot.cx, *size["hd"])
        enc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "19"]
    vf += col + f",fps={FPS},setsar=1"
    if fade_out:
        vf += f",fade=t=out:st={max(0, frames / FPS - 0.5):.2f}:d=0.5"
    # Ne pas dépasser la fin du rush (sinon le plan serait plus court que sa case).
    start = max(0.0, min(shot.start, (shot.clip.duration or 1e9) - frames / FPS - 0.15))
    base = ["-ss", f"{start:.3f}", "-i", src, "-map", "0:v:0", "-an", "-vf", vf, "-frames:v", str(frames)] + \
        enc + ["-pix_fmt", "yuv420p", str(dst)]
    if sys.platform == "darwin" and not apercu:
        # Décodage matériel (HEVC) sur Mac ; repli logiciel si indisponible.
        r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-hwaccel", "videotoolbox"] + base, check=False)
        if r.returncode == 0 and _complet(dst, frames):
            return
    r = subprocess.run(["ffmpeg", "-v", "error", "-y"] + base, capture_output=True, text=True, check=False)
    if r.returncode == 0 and _complet(dst, frames):
        return
    # Rush récalcitrant (vidéo de téléphone, durée mal lue…) : on réessaie plus simplement,
    # et en dernier recours on met une image noire pour que le montage aille au bout.
    w, h = size["apercu" if apercu else "hd"]
    simple = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}" + col + f",fps={FPS},setsar=1"
    for ss in (max(0.0, min(start, (shot.clip.duration or 0) * 0.5)), 0.0):
        r2 = subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{ss:.3f}", "-i", src, "-map", "0:v:0", "-an",
                             "-vf", simple, "-frames:v", str(frames)] + enc + ["-pix_fmt", "yuv420p", str(dst)],
                            capture_output=True, text=True, check=False)
        if r2.returncode == 0 and _complet(dst, frames):
            print(f"  plan de {shot.clip.name} rendu en mode simple ({(r.stderr or '').strip()[-120:]})", flush=True)
            return
    print(f"  ⚠ {shot.clip.name} illisible ici : plan remplacé par du noir ({(r.stderr or '').strip()[-160:]})",
          flush=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=black:s={w}x{h}:r={FPS}",
                    "-frames:v", str(frames)] + enc + ["-pix_fmt", "yuv420p", str(dst)], check=True)


def _complet(f: Path, frames: int) -> bool:
    """Le plan rendu a bien ses images (un rush trop court donne un fichier vide sans erreur)."""
    return f.exists() and f.stat().st_size > 0 and _nb_images(f) >= frames - 2


def _nb_images(f: Path) -> int:
    r = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                        "stream=nb_read_frames", "-of", "csv=p=0", str(f)], capture_output=True, text=True)
    try:
        return int(r.stdout.strip().split(",")[0])
    except ValueError:
        return 0


def track_drops(path: str, total: float, n: int = 3) -> List[tuple]:
    """Trouve les drops d'un morceau. Retourne [(debut_du_passage, position_du_drop_dans_le_passage)]."""
    x = beats.load_audio(path, 0, 24 * 3600)
    if len(x) < beats.SR * 5:
        return [(0.0, None)]
    dur = len(x) / beats.SR
    hop = int(beats.SR * HOP)
    k = len(x) // hop
    fr = x[: k * hop].reshape(k, hop)
    freqs = np.fft.rfftfreq(hop, 1 / beats.SR)
    band = (freqs >= 35) & (freqs <= 150)
    bass = 10 * np.log10((np.abs(np.fft.rfft(fr * np.hanning(hop), axis=1))[:, band] ** 2).sum(axis=1) + 1e-10)
    w = int(4 / HOP)
    c = np.concatenate([[0.0], np.cumsum(bass)])
    i = np.arange(k)
    prev = (c[i] - c[np.maximum(0, i - w)]) / np.maximum(1, i - np.maximum(0, i - w))
    nxt = (c[np.minimum(k, i + w)] - c[i]) / np.maximum(1, np.minimum(k, i + w) - i)
    jump = nxt - prev
    jump[: int(6 / HOP)] = -np.inf          # pas de drop dans les 6 premières secondes
    jump[max(0, k - int(4 / HOP)):] = -np.inf
    pre = total * 0.35
    found = []
    best = None
    for _ in range(n):
        j = int(np.argmax(jump))
        if not np.isfinite(jump[j]) or jump[j] < 3:  # moins de 3 dB : pas un vrai drop
            break
        if best is None:
            best = float(jump[j])
        elif jump[j] < 0.7 * best:  # les autres « drops » doivent être comparables au premier
            break
        t = j * HOP
        start = min(max(0.0, t - pre), max(0.0, dur - total))
        found.append((start, t - start))
        jump[max(0, j - int(30 / HOP)): j + int(30 / HOP)] = -np.inf
    if not found:  # morceau sans drop net : on part du passage le plus intense
        e = (fr ** 2).mean(axis=1)
        m = np.convolve(e, np.ones(int(total / HOP)), mode="valid")
        found = [(float(np.argmax(m) * HOP), None)] if len(m) else [(0.0, None)]
    return found




# ---------------------------------------------------------------------------
# Plan de montage (storyboard) : on décide tout avant de rendre quoi que ce soit.
# ---------------------------------------------------------------------------

STYLES = {  # code -> (nom de fichier, coupe tous les N temps, nom affiché)
    "A": ("A_best-of", 4, "Best-of"),
    "B": ("B_energie", 2, "Énergie"),
    "C": ("C_ambiance", 8, "Ambiance"),
}


def _shot_dict(s: Shot, score: float = 0.0, framed: bool = True) -> dict:
    d = {"clip": s.clip.name, "start": round(s.start, 3), "dur": round(s.dur, 3), "score": round(score, 3)}
    if framed:
        d.update(mode=s.mode, cx=round(s.cx, 4))
    return d


def _shot(d: dict, byname: Dict[str, Clip]) -> Shot:
    return Shot(byname[d["clip"]], float(d["start"]), float(d["dur"]), float(d.get("cx", 0.5)), d.get("mode", "serre"))


def _beds(clips, scores, ranked, total, n, sons, son_debut, log) -> list:
    """Passages de musique possibles : [{src, start, drop_at, sync}], du meilleur au moins bon."""
    byname = {c.name: c for c in clips}
    beds = []
    if sons:
        for path in sons:
            if son_debut is not None:
                beds.append({"src": path, "start": son_debut, "drop_at": None, "sync": None})
                continue
            for st, at in track_drops(path, total, n=max(1, n)):
                beds.append({"src": path, "start": st, "drop_at": at, "sync": None})
        return beds
    seen = set()
    cands = sorted(ranked, key=lambda e: -float(scores[e.clip]["drop"][int(e.start / HOP):int(e.end / HOP) + 1].max(initial=0)))
    for e in cands:
        if e.clip in seen and len(cands) > n:
            continue
        c = byname[e.clip]
        if c.audio_channels == 0 or c.duration < total + 1:
            continue
        z = scores[e.clip]["drop"]
        ia, ib = int(e.start / HOP), int(e.end / HOP) + 1
        drop_t = (ia + int(np.argmax(z[ia:ib]))) * HOP
        start = min(max(0.0, drop_t - total * 0.35), max(0.0, c.duration - total - 0.5))
        beds.append({"src": str(c.hq_path or c.analysis_path), "start": start, "drop_at": drop_t - start,
                     "sync": c.name})
        seen.add(e.clip)
        if len(beds) >= n:
            break
    return beds


# Montée vers un drop : longueurs des plans (en temps) sur les 4 dernières mesures, de plus en plus courtes.
MONTEE = {1: [4, 4, 2, 2, 1, 1, 1, 1], 2: [4, 4, 2, 2, 1, 1, 1, 1], 4: [8, 4, 2, 1, 1], 8: [8, 4, 2, 2], 16: [8, 8]}


def energie_par_temps(x: np.ndarray, period: float, phase: float, total: float) -> np.ndarray:
    """Énergie de la musique à chaque temps (volume + densité d'attaques), centrée-réduite."""
    sr = beats.SR
    n = int((total - phase) / period) + 1
    if n < 2 or len(x) < sr:
        return np.zeros(max(1, n))
    env = beats.onset_envelope(x, sr)
    fps = sr / beats.HOP
    out = np.zeros(n)
    for k in range(n):
        a, b = phase + k * period, phase + (k + 1) * period
        seg = x[int(a * sr):int(b * sr)]
        rms = 10 * np.log10((seg.astype(np.float64) ** 2).mean() + 1e-10) if len(seg) else -100
        ons = env[int(a * fps):int(b * fps)].sum() if int(b * fps) <= len(env) else 0.0
        out[k] = rms + 3.0 * np.log1p(ons)
    m, sd = np.median(out), out.std() + 1e-6
    return (out - m) / sd


def _coupes_musique(total, period, phase, bps, drops, energy) -> list:
    """Instants de coupe qui suivent la structure du morceau.

    - une coupe pile sur chaque drop, et toute la grille calée sur lui (mesures, phrases) ;
    - les 4 mesures avant un drop : des plans de plus en plus courts (la montée) ;
    - dans les passages calmes (break), des plans deux fois plus longs.
    """
    nb = int((total - phase) / period) + 1  # nombre de temps dans la partie
    t_of = lambda k: phase + k * period  # noqa: E731
    anchors = sorted({int(round((d - phase) / period)) for d in drops if 0 <= round((d - phase) / period) < nb})
    pat = MONTEE.get(bps, MONTEE[4])
    fixed, montee = {0}, set()
    for a in anchors:
        fixed.add(a)
        pos = a
        for L in reversed(pat):
            if pos - L <= 2:
                break
            pos -= L
            fixed.add(pos)
        montee.update(range(pos, a))
    ref = anchors[0] if anchors else 0
    low = (energy < np.percentile(energy, 30)) if energy is not None and len(energy) >= 2 else np.zeros(nb + 1, bool)
    low = np.concatenate([low, np.zeros(max(0, nb + 2 * bps - len(low)), bool)])
    cuts = set(fixed)
    for k in range(1, nb):
        if (k - ref) % bps or k in montee:
            continue
        if bps <= 8 and (k - ref) % (2 * bps) and low[max(0, k - bps):k + bps].mean() > 0.7:
            continue  # break : plan deux fois plus long, toujours calé sur la grille du drop
        cuts.add(k)
    cuts = {k for k in cuts if not (k in montee and k not in fixed)}
    times = sorted({0.0} | {float(t_of(k)) for k in cuts if 0 < t_of(k) < total - 0.25} | {float(total)})
    if len(times) > 2 and times[1] - times[0] < period * bps * 0.6 and times[1] - times[0] < 0.8:
        del times[1]  # pas de micro-plan au tout début
    if len(times) > 2 and times[-1] - times[-2] < period * bps * 0.5:
        del times[-2]  # ni à la toute fin
    return times


def _slots(total, bpm, phase, bps, drops, has_sync, n_slow, energy=None) -> list:
    """Découpe une partie en cases calées sur les temps : [(debut, fin, type)] avec type libre/sync/ralenti.

    drops : positions des drops dans la partie (le 1er peut garder l'image synchro) ; n_slow ralentis,
    placés chacun juste après un drop.
    """
    drops = [d for d in (drops or []) if d is not None]
    period = 60.0 / bpm
    step = period * bps
    cuts = _coupes_musique(total, period, phase, bps, drops, energy)
    slots = [[a, b, "libre"] for a, b in zip(cuts[:-1], cuts[1:])]
    if drops and has_sync:
        d0 = phase + round((drops[0] - phase) / period) * period  # drop calé sur le temps
        for s in slots:
            if s[0] - 0.02 <= d0 < s[1] - 0.02 or (d0 <= s[0] < d0 + step - 0.02):
                s[2] = "sync"
    for i in range(min(n_slow, max(1, len(drops)) if n_slow else 0)):
        if len(slots) <= 3:
            break
        d = drops[i] if i < len(drops) else None
        syncs = [k for k, s in enumerate(slots) if s[2] == "sync"]
        if i == 0 and syncs:
            k0 = max(syncs) + 1
        elif d is not None:
            k0 = next((k for k, s in enumerate(slots) if s[0] <= d < s[1]), len(slots) // 2) + 1
        else:
            k0 = len(slots) // 2
        if k0 >= len(slots) - 1 or slots[k0][2] != "libre":
            continue
        k1 = k0
        while k1 < len(slots) - 2 and slots[k1][1] - slots[k0][0] < 3.0 and slots[k1 + 1][2] == "libre":
            k1 += 1
        slots = slots[:k0] + [[slots[k0][0], slots[k1][1], "ralenti"]] + slots[k1 + 1:]
    return [tuple(s) for s in slots]


LONG = 30.0  # au-delà : montage en plusieurs parties qui racontent la soirée


def _n_parties(total: float) -> int:
    return 1 if total <= LONG else int(min(6, max(2, round(total / 24))))


def _intensite(z: dict, start: float, dur: float) -> float:
    """Intensité visuelle d'un plan : mouvement, flashs de lumière, couleur (pour la marier au son)."""
    a, b = int(start / HOP), max(int(start / HOP) + 1, int((start + dur) / HOP))
    v = z["mouvement"][a:b].mean() + 0.6 * z["lumiere"][a:b].mean() + 0.3 * z["couleur"][a:b].mean()
    return float(v) if np.isfinite(v) else 0.0


def caler_geste(clip: Clip, start: float, dur: float, temps: list, marge: float = 1.0) -> float:
    """Décale le plan (±1 s) pour qu'un pic visuel (bras levés, flash, saut) tombe sur la coupe et les kicks.

    temps : positions des temps dans la case (0 = la coupe). Retourne le nouveau début du plan.
    """
    fps = 10.0
    s0 = max(0.0, start - marge)
    L = dur + 2 * marge
    fr = _frames(clip, s0, L, 96, 54, fps)
    if len(fr) < 4:
        return start
    f = fr.astype(np.float32)
    mot = np.abs(np.diff(f, axis=0)).mean(axis=(1, 2))
    lum = np.maximum(0, np.diff(f.mean(axis=(1, 2))))
    acc = mot / (np.median(mot) + 1e-3) + 2.0 * lum / (np.median(lum) + 1.0)
    acc = np.concatenate([[0.0], acc])
    acc = np.convolve(acc, np.array([0.25, 0.5, 1.0, 0.5, 0.25]) / 2.5, mode="same")  # ±2 images de tolérance
    w = [2.0 if abs(t) < 1e-6 else 1.0 for t in temps]
    best, best_d = -1.0, 0.0
    lim_hi = (clip.duration or 1e9) - dur - 0.2
    for d in np.arange(-marge, marge + 1e-6, 0.1):
        st = start + d
        if st < 0 or st > lim_hi:
            continue
        idx = [int(round((st + t - s0) * fps)) for t in temps]
        if any(i < 0 or i >= len(acc) for i in idx):
            continue
        sc = sum(wi * acc[i] for wi, i in zip(w, idx)) - 0.15 * abs(d)  # on reste proche du meilleur moment
        if sc > best:
            best, best_d = sc, float(d)
    return round(start + best_d, 3)


def _chevauche(clip: str, a: float, b: float, moments: list, marge: float = 1.0) -> bool:
    return any(m["clip"] == clip and a < m["start"] + m["dur"] + marge and b > m["start"] - marge for m in moments)


def _recap_plans(groupes, sections, all_slots, cands, favoris, utilises, scores, byname, step, cadrer, variante, log):
    """Récap : un bloc de cases par event, dans l'ordre de l'année ; ses meilleurs moments (★ d'abord) dedans."""
    E = len(groupes)
    gi = {c: g for g, grp in enumerate(groupes) for c in grp["clips"]}
    libres = [k for k, sl in enumerate(all_slots) if sl["type"] == "libre"]
    if any("groupe" in x for x in sections):  # musique des events : la partie i appartient à son event
        blocs = [(sections[i]["groupe"], [k for k in libres if all_slots[k]["sec"] == i]) for i in range(len(sections))]
    else:  # un seul morceau : on le partage en blocs égaux, un par event
        n = len(libres)
        actifs = list(range(E)) if n >= E else sorted(range(E), key=lambda g: -len(groupes[g]["clips"]))[:n]
        actifs.sort()
        bounds = [round(i * n / len(actifs)) for i in range(len(actifs) + 1)]
        blocs = [(g, libres[bounds[i]:bounds[i + 1]]) for i, g in enumerate(actifs)]
    used, reserve, assign, titres, photo_assign = [], [], {}, [], {}
    from . import photos as ph_mod
    T = max(sl["b"] for sl in all_slots)
    avec = [g for g, bl in blocs if bl and groupes[g].get("photos")]
    for g, bloc in blocs:
        if not bloc:
            continue
        pa = {}
        if groupes[g].get("photos"):  # photos : 20 % du récap au plus, réparties entre les events qui en ont
            bud = min(ph_mod.PART_MAX * T / max(1, len(avec)),
                      0.45 * sum(all_slots[k]["b"] - all_slots[k]["a"] for k in bloc))
            pa = ph_mod.placer(bloc, all_slots, groupes[g]["photos"], bud, groupes[g]["nom"],
                               groupes[g].get("date", ""), f"g{g}", alterne=avec.index(g) % 2 == 1)
            photo_assign.update(pa)
        polaroid = any(v["forme"] == "polaroid" for v in pa.values())
        bloc_ph = bloc
        bloc = [k for k in bloc if k not in pa or pa[k].get("fin")]  # une case à moitié photo garde sa vidéo
        if not bloc:
            if not polaroid:
                titres.append({"t": round(min(all_slots[k]["a"] for k in bloc_ph), 3), "texte": groupes[g]["nom"],
                               "sous": groupes[g].get("date", "")})
            continue
        q = len(bloc)
        pool = []
        for f in favoris:
            if gi.get(f["clip"]) == g and not _chevauche(f["clip"], f["start"], f["start"] + f.get("dur", step), utilises):
                pool.append((99.0, Shot(byname[f["clip"]], float(f["start"]), step)))
        mine = [e for e in cands if gi.get(e.clip) == g]
        if mine:
            off = (variante * q) % len(mine)
            mine = mine[off:] + mine[:off]
        for e in mine:
            if favoris and _chevauche(e.clip, e.start, e.end, favoris, marge=0.0):
                continue
            k = 2 if (len(mine) < q and e.end - e.start >= 2.5 * step) else 1  # peu de moments : deux plans par extrait
            for j in range(k):
                a = e.start + j * (e.end - e.start) / k
                st = _best_window(scores[e.clip], a, a + (e.end - e.start) / k, step)
                pool.append((_intensite(scores[e.clip], st, step), Shot(byname[e.clip], st, step)))
            if len(pool) >= q + 3:
                break
        if not pool:
            log(f"  {groupes[g]['nom']} : aucun moment fort trouvé.")
            if not polaroid:
                titres.append({"t": round(min(all_slots[k]["a"] for k in bloc_ph), 3), "texte": groupes[g]["nom"],
                               "sous": groupes[g].get("date", "")})
            continue
        u, r = pool[:q], pool[q:]
        for _, sh in u:
            cadrer(sh)
        u.sort(key=lambda t: (t[1].clip.creation_time, t[1].clip.name, t[1].start))
        for k, shot in zip(sorted(bloc, key=lambda k: all_slots[k]["energie"]), sorted(u, key=lambda t: t[0])):
            assign[k] = shot
        for k in bloc[len(u):]:  # pas assez d'images pour cet event : on reprend ses plans
            assign[k] = u[(k - bloc[0]) % len(u)]
        used += u
        reserve += r
        t0 = min(all_slots[k]["a"] for k in bloc_ph)
        if any("groupe" in x for x in sections):
            t0 = min(t0, min(sl["a"] for sl in all_slots if sl["sec"] == all_slots[bloc[0]]["sec"]))
        if polaroid:  # le nom est écrit sur le polaroid
            continue
        titres.append({"t": round(t0, 3), "texte": groupes[g]["nom"], "sous": groupes[g].get("date", "")})
    if not used:
        raise SystemExit("Aucun moment fort trouvé dans ces events.")
    nph = len({v["pid"] for v in photo_assign.values()})
    log(f"  Récap : {len(blocs)} events, {len(used)} plans vidéo" + (f", {nph} passage(s) photo" if nph else "")
        + ", recadrés et calés sur les temps…")
    return used, reserve, assign, titres, photo_assign


def _multicam_drop(out: list, byname: dict, angles: Dict[str, float], cadrer, log) -> list:
    """Au drop (image synchro), on garde le vrai son et on alterne les caméras tous les 2 temps."""
    from . import multicam
    res, n_alt = [], 0
    for d in out:
        tps = d.get("temps") or [0.0]
        if d["type"] != "sync" or d["clip"] not in angles or len(tps) < 3:
            res.append(d)
            continue
        bornes = [t for t in tps[::2] if t < (d["b"] - d["a"]) - 0.2]
        bornes = (bornes if bornes and bornes[0] < 1e-6 else [0.0] + bornes) + [d["b"] - d["a"]]
        pieces = []
        for j in range(len(bornes) - 1):
            o, L = bornes[j], bornes[j + 1] - bornes[j]
            clip, st = d["clip"], d["start"] + o
            if j % 2 == 1:
                alt = multicam.autre_angle(d["clip"], st, L, byname, angles)
                if alt:
                    clip, st = alt
            if pieces and pieces[-1]["clip"] == clip and abs(pieces[-1]["start"] + pieces[-1]["dur"] - st) < 0.05:
                pieces[-1]["dur"] = round(pieces[-1]["dur"] + L, 3)
                pieces[-1]["b"] = round(d["a"] + o + L, 3)
                continue
            sh = Shot(byname[clip], st, L)
            if clip == d["clip"]:
                sh.mode, sh.cx = d.get("mode", "serre"), d.get("cx", 0.5)
            else:
                cadrer(sh)
            x = dict(d)
            x.update(_shot_dict(sh, d.get("score", 0.0)))
            x.update(a=round(d["a"] + o, 3), b=round(d["a"] + o + L, 3),
                     temps=[round(t - o, 3) for t in tps if o - 1e-6 <= t < o + L - 1e-6] or [0.0])
            pieces.append(x)
        n_alt += sum(1 for x in pieces if x["clip"] != d["clip"])
        res += pieces
    if n_alt:
        log(f"  Multicam : {n_alt} changement(s) d'angle au drop, toujours synchro avec le son.")
    return res


def plan_reel(clips: List[Clip], scores, extracts: List[Extract], total: float = 20.0, style: str = "A",
              variante: int = 0, son=None, son_debut: Optional[float] = None, log=print,
              fmt: str = "9:16", favoris: Optional[list] = None, utilises: Optional[list] = None,
              bannis: Optional[list] = None, groupes: Optional[list] = None,
              angles: Optional[Dict[str, float]] = None) -> dict:
    """Prépare un Reel sans le rendre : musique, cases, plan choisi pour chaque case, plans de réserve.

    Format court (<= 30 s) : un passage, un drop. Format long : plusieurs parties dans l'ordre de la soirée,
    chacune autour de son drop (son de l'event), ou un long passage du morceau choisi avec tous ses drops.

    groupes (récap de l'année) : [{"nom", "date", "clips": [noms]}] dans l'ordre de l'année. Chaque event a son bloc
    de plans, dans l'ordre ; avec la musique des events, chaque event a sa partie autour de son propre drop.
    """
    sons = [son] if isinstance(son, str) else list(son or [])
    byname = {c.name: c for c in clips}
    favoris = [f for f in (favoris or []) if f.get("clip") in byname]
    utilises = [u for u in (utilises or []) if u.get("clip") in byname]
    ranked = sorted(extracts, key=lambda e: -e.score)
    label, bps, nom = STYLES.get(style, STYLES["A"])
    horiz = fmt == "16:9"

    def cadrer(sh):
        if horiz:
            sh.mode, sh.cx = "plein", 0.5
        else:
            sh.mode, sh.cx = framing(sh.clip, sh.start, sh.dur)
    if total > LONG:
        bps *= 2  # format long : un rythme plus posé, qui laisse respirer les images
    n_sec = _n_parties(total)

    # 1. Musique : une ou plusieurs parties.
    sections = []
    if groupes:
        n_sec = 1  # récap : le découpage se fait par event, pas par durée
    if groupes and not sons:
        sec = total / len(groupes)
        for g, grp in enumerate(groupes):
            names = set(grp["clips"])
            bl = _beds([c for c in clips if c.name in names], scores, [e for e in ranked if e.clip in names],
                       sec, 1 + variante, [], None, lambda *a: None)
            if not bl:
                log(f"  {grp['nom']} : pas de son exploitable, ses images iront dans la partie voisine.")
                continue
            b = bl[variante % len(bl)]
            sections.append({"src": b["src"], "start": b["start"], "dur": sec, "groupe": g,
                             "drops": [b["drop_at"]] if b["drop_at"] is not None else [], "sync": b["sync"]})
        if not sections:
            raise SystemExit("Aucun event avec du son exploitable : choisis un morceau pour le récap.")
        sec = total / len(sections)
        for x in sections:
            x["dur"] = sec
        log(f"  Récap : {len(sections)} parties de {sec:.0f} s, une par event, dans l'ordre de l'année")
    elif sons:
        path = sons[variante % len(sons)]
        if n_sec == 1:
            bl = _beds(clips, scores, ranked, total, 3, [path], son_debut, log)
            bed = bl[(variante // len(sons)) % len(bl)]
            sections = [{"src": path, "start": bed["start"], "dur": total,
                         "drops": [bed["drop_at"]] if bed["drop_at"] is not None else [], "sync": None}]
        else:
            song = len(beats.load_audio(path, 0, 24 * 3600)) / beats.SR
            if song < total + 0.5:
                log(f"  Le morceau ne dure que {song:.0f} s : le Reel fera {int(song)} s.")
                total = float(int(song))
            found = track_drops(path, total * 0.3, n=6) if son_debut is None else []
            first = min((st + (at or 0) for st, at in found), default=None)
            start = son_debut if son_debut is not None else max(0.0, (first or 0) - min(12.0, total * 0.2))
            start = max(0.0, min(start, song - total))
            drops = sorted(st + at - start for st, at in found if at is not None and 0 < st + at - start < total - 3)
            sections = [{"src": path, "start": start, "dur": total, "drops": drops, "sync": None}]
        log(f"  Son {Path(path).name} : " + (", ".join(f"drop à {sections[0]['start'] + d:.0f} s"
                                                       for d in sections[0]["drops"]) or "pas de drop net"))
    else:
        for n in range(n_sec, 0, -1):
            sec = total / n
            bl = _beds(clips, scores, ranked, sec, n + 2 + len(utilises), [], None, log)
            neufs = [b for b in bl if not _chevauche(b["sync"], b["start"], b["start"] + sec, utilises)]
            if len(neufs) >= n:
                bl = neufs
            if len(bl) >= n:
                break
        if not bl:
            raise SystemExit("Aucun rush assez long avec du son pour servir de musique : choisis un son.")
        if n == 1:
            bl = [bl[variante % len(bl)]]
        else:
            off = variante % len(bl)
            bl = (bl[off:] + bl[:off])[:n]
            bl.sort(key=lambda b: (byname[b["sync"]].creation_time, b["sync"]))  # ordre de la soirée
        sec = total / len(bl)
        for b in bl:
            sections.append({"src": b["src"], "start": b["start"], "dur": sec,
                             "drops": [b["drop_at"]] if b["drop_at"] is not None else [], "sync": b["sync"]})
        if len(sections) > 1:
            log(f"  {len(sections)} parties de {sec:.0f} s, dans l'ordre de la soirée")

    # 2. Tempo et cases de chaque partie.
    slows = [] if groupes else [c for c in clips if c.slowmo]
    n_slow_tot = min(len(slows), max(1, len(sections))) if slows else 0
    slow_secs = set(np.linspace(0, len(sections) - 1, n_slow_tot).round().astype(int).tolist()) if n_slow_tot else set()
    if sons and n_slow_tot and len(sections) == 1:
        n_slow_one = min(len(slows), max(1, len(sections[0]["drops"])), 1 if total <= LONG else 3)
    else:
        n_slow_one = 1
    all_slots, t0 = [], 0.0
    for i, sec in enumerate(sections):
        x = beats.load_audio(sec["src"], sec["start"], sec["dur"])
        bpm, phase, conf = beats.beat_grid(x)
        if conf < 0.2:
            bpm, phase = 124.0, 0.0
        sec["bpm"], sec["phase"] = round(float(bpm), 2), round(float(phase), 3)
        ns = n_slow_one if i in slow_secs else 0
        en = energie_par_temps(x, 60.0 / bpm, phase, sec["dur"])
        for a, b, t in _slots(sec["dur"], bpm, phase, bps, sec["drops"], sec["sync"] is not None, ns, en):
            ka, kb = int(max(0, a - phase) / (60.0 / bpm)), int(max(0, b - phase) / (60.0 / bpm)) + 1
            e_slot = float(en[ka:max(ka + 1, kb)].mean()) if len(en) else 0.0
            per = 60.0 / bpm
            k0 = int(np.ceil((a - phase) / per - 1e-6))
            tps = [round(phase + k * per - a, 3) for k in range(k0, k0 + 64) if phase + k * per < b - 0.05]
            all_slots.append({"a": t0 + a, "b": t0 + b, "type": t, "sec": i, "rel": a, "energie": e_slot,
                              "temps": tps or [0.0]})
        t0 += sec["dur"]
    step = 60.0 / sections[0]["bpm"] * bps

    # 3. Plans candidats : les meilleurs moments, décalés selon la variante pour varier les propositions.
    syncs = {s["sync"] for s in sections if s["sync"]}
    n_free = sum(1 for s in all_slots if s["type"] == "libre")
    cands = []
    for e in ranked:
        c = byname[e.clip]
        if c.slowmo:
            continue  # les ralentis ont leur case dédiée
        if any(e.clip == s["sync"] and not (e.end < s["start"] or e.start > s["start"] + s["dur"]) for s in sections):
            continue  # ce passage sert déjà de son + image synchronisée
        cands.append(e)
    if bannis:  # moments écartés au tri : jamais proposés
        ban = [{"clip": m["clip"], "start": m["start"], "dur": m["end"] - m["start"]} for m in bannis]
        cands = [e for e in cands if not _chevauche(e.clip, e.start, e.end, ban, marge=0.0)] or cands
    if not cands:
        raise SystemExit("Aucun moment fort trouvé.")
    if utilises:
        neufs = [e for e in cands if not _chevauche(e.clip, e.start, e.end, utilises)]
        deja = [e for e in cands if _chevauche(e.clip, e.start, e.end, utilises)]
        if len(neufs) < n_free:
            log(f"  Peu de moments jamais postés ({len(neufs)}) : quelques moments déjà validés sont réutilisés.")
        cands = neufs
    else:
        deja = []
    off = (variante * n_free) % max(1, len(cands))
    cands = cands[off:] + cands[:off] + deja
    titres = []
    if groupes:
        used, reserve, assign, titres, photo_assign = _recap_plans(groupes, sections, all_slots, cands, favoris, utilises, scores,
                                                      byname, step, cadrer, variante, log)
    if not groupes:
        pool = []
        for f in favoris:  # tes favoris passent en premier (sauf s'ils sont déjà dans un Reel validé)
            if not _chevauche(f["clip"], f["start"], f["start"] + f.get("dur", step), utilises):
                pool.append((99.0, Shot(byname[f["clip"]], float(f["start"]), step)))
        if pool:
            log(f"  {len(pool)} moment(s) favori(s) utilisé(s) en priorité.")
        vus = []  # multicam : instants réels déjà pris (le même moment vu par une autre cam = doublon)
        for e in cands:  # format long : un extrait assez long donne deux plans différents
            if favoris and _chevauche(e.clip, e.start, e.end, favoris, marge=0.0):
                continue  # déjà pris comme favori
            if angles and e.clip in angles:
                ta, tb = angles[e.clip] + e.start, angles[e.clip] + e.end
                if any(not (tb < a - 1.0 or ta > b + 1.0) for a, b in vus):
                    continue
                vus.append((ta, tb))
            k = 2 if (total > LONG and e.end - e.start >= 2.5 * step) else 1
            for j in range(k):
                a = e.start + j * (e.end - e.start) / k
                st = _best_window(scores[e.clip], a, a + (e.end - e.start) / k, step)
                pool.append((_intensite(scores[e.clip], st, step), Shot(byname[e.clip], st, step)))
            if len(pool) >= n_free + 12:
                break
        used, reserve = pool[:n_free], pool[n_free:]
        log(f"  Reel {nom} : recadrage de {len(used)} plans et calage des gestes sur les temps…")
        for _, s in used:
            cadrer(s)

        # 4. Ordre : par partie (chronologique si format long), montée avant le drop, le plus fort après.
        if len(sections) > 1:
            used.sort(key=lambda t: (t[1].clip.creation_time, t[1].clip.name, t[1].start))
        groups, k = [], 0
        for i in range(len(sections)):
            n_i = sum(1 for s in all_slots if s["sec"] == i and s["type"] == "libre")
            groups.append(used[k:k + n_i])
            k += n_i
        # Mariage image / son : dans chaque partie, le plan le plus intense va sur la case la plus énergique.
        assign = {}
        for i, g in enumerate(groups):
            idx = [k for k, sl in enumerate(all_slots) if sl["sec"] == i and sl["type"] == "libre"]
            idx_sorted = sorted(idx, key=lambda k: all_slots[k]["energie"])
            g_sorted = sorted(g, key=lambda t: t[0])
            for k, shot in zip(idx_sorted, g_sorted):
                assign[k] = shot
    seqs = [iter(()) for _ in sections]
    if not groupes:
        photo_assign = {}

    out, slow_k = [], variante
    for ks, s in enumerate(all_slots):
        i, a, b, t = s["sec"], s["a"], s["b"], s["type"]
        sec = sections[i]
        if t == "libre" and ks in photo_assign:
            from . import photos as ph_mod
            pa = photo_assign[ks]
            for d in ph_mod.plans_photo(pa, s):
                d.update(type="photo", partie=i, temps=[0.0], energie=round(s["energie"], 3))
                out.append(d)
            if not pa.get("fin"):
                continue
            # la vidéo reprend après la photo, toujours calée sur les temps
            f = pa["fin"]
            s = dict(s, a=a + f, temps=[round(x - f, 3) for x in s["temps"] if x >= f - 0.01] or [0.0])
            a = s["a"]
        if t == "sync":
            c = byname[sec["sync"]]
            sh = Shot(c, sec["start"] + s["rel"], b - a)
            cadrer(sh)
            d = _shot_dict(sh)
        elif t == "ralenti":
            sc = slows[slow_k % len(slows)]
            slow_k += 1
            dd = max(4.0, b - a)
            st = (_best_window_libre(scores[sc.name], 0.5, max(0.5, sc.duration - 0.5), dd, sc.name,
                                     utilises + [x for x in out if x["clip"] == sc.name])
                  if sc.name in scores else 0.5)
            sh = Shot(sc, st, dd)
            cadrer(sh)
            d = _shot_dict(sh)
        else:
            if ks in assign:
                sc_, sh = assign[ks]
            else:
                sc_, sh = used[len(out) % len(used)]
            sh = Shot(sh.clip, caler_geste(sh.clip, sh.start, b - a, s["temps"]), sh.dur, sh.cx, sh.mode)
            d = _shot_dict(sh, sc_)
        d.update(a=round(a, 3), b=round(b, 3), type=t, partie=i, temps=s["temps"], energie=round(s["energie"], 3))
        out.append(d)
    if angles:
        out = _multicam_drop(out, byname, angles, cadrer, log)
    first = sections[0]
    return {
        "version": 2, "format": fmt, "style": style, "nom": nom, "label": label, "bps": bps, "duree": total, "variante": variante,
        "son": {"src": first["src"], "start": first["start"],
                "drop_at": first["drops"][0] if first["drops"] else None, "externe": bool(sons)},
        "sections": [{k: v for k, v in sec.items()} for sec in sections],
        "bpm": first["bpm"], "phase": first["phase"], "plans": out,
        "reserve": [_shot_dict(sh, sc, framed=False) for sc, sh in reserve], "exclus": [],
        "titres": titres,
        "photos_reserve": [x for g in (groupes or []) for x in (g.get("photos") or [])
                           if x["src"] not in {y["src"] for v in photo_assign.values() for y in v["photos"]}],
    }


def edit_plan(plan: dict, byname: Dict[str, Clip], k: int, action: str) -> dict:
    """Modifie une case : 'changer' (plan suivant de la réserve), 'retirer' (idem, sans le remettre), 'cadrage'."""
    p = plan["plans"][k]
    if p.get("photo"):
        if action == "cadrage":
            return plan
        if action == "angle":
            raise SystemExit("C'est une photo : pas d'autre angle.")
        res = plan.get("photos_reserve") or []
        if action == "changer" and res:  # une autre photo, même forme
            ev = [x for x in res if x.get("event") == p.get("photo_event")] or res
            new = ev[0]
            res.remove(new)
            res.append({"src": p["photo"], "jpg": p["photo_jpg"], "event": p.get("photo_event", ""),
                        "orient": p.get("orient", "h"), "score": p.get("score", 0.0), "date": ""})
            p.update(photo=new["src"], photo_jpg=new["jpg"], photo_event=new.get("event", ""),
                     orient=new.get("orient", "h"), score=new.get("score", 0.0))
            p.pop("stats", None)
            return plan
        for key in ("photo", "photo_jpg", "photo_event", "forme", "orient", "nom", "sous", "pid"):
            p.pop(key, None)
        p["type"] = "libre"
        p["clip"] = ""
        action = "retirer"  # plus de photo : un plan vidéo de la réserve prend la place
    if action == "cadrage":
        if p.get("mode") != "plein":
            p["mode"] = "large" if p.get("mode") == "serre" else "serre"
        return plan
    if action == "angle":
        from . import multicam
        t0 = (plan.get("multicam") or {}).get("t0") or {}
        d = float(p["b"] - p["a"]) if p["type"] != "ralenti" else float(p["dur"])
        alt = multicam.autre_angle(p["clip"], float(p["start"]), d, byname, t0)
        if not alt:
            raise SystemExit("Pas d'autre caméra qui filmait à cet instant.")
        s = Shot(byname[alt[0]], alt[1], max(d, float(p["dur"])))
        if plan.get("format") == "16:9":
            s.mode, s.cx = "plein", 0.5
        else:
            s.mode, s.cx = framing(s.clip, s.start, s.dur)
        p.update(_shot_dict(s, p.get("score", 0.0)))
        p.pop("stats", None)  # même instant, autre caméra : le type (synchro, libre) ne change pas
        return plan
    if action not in ("changer", "retirer"):
        raise ValueError(action)
    res = [r for r in plan["reserve"] if (r["clip"], r["start"]) not in {(e["clip"], e["start"]) for e in plan["exclus"]}]
    if not res:
        raise SystemExit("Plus de plan de rechange pour ce Reel : demande une autre proposition.")
    # le plan de rechange dont l'intensité colle le mieux à l'énergie de la case
    es = sorted(x.get("energie") for x in plan["plans"] if x.get("energie") is not None)
    j = 0
    if p.get("energie") is not None and len(es) > 1 and len(res) > 1:
        pe = sum(1 for x in es if x < p["energie"]) / (len(es) - 1)
        sc = sorted(r.get("score", 0.0) for r in res if r.get("score", 0.0) < 90)
        if sc:
            def pr(r):
                v = r.get("score", 0.0)
                return 0.0 if v >= 90 else abs(sum(1 for x in sc if x < v) / max(1, len(sc) - 1) - pe)
            j = min(range(min(len(res), 8)), key=lambda i: pr(res[i]))
    new = res.pop(j)
    plan["reserve"] = res
    old = {key: p[key] for key in ("clip", "start", "dur", "score") if key in p}
    if p["type"] != "sync" and p.get("clip"):  # le plan synchro est lié au son, on ne le remet pas en réserve
        (plan["exclus"] if action == "retirer" else plan["reserve"]).append(old)
    s = _shot(new, byname)
    s.dur = max(s.dur, p["b"] - p["a"])
    s.start = caler_geste(s.clip, s.start, p["b"] - p["a"], p.get("temps") or [0.0])
    if plan.get("format") == "16:9":
        s.mode, s.cx = "plein", 0.5
    else:
        s.mode, s.cx = framing(s.clip, s.start, s.dur)
    p.update(_shot_dict(s, new.get("score", 0.0)))
    p.pop("stats", None)  # nouvelle image : la correction couleur sera recalculée
    p["type"] = "libre"
    return plan


def vignettes(plan: dict, byname: Dict[str, Clip], folder: Path) -> dict:
    """Une image 9:16 par case, avec le cadrage choisi (depuis le proxy)."""
    import hashlib
    folder.mkdir(parents=True, exist_ok=True)
    keep = set()
    ckey = json.dumps(plan.get("couleur") or {}, sort_keys=True)
    for p in plan["plans"]:
        if p.get("photo"):
            from . import photos as ph_mod
            key = f"photo|{p['photo']}|{p['forme']}|{p.get('nom')}|{plan.get('format')}|{ckey}"
            name = hashlib.md5(key.encode()).hexdigest()[:12] + ".jpg"
            dst = folder / name
            if not dst.exists():
                size = FORMATS.get(plan.get("format", "9:16"), FORMATS["9:16"])["vignette"]
                raw = folder / ("_" + name)
                try:
                    ph_mod.vignette(p, (size[0] * 2, size[1] * 2), raw)
                    col = couleur.filtre(plan.get("couleur"), None, hd=False)
                    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(raw), "-vf",
                                    f"scale={size[0]}:{size[1]}" + col, "-q:v", "4", str(dst)], check=False)
                finally:
                    raw.unlink(missing_ok=True)
            p["vignette"] = str(dst)
            keep.add(name)
            continue
        c = byname[p["clip"]]
        t = p["start"] + min(p["dur"], p["b"] - p["a"]) / 2
        if "stats" not in p:
            p["stats"] = couleur.stats(str(c.analysis_path), t)
        key = f"{p['clip']}|{p['start']}|{p.get('mode')}|{p.get('cx')}|{ckey}"
        name = hashlib.md5(key.encode()).hexdigest()[:12] + ".jpg"
        dst = folder / name
        if not dst.exists():
            vf = _crop_filter(c, p.get("mode", "serre"), p.get("cx", 0.5),
                              *FORMATS.get(plan.get("format", "9:16"), FORMATS["9:16"])["vignette"])
            vf += couleur.filtre(plan.get("couleur"), p.get("stats"), hd=False)
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", str(c.analysis_path),
                            "-map", "0:v:0", "-frames:v", "1", "-vf", vf, "-q:v", "4", str(dst)], check=False)
        p["vignette"] = str(dst)
        keep.add(name)
    for f in folder.glob("*.jpg"):
        if f.name not in keep:
            f.unlink()
    return plan


def render_plan(plan: dict, byname: Dict[str, Clip], out: Path, apercu: bool = False, log=print) -> dict:
    """Rend un plan : aperçu rapide (proxys, 360x640) ou version HD (fichiers HQ, 1080x1920)."""
    son = plan["son"]
    total = float(plan["duree"])
    sections = plan.get("sections") or [{"src": son["src"], "start": son["start"], "dur": total}]
    if apercu and not son["externe"]:
        # Son de l'event : on lit le proxy plutôt que le gros fichier HQ.
        hq2lrf = {str(c.hq_path): str(c.analysis_path) for c in byname.values() if c.is_proxy and c.hq_path}
        sections = [dict(s, src=hq2lrf.get(s["src"], s["src"])) for s in sections]
    tmp = Path(tempfile.mkdtemp(prefix="groovecut_"))
    parts = []
    n = len(plan["plans"])
    try:
        for k, p in enumerate(plan["plans"]):
            frames = max(1, int(round(p["b"] * FPS)) - int(round(p["a"] * FPS)))
            dst = tmp / f"{k:03d}.mp4"
            if p.get("photo"):
                from . import photos as ph_mod
                size = FORMATS.get(plan.get("format", "9:16"), FORMATS["9:16"])["apercu" if apercu else "hd"]
                ph_mod.rendre(p, frames, dst, size, FPS, couleur.filtre(plan.get("couleur"), None, hd=not apercu),
                              apercu=apercu, fade_out=(k == n - 1))
                parts.append(dst)
                if not apercu:
                    log(f"  [{k + 1}/{n}] photo rendue")
                continue
            _render_shot(_shot(p, byname), frames, dst, fade_out=(k == n - 1), apercu=apercu,
                         fmt=plan.get("format", "9:16"),
                         col=couleur.filtre(plan.get("couleur"), p.get("stats"), hd=not apercu))
            parts.append(dst)
            if not apercu:
                log(f"  [{k + 1}/{n}] plan rendu")
        lst = tmp / "liste.txt"
        lst.write_text("".join(f"file '{p}'\n" for p in parts))
        out.parent.mkdir(parents=True, exist_ok=True)
        # Son : les parties bout à bout (micro-fondus aux raccords), fondu au début et à la fin.
        args = ["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst)]
        fc = []
        for i, sec in enumerate(sections):
            args += ["-ss", f"{sec['start']:.3f}", "-t", f"{sec['dur']:.3f}", "-i", sec["src"]]
            fi = "afade=t=in:d=0.3" if i == 0 else "afade=t=in:d=0.04"
            fo = (f"afade=t=out:st={max(0, sec['dur'] - 1.2):.2f}:d=1.2" if i == len(sections) - 1
                  else f"afade=t=out:st={max(0, sec['dur'] - 0.04):.3f}:d=0.04")
            fc.append(f"[{i + 1}:a:0]aresample=48000,aformat=channel_layouts=stereo,"
                      f"atrim=0:{sec['dur']:.3f},apad=whole_dur={sec['dur']:.3f},{fi},{fo}[a{i}]")
        fc.append("".join(f"[a{i}]" for i in range(len(sections))) + f"concat=n={len(sections)}:v=0:a=1[aout]")
        args += ["-filter_complex", ";".join(fc), "-map", "0:v", "-map", "[aout]", "-c:v", "copy",
                 "-c:a", "aac", "-b:a", "128k" if apercu else "192k", "-ar", "48000", "-ac", "2",
                 "-t", f"{total:.3f}", "-write_tmcd", "0", "-movflags", "+faststart", str(out)]
        subprocess.run(args, check=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return {"fichier": str(out), "bpm": plan["bpm"], "plans": n, "duree": round(total, 1)}


def make_reels(clips: List[Clip], scores: Dict[str, Dict[str, np.ndarray]], extracts: List[Extract],
               out_dir: Path, n_variants: int = 3, total: float = 20.0,
               son=None, son_debut: Optional[float] = None, log=print) -> List[dict]:
    """Fabrique directement n Reels HD (un par style). son : None, un chemin ou une liste (un par Reel)."""
    byname = {c.name: c for c in clips}
    if out_dir.exists():
        for old in out_dir.glob("reel_*.mp4"):
            old.unlink()
    slows = [c for c in clips if c.slowmo]
    if slows:
        log(f"  {len(slows)} ralenti(s) trouvé(s), placé(s) après le drop.")
    results = []
    codes = list(STYLES)
    for v in range(n_variants):
        plan = plan_reel(clips, scores, extracts, total, codes[v % len(codes)], v, son, son_debut, log)
        out = out_dir / f"reel_{plan['label']}.mp4"
        source = Path(plan["son"]["src"]).name if plan["son"]["externe"] else "musique de l'event"
        log(f"  Reel {plan['label']} : montage ({source})…")
        info = render_plan(plan, byname, out, log=lambda *_: None)
        log(f"  -> {out.name} : {info['plans']} plans, {info['bpm']} BPM, {info['duree']} s")
        results.append(info)
    return results

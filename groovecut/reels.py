"""Reels verticaux 9:16 automatiques, calés sur les temps de la musique.

Principe d'un Reel :
1. Le son : un passage de la musique de l'event autour d'un drop (ou un son fourni).
2. La grille : tempo + temps détectés sur ce son ; une coupe tous les N temps.
3. Les plans : les meilleurs moments de l'event, dans un ordre qui monte en énergie ;
   au moment du drop, on garde la vraie image synchronisée avec le son.
4. Le cadre : recadrage 9:16 centré sur l'endroit de l'image où ça bouge le plus.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np

from . import beats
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


def _best_window(z: Dict[str, np.ndarray], a: float, b: float, d: float) -> float:
    """Début du meilleur passage de durée d dans [a, b] (selon le score)."""
    tot = z["total"]
    ia, ib, n = int(a / HOP), int(b / HOP), max(1, int(d / HOP))
    if ib - ia <= n:
        return max(0.0, min(a, (b - d)))
    c = np.convolve(tot[ia:ib], np.ones(n) / n, mode="valid")
    return (ia + int(np.argmax(c))) * HOP


def action_center(clip: Clip, start: float, dur: float) -> float:
    """Position horizontale (0..1) où se concentre le mouvement pendant le plan."""
    w, h = 96, 54
    out = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", f"{start:.2f}", "-i", str(clip.analysis_path),
         "-t", f"{max(dur, 0.5):.2f}", "-an", "-vf", f"fps=8,scale={w}:{h},format=gray",
         "-f", "rawvideo", "-"], capture_output=True, check=False)
    fr = np.frombuffer(out.stdout, np.uint8)
    k = len(fr) // (w * h)
    if k < 2:
        return 0.5
    fr = fr[: k * w * h].reshape(k, h, w).astype(np.float32)
    motion = np.abs(np.diff(fr, axis=0)).mean(axis=(0, 1))
    light = fr.mean(axis=(0, 1))
    prof = motion / (motion.mean() + 1e-6) + 0.3 * light / (light.mean() + 1e-6)
    prof = np.convolve(prof, np.ones(15) / 15, mode="same")
    # Le cadre 9:16 couvre ~32 % de la largeur d'une image 16:9 : on cherche la fenêtre la plus active.
    win = max(1, int(w * 0.32))
    sc = np.convolve(prof, np.ones(win), mode="valid")
    cx = (int(np.argmax(sc)) + win / 2) / w
    # On ramène doucement vers le centre (évite les cadres collés au bord).
    return float(0.9 * cx + 0.1 * 0.5)


def _crop_filter(clip: Clip, cx: float) -> str:
    vw = clip.hq_width or clip.width
    vh = clip.hq_height or clip.height
    if vw and vh and vh >= vw:  # déjà vertical
        return f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}"
    return (f"crop=ih*9/16:ih:max(0\\,min(iw-ih*9/16\\,{cx:.4f}*iw-ih*9/32)):0,"
            f"scale={W}:{H}")


def _render_shot(shot: Shot, frames: int, dst: Path, fade_out: bool = False) -> None:
    src = str(shot.clip.hq_path or shot.clip.analysis_path)
    vf = _crop_filter(shot.clip, shot.cx) + f",fps={FPS},setsar=1"
    if fade_out:
        vf += f",fade=t=out:st={max(0, frames / FPS - 0.5):.2f}:d=0.5"
    base = ["-ss", f"{shot.start:.3f}", "-i", src, "-map", "0:v:0", "-an", "-vf", vf, "-frames:v", str(frames),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p", str(dst)]
    if sys.platform == "darwin":
        # Décodage matériel (HEVC 4K) sur Mac ; repli logiciel si indisponible.
        r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-hwaccel", "videotoolbox"] + base, check=False)
        if r.returncode == 0 and dst.exists() and dst.stat().st_size > 0:
            return
    subprocess.run(["ffmpeg", "-v", "error", "-y"] + base, check=True)


def build_reel(name: str, bed_src: str, bed_start: float, total: float,
               drop_at: Optional[float], sync_clip: Optional[Clip],
               pool: List[Shot], beats_per_shot: int, out: Path) -> dict:
    """Assemble un Reel. pool = plans candidats, déjà triés du plus calme au plus fort."""
    x = beats.load_audio(bed_src, bed_start, total)
    bpm, phase, conf = beats.beat_grid(x)
    if conf < 0.2:
        bpm, phase = 124.0, 0.0
    period = 60.0 / bpm
    step = period * beats_per_shot
    cuts = list(np.arange(phase, total, step))
    if not cuts or cuts[0] > 0.05:
        cuts = [0.0] + cuts
    cuts = [c for c in cuts if total - c > step * 0.5] + [total]

    slots = list(zip(cuts[:-1], cuts[1:]))
    # Les plans au moment du drop gardent l'image synchronisée avec le son.
    sync_slots = set()
    if drop_at is not None and sync_clip is not None:
        for k, (a, b) in enumerate(slots):
            if a <= drop_at < b or (drop_at <= a < drop_at + step):
                sync_slots.add(k)
    n_free = len(slots) - len(sync_slots)
    if drop_at is not None:
        n_before = sum(1 for k, (a, _) in enumerate(slots) if k not in sync_slots and a < drop_at)
    else:
        n_before = n_free // 3
    free = pool[: n_free]
    before = free[:n_before]                   # montée : plans les moins forts d'abord
    after = list(reversed(free[n_before:]))    # après le drop : les plus forts d'abord
    seq = iter(before + after)

    tmp = Path(tempfile.mkdtemp(prefix="groovecut_"))
    parts = []
    try:
        for k, (a, b) in enumerate(slots):
            f0, f1 = int(round(a * FPS)), int(round(b * FPS))
            frames = max(1, f1 - f0)
            if k in sync_slots:
                shot = Shot(sync_clip, bed_start + a, b - a)
                shot.cx = action_center(sync_clip, shot.start, shot.dur)
            else:
                try:
                    shot = next(seq)
                except StopIteration:
                    shot = pool[k % len(pool)]
            dst = tmp / f"{k:03d}.mp4"
            _render_shot(shot, frames, dst, fade_out=(k == len(slots) - 1))
            parts.append(dst)
        lst = tmp / "liste.txt"
        lst.write_text("".join(f"file '{p}'\n" for p in parts))
        out.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
             "-ss", f"{bed_start:.3f}", "-t", f"{total:.3f}", "-i", bed_src,
             "-map", "0:v", "-map", "1:a:0", "-c:v", "copy",
             "-af", f"afade=t=in:d=0.3,afade=t=out:st={max(0, total - 1.2):.2f}:d=1.2",
             "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
             "-shortest", "-movflags", "+faststart", str(out)], check=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return {"fichier": str(out), "bpm": round(bpm, 1), "plans": len(slots), "duree": round(total, 1)}


def make_reels(clips: List[Clip], scores: Dict[str, Dict[str, np.ndarray]], extracts: List[Extract],
               out_dir: Path, n_variants: int = 3, total: float = 20.0,
               son: Optional[str] = None, son_debut: float = 0.0, log=print) -> List[dict]:
    byname = {c.name: c for c in clips}
    ranked = sorted(extracts, key=lambda e: -e.score)

    # Sons de base : les extraits avec les drops les plus forts (un par variante, rushs différents si possible).
    beds = []
    if son:
        beds = [(son, son_debut, None, None)] * n_variants
    else:
        seen = set()
        cands = sorted(ranked, key=lambda e: -float(scores[e.clip]["drop"][int(e.start / HOP):int(e.end / HOP) + 1].max(initial=0)))
        for e in cands:
            if e.clip in seen and len(cands) > n_variants:
                continue
            c = byname[e.clip]
            if c.audio_channels == 0 or c.duration < total + 1:
                continue
            z = scores[e.clip]["drop"]
            ia, ib = int(e.start / HOP), int(e.end / HOP) + 1
            drop_t = (ia + int(np.argmax(z[ia:ib]))) * HOP
            pre = total * 0.35
            start = min(max(0.0, drop_t - pre), max(0.0, c.duration - total - 0.5))
            beds.append((str(c.hq_path or c.analysis_path), start, drop_t - start, c))
            seen.add(e.clip)
            if len(beds) >= n_variants:
                break
    if not beds:
        raise SystemExit("Aucun rush assez long avec du son pour servir de musique. Utilise --son.")

    styles = [("A_best-of", 4), ("B_energie", 2), ("C_ambiance", 8)]
    results = []
    used = set()
    for v in range(n_variants):
        label, bps = styles[v % len(styles)]
        bed_src, bed_start, drop_at, sync_clip = beds[v % len(beds)]
        # Plans : on évite de réutiliser les mêmes extraits d'une variante à l'autre.
        fresh = [e for e in ranked if (e.clip, e.start) not in used] + [e for e in ranked if (e.clip, e.start) in used]
        pool = []
        step_guess = 60 / 124 * bps
        for e in fresh:
            if sync_clip is not None and e.clip == sync_clip.name and \
                    not (e.end < bed_start or e.start > bed_start + total):
                continue  # ce passage est déjà utilisé comme son + image synchronisée
            st = _best_window(scores[e.clip], e.start, e.end, step_guess)
            s = Shot(byname[e.clip], st, step_guess)
            pool.append((e, s))
            if len(pool) >= int(total / step_guess) + 4:
                break
        for e, _ in pool:
            used.add((e.clip, e.start))
        log(f"  Reel {label} : recadrage des plans…")
        shots = []
        for e, s in pool:
            s.cx = action_center(s.clip, s.start, s.dur)
            shots.append((e.score, s))
        shots = [s for _, s in sorted(shots, key=lambda t: t[0])]  # du plus calme au plus fort
        out = out_dir / f"reel_{label}.mp4"
        log(f"  Reel {label} : montage ({'son fourni' if son else 'musique de l event'})…")
        info = build_reel(label, bed_src, bed_start, total, drop_at, sync_clip, shots, bps, out)
        log(f"  -> {out.name} : {info['plans']} plans, {info['bpm']} BPM, {info['duree']} s")
        results.append(info)
    return results

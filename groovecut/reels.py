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
    mode: str = "serre"  # 'serre' (9:16) ou 'large' (carré sur fond flouté)


def _best_window(z: Dict[str, np.ndarray], a: float, b: float, d: float) -> float:
    """Début du meilleur passage de durée d dans [a, b] (selon le score)."""
    tot = z["total"]
    ia, ib, n = int(a / HOP), int(b / HOP), max(1, int(d / HOP))
    if ib - ia <= n:
        return max(0.0, min(a, (b - d)))
    c = np.convolve(tot[ia:ib], np.ones(n) / n, mode="valid")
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


def _crop_filter(clip: Clip, mode: str, cx: float) -> str:
    vw = clip.hq_width or clip.width
    vh = clip.hq_height or clip.height
    if vw and vh and vh >= vw:  # déjà vertical
        return f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}"
    if mode == "large":
        # Cadre carré (garde 56 % de la largeur) posé sur la même image floutée en fond.
        x = f"max(0\\,min(iw-ih\\,{cx:.4f}*iw-ih/2))"
        return (f"split[a][b];[a]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,"
                f"boxblur=12:2,eq=brightness=-0.08,scale={W}:{H}[bg];"
                f"[b]crop=ih:ih:{x}:0,scale={W}:{W}:flags=lanczos[fg];[bg][fg]overlay=0:({H}-{W})/2")
    return (f"crop=ih*9/16:ih:max(0\\,min(iw-ih*9/16\\,{cx:.4f}*iw-ih*9/32)):0,"
            f"scale={W}:{H}:flags=lanczos")


def _render_shot(shot: Shot, frames: int, dst: Path, fade_out: bool = False) -> None:
    src = str(shot.clip.hq_path or shot.clip.analysis_path)
    vf = _crop_filter(shot.clip, shot.mode, shot.cx) + f",fps={FPS},setsar=1"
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


def build_reel(name: str, bed_src: str, bed_start: float, total: float,
               drop_at: Optional[float], sync_clip: Optional[Clip],
               pool: List[Shot], beats_per_shot: int, out: Path, slowmo: Optional[Shot] = None) -> dict:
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
    # Ralenti : un plan long (>= 3 s) juste après le drop.
    slow_slot = None
    if slowmo is not None and len(slots) > 3:
        if sync_slots:
            k0 = max(sync_slots) + 1
        elif drop_at is not None:
            k0 = next((k for k, (a, b) in enumerate(slots) if a <= drop_at < b), len(slots) // 2) + 1
        else:
            k0 = len(slots) // 2
        if k0 < len(slots) - 1:
            k1 = k0
            while k1 < len(slots) - 2 and slots[k1][1] - slots[k0][0] < 3.0:
                k1 += 1
            merged = (slots[k0][0], slots[k1][1])
            slots = slots[:k0] + [merged] + slots[k1 + 1:]
            slow_slot = k0
    n_free = len(slots) - len(sync_slots) - (1 if slow_slot is not None else 0)
    if drop_at is not None:
        n_before = sum(1 for k, (a, _) in enumerate(slots) if k not in sync_slots and k != slow_slot and a < drop_at)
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
            if k == slow_slot:
                shot = slowmo
            elif k in sync_slots:
                shot = Shot(sync_clip, bed_start + a, b - a)
                shot.mode, shot.cx = framing(sync_clip, shot.start, shot.dur)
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
               son=None, son_debut: Optional[float] = None, log=print) -> List[dict]:
    """son : None (musique de l'event), un chemin, ou une liste de chemins (un par Reel, en boucle)."""
    sons = [son] if isinstance(son, str) else list(son or [])
    byname = {c.name: c for c in clips}
    ranked = sorted(extracts, key=lambda e: -e.score)
    if out_dir.exists():
        for old in out_dir.glob("reel_*.mp4"):
            old.unlink()

    # Sons de base : les extraits avec les drops les plus forts (un par variante, rushs différents si possible).
    beds = []
    if sons:
        for v in range(n_variants):
            path = sons[v % len(sons)]
            if son_debut is not None:
                beds.append((path, son_debut, None, None))
                continue
            drops = track_drops(path, total, n=max(1, n_variants))
            st, at = drops[(v // len(sons)) % len(drops)]
            log(f"  Son {Path(path).name} : drop à {st + (at or 0):.0f} s" if at is not None
                else f"  Son {Path(path).name} : pas de drop net, passage le plus intense")
            beds.append((path, st, at, None))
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
    slows = [c for c in clips if c.slowmo]
    if slows:
        log(f"  {len(slows)} ralenti(s) trouvé(s), placé(s) après le drop.")
    for v in range(n_variants):
        label, bps = styles[v % len(styles)]
        bed_src, bed_start, drop_at, sync_clip = beds[v % len(beds)]
        # Plans : on évite de réutiliser les mêmes extraits d'une variante à l'autre.
        fresh = [e for e in ranked if (e.clip, e.start) not in used] + [e for e in ranked if (e.clip, e.start) in used]
        pool = []
        step_guess = 60 / 124 * bps
        for e in fresh:
            if byname[e.clip].slowmo:
                continue  # les ralentis ont leur place dédiée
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
            s.mode, s.cx = framing(s.clip, s.start, s.dur)
            shots.append((e.score, s))
        shots = [s for _, s in sorted(shots, key=lambda t: t[0])]  # du plus calme au plus fort
        slow = None
        if slows:
            sc = slows[v % len(slows)]
            d = 4.0
            st = _best_window(scores[sc.name], 0.5, max(0.5, sc.duration - 0.5), d) if sc.name in scores else 0.5
            slow = Shot(sc, st, d)
            slow.mode, slow.cx = framing(sc, st, d)
        out = out_dir / f"reel_{label}.mp4"
        source = Path(bed_src).name if sons else "musique de l'event"
        log(f"  Reel {label} : montage ({source})…")
        info = build_reel(label, bed_src, bed_start, total, drop_at, sync_clip, shots, bps, out, slowmo=slow)
        log(f"  -> {out.name} : {info['plans']} plans, {info['bpm']} BPM, {info['duree']} s")
        results.append(info)
    return results

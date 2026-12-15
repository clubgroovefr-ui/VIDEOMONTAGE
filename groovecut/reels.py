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
                 fmt: str = "9:16") -> None:
    size = FORMATS.get(fmt, FORMATS["9:16"])
    if apercu:
        src = str(shot.clip.analysis_path)
        vf = _crop_filter(shot.clip, shot.mode, shot.cx, *size["apercu"])
        enc = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "30"]
    else:
        src = str(shot.clip.hq_path or shot.clip.analysis_path)
        vf = _crop_filter(shot.clip, shot.mode, shot.cx, *size["hd"])
        enc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "19"]
    vf += f",fps={FPS},setsar=1"
    if fade_out:
        vf += f",fade=t=out:st={max(0, frames / FPS - 0.5):.2f}:d=0.5"
    # Ne pas dépasser la fin du rush (sinon le plan serait plus court que sa case).
    start = max(0.0, min(shot.start, (shot.clip.duration or 1e9) - frames / FPS - 0.15))
    base = ["-ss", f"{start:.3f}", "-i", src, "-map", "0:v:0", "-an", "-vf", vf, "-frames:v", str(frames)] + \
        enc + ["-pix_fmt", "yuv420p", str(dst)]
    if sys.platform == "darwin" and not apercu:
        # Décodage matériel (HEVC) sur Mac ; repli logiciel si indisponible.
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


def _slots(total, bpm, phase, bps, drops, has_sync, n_slow) -> list:
    """Découpe une partie en cases calées sur les temps : [(debut, fin, type)] avec type libre/sync/ralenti.

    drops : positions des drops dans la partie (le 1er peut garder l'image synchro) ; n_slow ralentis,
    placés chacun juste après un drop.
    """
    drops = [d for d in (drops or []) if d is not None]
    step = 60.0 / bpm * bps
    cuts = list(np.arange(phase, total, step))
    if not cuts or cuts[0] > 0.05:
        cuts = [0.0] + cuts
    cuts = [float(c) for c in cuts if total - c > step * 0.5] + [float(total)]
    if len(cuts) > 2 and cuts[1] - cuts[0] < step * 0.4:
        del cuts[1]  # pas de micro-plan au tout début
    slots = [[a, b, "libre"] for a, b in zip(cuts[:-1], cuts[1:])]
    if drops and has_sync:
        d0 = drops[0]
        for s in slots:
            if s[0] <= d0 < s[1] or (d0 <= s[0] < d0 + step):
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


def _chevauche(clip: str, a: float, b: float, moments: list, marge: float = 1.0) -> bool:
    return any(m["clip"] == clip and a < m["start"] + m["dur"] + marge and b > m["start"] - marge for m in moments)


def plan_reel(clips: List[Clip], scores, extracts: List[Extract], total: float = 20.0, style: str = "A",
              variante: int = 0, son=None, son_debut: Optional[float] = None, log=print,
              fmt: str = "9:16", favoris: Optional[list] = None, utilises: Optional[list] = None) -> dict:
    """Prépare un Reel sans le rendre : musique, cases, plan choisi pour chaque case, plans de réserve.

    Format court (<= 30 s) : un passage, un drop. Format long : plusieurs parties dans l'ordre de la soirée,
    chacune autour de son drop (son de l'event), ou un long passage du morceau choisi avec tous ses drops.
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
    if sons:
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
    slows = [c for c in clips if c.slowmo]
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
        for a, b, t in _slots(sec["dur"], bpm, phase, bps, sec["drops"], sec["sync"] is not None, ns):
            all_slots.append({"a": t0 + a, "b": t0 + b, "type": t, "sec": i, "rel": a})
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
    pool = []
    for f in favoris:  # tes favoris passent en premier (sauf s'ils sont déjà dans un Reel validé)
        if not _chevauche(f["clip"], f["start"], f["start"] + f.get("dur", step), utilises):
            pool.append((99.0, Shot(byname[f["clip"]], float(f["start"]), step)))
    if pool:
        log(f"  {len(pool)} moment(s) favori(s) utilisé(s) en priorité.")
    for e in cands:  # format long : un extrait assez long donne deux plans différents
        if favoris and _chevauche(e.clip, e.start, e.end, favoris, marge=0.0):
            continue  # déjà pris comme favori
        k = 2 if (total > LONG and e.end - e.start >= 2.5 * step) else 1
        for j in range(k):
            a = e.start + j * (e.end - e.start) / k
            st = _best_window(scores[e.clip], a, a + (e.end - e.start) / k, step)
            pool.append((e.score, Shot(byname[e.clip], st, step)))
        if len(pool) >= n_free + 12:
            break
    used, reserve = pool[:n_free], pool[n_free:]
    log(f"  Reel {nom} : recadrage de {len(used)} plans…")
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
    seqs = []
    for i, g in enumerate(groups):
        g = sorted(g, key=lambda t: t[0])  # du plus calme au plus fort
        d0 = sections[i]["drops"][0] if sections[i]["drops"] else None
        n_before = (sum(1 for s in all_slots if s["sec"] == i and s["type"] == "libre" and s["rel"] < d0)
                    if d0 is not None else len(g) // 3)
        seqs.append(iter(g[:n_before] + list(reversed(g[n_before:]))))

    out, slow_k = [], variante
    for s in all_slots:
        i, a, b, t = s["sec"], s["a"], s["b"], s["type"]
        sec = sections[i]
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
            try:
                sc_, sh = next(seqs[i])
            except StopIteration:
                sc_, sh = used[len(out) % len(used)]
            d = _shot_dict(sh, sc_)
        d.update(a=round(a, 3), b=round(b, 3), type=t, partie=i)
        out.append(d)
    first = sections[0]
    return {
        "version": 2, "format": fmt, "style": style, "nom": nom, "label": label, "bps": bps, "duree": total, "variante": variante,
        "son": {"src": first["src"], "start": first["start"],
                "drop_at": first["drops"][0] if first["drops"] else None, "externe": bool(sons)},
        "sections": [{k: v for k, v in sec.items()} for sec in sections],
        "bpm": first["bpm"], "phase": first["phase"], "plans": out,
        "reserve": [_shot_dict(sh, sc, framed=False) for sc, sh in reserve], "exclus": [],
    }


def edit_plan(plan: dict, byname: Dict[str, Clip], k: int, action: str) -> dict:
    """Modifie une case : 'changer' (plan suivant de la réserve), 'retirer' (idem, sans le remettre), 'cadrage'."""
    p = plan["plans"][k]
    if action == "cadrage":
        if p.get("mode") != "plein":
            p["mode"] = "large" if p.get("mode") == "serre" else "serre"
        return plan
    if action not in ("changer", "retirer"):
        raise ValueError(action)
    res = [r for r in plan["reserve"] if (r["clip"], r["start"]) not in {(e["clip"], e["start"]) for e in plan["exclus"]}]
    if not res:
        raise SystemExit("Plus de plan de rechange pour ce Reel : demande une autre proposition.")
    new = res.pop(0)
    plan["reserve"] = res
    old = {key: p[key] for key in ("clip", "start", "dur", "score") if key in p}
    if p["type"] != "sync":  # le plan synchro est lié au son, on ne le remet pas en réserve
        (plan["exclus"] if action == "retirer" else plan["reserve"]).append(old)
    s = _shot(new, byname)
    s.dur = max(s.dur, p["b"] - p["a"])
    if plan.get("format") == "16:9":
        s.mode, s.cx = "plein", 0.5
    else:
        s.mode, s.cx = framing(s.clip, s.start, s.dur)
    p.update(_shot_dict(s, new.get("score", 0.0)))
    p["type"] = "libre"
    return plan


def vignettes(plan: dict, byname: Dict[str, Clip], folder: Path) -> dict:
    """Une image 9:16 par case, avec le cadrage choisi (depuis le proxy)."""
    import hashlib
    folder.mkdir(parents=True, exist_ok=True)
    keep = set()
    for p in plan["plans"]:
        key = f"{p['clip']}|{p['start']}|{p.get('mode')}|{p.get('cx')}"
        name = hashlib.md5(key.encode()).hexdigest()[:12] + ".jpg"
        dst = folder / name
        if not dst.exists():
            c = byname[p["clip"]]
            t = p["start"] + min(p["dur"], p["b"] - p["a"]) / 2
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", str(c.analysis_path),
                            "-map", "0:v:0", "-frames:v", "1", "-vf", _crop_filter(
                                c, p.get("mode", "serre"), p.get("cx", 0.5),
                                *FORMATS.get(plan.get("format", "9:16"), FORMATS["9:16"])["vignette"]),
                            "-q:v", "4", str(dst)], check=False)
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
            _render_shot(_shot(p, byname), frames, dst, fade_out=(k == n - 1), apercu=apercu,
                         fmt=plan.get("format", "9:16"))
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

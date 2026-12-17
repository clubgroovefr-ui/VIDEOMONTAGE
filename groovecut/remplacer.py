"""Remplacer un plan du storyboard et trier les moments avant le montage.

- index : les scores de tous les rushs de l'event (pour ne pas refaire l'analyse à chaque clic) ;
- candidats : les extraits classés selon leur compatibilité avec une case (énergie du son ↔ intensité de l'image) ;
- bande : une image par seconde d'un rush, pour aller chercher le moment qu'on a en tête ;
- remplacer : met un moment choisi dans une case, recoupé sur la case (drop, break, geste sur le temps).
"""
from __future__ import annotations

import re

import json
import subprocess
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np

from . import reels
from .analyze import HOP

KEYS = ("total", "mouvement", "lumiere", "couleur")


def _ralenti(c: dict) -> bool:
    return float((c.get("extra") or {}).get("ralenti", 0) or 0) > 0


def nom_rush(clip: str) -> str:
    """DJI_20261122001017_0355_D -> 0355 (le numéro affiché par le Pocket)."""
    m = re.search(r"_(\d{4})_[A-Z](?:_|$)", Path(clip).stem)  # aussi avec un suffixe de caméra (_CAMB)
    if m:
        return m.group(1)
    parts = Path(clip).stem.split("_")
    return parts[-2] if len(parts) >= 3 and parts[-1] in ("D", "S") else Path(clip).stem[-4:]


# ---------- index de l'event ----------
def ecrire_index(gc: Path, clips: dict, scores, extracts) -> None:
    d = gc / "index"
    d.mkdir(parents=True, exist_ok=True)
    arrs = {f"{c}|{k}": np.asarray(scores[c][k], np.float32) for c in scores for k in KEYS if k in scores[c]}
    np.savez(str(d / "scores.npz"), **arrs)
    moments = [{"clip": e.clip, "start": round(e.start, 2), "end": round(e.end, 2), "score": round(e.score, 3),
                "raisons": list(e.raisons)} for e in extracts]
    tmp = d / "index.tmp"
    tmp.write_text(json.dumps({"clips": clips, "moments": moments}, ensure_ascii=False), encoding="utf-8")
    tmp.replace(d / "index.json")


def lire_index(gc: Path):
    d = gc / "index"
    if not (d / "index.json").exists():
        raise SystemExit("Index de l'event absent : prépare d'abord un montage.")
    info = json.loads((d / "index.json").read_text(encoding="utf-8"))
    z: Dict[str, Dict[str, np.ndarray]] = {}
    with np.load(str(d / "scores.npz")) as f:
        for key in f.files:
            c, k = key.rsplit("|", 1)
            z.setdefault(c, {})[k] = f[key]
    return info, z


# ---------- intensité et compatibilité ----------
def _signal(zc: dict) -> np.ndarray:
    return zc["mouvement"] + 0.6 * zc["lumiere"] + 0.3 * zc["couleur"]


def _fenetres(sig: np.ndarray, d: float) -> np.ndarray:
    n = max(1, int(round(d / HOP)))
    if len(sig) <= n:
        return np.array([float(np.mean(sig))]) if len(sig) else np.array([0.0])
    return np.convolve(sig, np.ones(n) / n, mode="valid")


class Reference:
    """Distribution de l'intensité et de la qualité des passages de durée d sur tout l'event."""

    def __init__(self, z: dict, d: float):
        ii, tt = [], []
        for zc in z.values():
            if not all(k in zc for k in KEYS):
                continue
            ii.append(_fenetres(_signal(zc), d)[::4])
            tt.append(_fenetres(zc["total"], d)[::4])
        self.i = np.sort(np.concatenate(ii)) if ii else np.array([0.0])
        self.t = np.sort(np.concatenate(tt)) if tt else np.array([0.0])

    def pi(self, v):
        return np.searchsorted(self.i, v) / max(1, len(self.i))

    def pt(self, v):
        return np.searchsorted(self.t, v) / max(1, len(self.t))


def energie_case(plan: dict, k: int) -> float:
    """Place de l'énergie musicale de la case parmi toutes les cases du Reel (0 = la plus calme, 1 = la plus forte)."""
    es = [p.get("energie") for p in plan["plans"]]
    e = es[k]
    if e is None:
        return 0.5
    ref = sorted(x for x in es if x is not None)
    if len(ref) < 2:
        return 0.5
    return sum(1 for x in ref if x < e) / (len(ref) - 1)


def fenetre(zc: dict, a: float, b: float, d: float, pe: float, ref: Reference) -> tuple:
    """Meilleur début dans [a, b] pour une case d'énergie pe : intensité qui colle à la musique, puis qualité.

    Retourne (debut, compatibilite 0..1, intensite relative 0..1).
    """
    ia = max(0, int(a / HOP))
    n = max(1, int(round(d / HOP)))
    ib = max(ia + 1, int(b / HOP))
    sig, tot = _signal(zc)[ia:ib], zc["total"][ia:ib]
    if len(sig) <= n:
        i_, t_ = float(np.mean(sig)) if len(sig) else 0.0, float(np.mean(tot)) if len(tot) else 0.0
        pi = float(ref.pi(i_))
        return max(0.0, a), 1 - abs(pi - pe), pi
    wi, wt = _fenetres(sig, d), _fenetres(tot, d)
    pi, pt = ref.pi(wi), ref.pt(wt)
    sc = -np.abs(pi - pe) + 0.25 * pt
    j = int(np.argmax(sc))
    return (ia + j) * HOP, float(1 - abs(pi[j] - pe)), float(pi[j])


def _occupe(plan: dict, k: int, exclus: list) -> list:
    occ = [{"clip": p["clip"], "start": p["start"], "dur": p["dur"]} for j, p in enumerate(plan["plans"]) if j != k]
    for s in plan.get("sections") or []:
        if s.get("sync"):
            occ.append({"clip": s["sync"], "start": s["start"], "dur": s["dur"]})
    return occ + [{"clip": m["clip"], "start": m["start"], "dur": m.get("dur", m.get("end", m["start"]) - m["start"])}
                  for m in exclus]


def _etiquette(pi: float) -> str:
    return "énergique" if pi >= 0.66 else ("calme" if pi < 0.33 else "moyen")


def strip(src: str, st: float, d: float, dst: Path, w: int = 128) -> None:
    """4 images du passage côte à côte (pour l'aperçu au survol)."""
    if dst.exists():
        return
    d = max(0.5, d)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{st:.2f}", "-t", f"{d:.2f}", "-i", src, "-map", "0:v:0",
                    "-vf", f"fps={4 / d:.4f},scale={w}:-2,tile=4x1", "-frames:v", "1", "-q:v", "5", str(dst)],
                   check=False)


def candidats(plan: dict, info: dict, z: dict, k: int, folder: Optional[Path], n: int = 8, exclus: Optional[list] = None,
              tous: bool = False) -> list:
    """Extraits de remplacement pour la case k, du plus compatible au moins compatible.

    tous=True : tous les moments de l'event (déjà utilisés compris, marqués « deja »), sans images
    (l'app les demande une par une à l'affichage).
    """
    p = plan["plans"][k]
    ralenti = p["type"] == "ralenti"
    d = float(p["dur"]) if ralenti else float(p["b"] - p["a"])
    pe = energie_case(plan, k)
    ref = Reference(z, d)
    occ = _occupe(plan, k, exclus or [])
    clips = info["clips"]
    if ralenti:
        src = [{"clip": c, "start": 0.3, "end": max(0.4, (v.get("duration") or 0) - 0.3), "score": 0.0, "raisons": ["ralenti"]}
               for c, v in clips.items() if _ralenti(v)]
        # un ralenti long donne plusieurs passages
        src = [dict(m, start=m["start"] + j * (d + 1), end=min(m["end"], m["start"] + (j + 1) * (d + 1) + 2))
               for m in src for j in range(max(1, int((m["end"] - m["start"]) // (d + 1))))]
    else:
        src = [m for m in info["moments"] if not _ralenti(clips.get(m["clip"], {}))]
    out = []
    for m in src:
        zc = z.get(m["clip"])
        if not zc or m["clip"] not in clips:
            continue
        st, compat, pi = fenetre(zc, m["start"], max(m["end"], m["start"] + d), d, pe, ref)
        deja = reels._chevauche(m["clip"], st, st + d, occ, marge=0.5)
        if deja and not tous:
            continue
        qual = float(ref.pt(float(np.mean(zc["total"][int(st / HOP):int((st + d) / HOP) + 1]))))
        out.append({"clip": m["clip"], "start": round(st, 2), "dur": round(d, 2), "compat": round(compat, 3),
                    "qualite": round(qual, 3), "rang": 0.7 * compat + 0.3 * qual, "intensite": _etiquette(pi),
                    "raisons": (["ralenti"] if ralenti else m.get("raisons", []))[:2], "deja": deja})
    out.sort(key=lambda c: -c["rang"])
    keep, seen = [], []
    for c in out:
        if reels._chevauche(c["clip"], c["start"], c["start"] + c["dur"], seen, marge=0.5):
            continue
        seen.append(c)
        keep.append(c)
        if len(keep) >= n and not tous:
            break
    ordre = {c: i for i, (c, _) in enumerate(sorted(clips.items(), key=lambda kv: (kv[1].get("creation_time") or "", kv[0])))}
    for c in keep:
        v = clips[c["clip"]]
        c["rush"] = nom_rush(c["clip"])
        c["camera"] = v.get("camera") or ""
        c["heure"] = (v.get("creation_time") or "")[11:16]
        c["ordre"] = ordre.get(c["clip"], 0)
    if folder is None:
        return keep
    folder.mkdir(parents=True, exist_ok=True)
    for c in keep:
        dst = folder / f"{Path(c['clip']).stem}_{int(c['start'] * 10)}_{int(c['dur'] * 10)}.jpg"
        strip(clips[c["clip"]]["analysis_path"], c["start"], c["dur"], dst)
        c["strip"] = str(dst)
        c["rush"] = nom_rush(c["clip"])
    return keep


def bande(info: dict, z: dict, clip: str, folder: Path, plan: Optional[dict] = None, exclus: Optional[list] = None) -> dict:
    """Une image par seconde (images clés du proxy, rapide) + l'intensité seconde par seconde."""
    c = info["clips"][clip]
    src = c["analysis_path"]
    d = folder / Path(clip).stem
    done = d / "temps.json"
    if not done.exists():
        d.mkdir(parents=True, exist_ok=True)
        for f in d.glob("*.jpg"):
            f.unlink()
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-skip_frame", "nokey", "-i", src, "-map", "0:v:0",
                        "-vf", "scale=160:-2", "-fps_mode", "passthrough", "-q:v", "6", str(d / "%05d.jpg")], check=False)
        imgs = sorted(d.glob("*.jpg"))
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-skip_frame", "nokey",
                            "-show_entries", "frame=pts_time,best_effort_timestamp_time", "-of", "csv=p=0", src],
                           capture_output=True, text=True)
        ts = []
        for line in r.stdout.splitlines():
            vals = [v for v in line.split(",") if v not in ("", "N/A")]
            if vals:
                try:
                    ts.append(float(vals[0]))
                except ValueError:
                    pass
        if len(ts) != len(imgs):
            dur = c.get("duration") or len(imgs)
            ts = [i * dur / max(1, len(imgs)) for i in range(len(imgs))]
        # trop d'images (images clés serrées) : on en garde environ une par seconde
        keep, last = [], -9.0
        for t, f in zip(ts, imgs):
            if t - last >= 0.9:
                keep.append((round(t, 2), f.name))
                last = t
            else:
                f.unlink()
        done.write_text(json.dumps(keep), encoding="utf-8")
    frames = json.loads(done.read_text(encoding="utf-8"))
    zc = z.get(clip)
    inten = []
    if zc and all(k in zc for k in KEYS):
        ref = Reference(z, 1.0)
        sig = _signal(zc)
        for t, _ in frames:
            a = int(t / HOP)
            inten.append(round(float(ref.pi(float(np.mean(sig[a:a + int(1 / HOP)] if a < len(sig) else [0])))), 2))
    marques = []
    for m in info["moments"]:
        if m["clip"] == clip:
            marques.append({"a": m["start"], "b": m["end"], "t": "moment"})
    for m in exclus or []:
        if m["clip"] == clip:
            marques.append({"a": m["start"], "b": m["start"] + m.get("dur", 2), "t": "deja"})
    if plan:
        for j, p in enumerate(plan["plans"]):
            if p["clip"] == clip:
                marques.append({"a": p["start"], "b": p["start"] + p["b"] - p["a"], "t": "plan", "case": j})
    return {"clip": clip, "duree": c.get("duration"), "images": [{"t": t, "img": str(d / name)} for t, name in frames],
            "intensite": inten, "marques": marques}


def remplacer(plan: dict, byname: dict, z: dict, k: int, clip: str, t: float, libre: bool = False) -> dict:
    """Met le moment (clip, t) dans la case k, recoupé sur la case.

    t est l'instant visé (le début d'un extrait proposé, ou la seconde cliquée dans la bande) :
    on cherche à ±1,5 s autour la fenêtre qui colle à l'énergie de la case, puis on cale le geste sur les temps.
    """
    p = plan["plans"][k]
    c = byname[clip]
    ralenti = bool(c.slowmo)
    d = max(4.0, float(p["b"] - p["a"])) if ralenti else float(p["b"] - p["a"])
    dur_clip = c.duration or (t + d + 2)
    st = max(0.0, min(t, dur_clip - d - 0.1))
    zc = z.get(clip)
    if zc and all(k_ in zc for k_ in KEYS) and not libre:
        pe = energie_case(plan, k)
        st, _, _ = fenetre(zc, max(0.0, t - 1.5), min(dur_clip, t + 1.5 + d), d, pe, Reference(z, d))
    s = reels.Shot(c, st, d)
    if not ralenti and not libre:
        s.start = reels.caler_geste(c, s.start, d, p.get("temps") or [0.0])
    if plan.get("format") == "16:9":
        s.mode, s.cx = "plein", 0.5
    else:
        s.mode, s.cx = reels.framing(c, s.start, s.dur)
    old = {key: p[key] for key in ("clip", "start", "dur", "score") if key in p}
    if p["type"] != "sync" and p.get("clip"):
        plan["reserve"].insert(0, old)
    for key in ("photo", "photo_jpg", "photo_event", "forme", "orient", "nom", "sous", "pid"):
        p.pop(key, None)
    p.update(reels._shot_dict(s, p.get("score", 0.0)))
    p.pop("stats", None)
    p["type"] = "ralenti" if ralenti else "libre"
    return plan


# ---------- tri avant montage ----------
def tri(info: dict, z: dict, folder: Path, n: int = 40) -> list:
    """Les meilleurs moments de l'event (un par extrait), avec 4 images pour le survol."""
    clips = info["clips"]
    out = []
    ms = sorted((m for m in info["moments"] if not _ralenti(clips.get(m["clip"], {}))), key=lambda m: -m["score"])[:n]
    ms.sort(key=lambda m: (clips.get(m["clip"], {}).get("creation_time") or 0, m["clip"], m["start"]))
    folder.mkdir(parents=True, exist_ok=True)
    for m in ms:
        if m["clip"] not in clips or _ralenti(clips[m["clip"]]):
            continue  # les ralentis ont leur case à part
        d = m["end"] - m["start"]
        dst = folder / f"{Path(m['clip']).stem}_{int(m['start'] * 10)}.jpg"
        strip(clips[m["clip"]]["analysis_path"], m["start"], d, dst)
        zc = z.get(m["clip"])
        best = m["start"]
        if zc:
            best = reels._best_window(zc, m["start"], m["end"], min(2.0, d))
        out.append(dict(m, strip=str(dst), rush=nom_rush(m["clip"]), coeur=round(best, 2)))
    return out

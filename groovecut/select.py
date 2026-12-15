"""Score « moment fort » et choix des meilleurs extraits."""
from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Dict, List

import numpy as np

from .analyze import HOP
from .probe import Clip

# Poids des signaux dans le score (modifiables via --poids dans la CLI).
DEFAULT_WEIGHTS = {
    "mouvement": 1.0,
    "drop": 1.2,
    "energie": 0.6,
    "lumiere": 0.7,
    "couleur": 0.4,
}

LABELS = {
    "mouvement": "foule / mouvement",
    "drop": "drop",
    "energie": "son fort",
    "lumiere": "jeux de lumière",
    "couleur": "lumières colorées",
}


@dataclass
class Extract:
    clip: str
    start: float
    end: float
    score: float
    raisons: List[str]
    source: str
    hq: str

    def to_dict(self) -> dict:
        d = asdict(self)
        d["duree"] = round(self.end - self.start, 2)
        return d


def _robust_z(v: np.ndarray, ref: np.ndarray) -> np.ndarray:
    med = np.median(ref)
    mad = np.median(np.abs(ref - med)) * 1.4826
    mad = max(float(mad), 0.5 * float(np.std(ref)), 1e-6)
    return np.clip((v - med) / mad, -4, 4)


def _smooth(v: np.ndarray, width: int) -> np.ndarray:
    if width <= 1 or len(v) < width:
        return v
    k = np.ones(width, np.float32) / width
    return np.convolve(v, k, mode="same")


def _drop_signal(bass: np.ndarray) -> np.ndarray:
    """Saut des basses par rapport aux 4 s précédentes (le « drop »)."""
    w = int(4 / HOP)
    c = np.cumsum(np.concatenate([[0.0], bass]))
    idx = np.arange(len(bass))
    lo = np.maximum(0, idx - w)
    prev_mean = np.where(idx > 0, (c[idx] - c[lo]) / np.maximum(1, idx - lo), bass)
    jump = np.maximum(0, bass - prev_mean)
    # Le drop « porte » le moment pendant ~2 s après le saut.
    return _hold(jump, int(2 / HOP))


def _hold(v: np.ndarray, width: int) -> np.ndarray:
    out = v.copy()
    for s in range(1, width):
        out[s:] = np.maximum(out[s:], v[:-s] * (1 - s / width))
    return out


def score_event(clips: List[Clip], feats: Dict[str, Dict[str, np.ndarray]],
                weights: Dict[str, float] = None) -> Dict[str, Dict[str, np.ndarray]]:
    """Calcule pour chaque clip une courbe de score, normalisée sur tout l'event."""
    weights = weights or DEFAULT_WEIGHTS
    sig: Dict[str, Dict[str, np.ndarray]] = {}
    for c in clips:
        f = feats[c.name]
        sig[c.name] = {
            "mouvement": f["mouvement"],
            "drop": _drop_signal(f["basses"]),
            "energie": f["energie"],
            "lumiere": _smooth(f["lumiere"], int(1 / HOP)),
            "couleur": f["couleur"],
            "nettete": f["nettete"],
            "luminosite": f["luminosite"],
        }
    keys = list(weights) + ["nettete"]
    ref = {k: np.concatenate([sig[c.name][k] for c in clips]) for k in keys}
    result = {}
    for c in clips:
        s = sig[c.name]
        z = {k: _robust_z(s[k], ref[k]) for k in keys}
        total = sum(weights[k] * z[k] for k in weights)
        # Pénalités : flou, trop sombre, mouvement extrême (panoramique brusque).
        total = total - 1.5 * np.clip(-z["nettete"] - 1, 0, None)
        total = total - 2.0 * (s["luminosite"] < 18)
        total = total - 1.5 * np.clip(z["mouvement"] - 3.5, 0, None)
        # Début et fin de rush (manipulation caméra) écartés.
        edge = int(1.0 / HOP)
        total[:edge] -= 3
        total[-edge:] -= 3
        z["total"] = total.astype(np.float32)
        result[c.name] = z
    return result


def _bounds(z: Dict[str, np.ndarray], i: int, lmin: int, lmax: int) -> tuple:
    """Découpe d'un extrait autour du pic i (indices en pas de HOP).

    1. On étend à gauche/droite tant que le moment reste fort.
    2. S'il y a un drop tout près, on démarre ~2,5 s avant (la montée) et on garde
       au moins 4 s après le drop.
    3. On coupe à la fin du mouvement : au creux de mouvement le plus proche après la fin.
    """
    n = len(z["total"])
    s1 = _smooth(z["total"], int(1 / HOP))
    thr = max(0.0, 0.4 * float(s1[i]))
    a = b = i
    while a > 0 and s1[a - 1] > thr and (b - a) < lmax:
        a -= 1
    while b < n - 1 and s1[b + 1] > thr and (b - a) < lmax:
        b += 1

    # Drop : on cale le début sur la montée.
    lo, hi = max(0, i - int(4 / HOP)), min(n, i + int(2 / HOP))
    anchored = False
    if hi > lo:
        j = lo + int(np.argmax(z["drop"][lo:hi]))
        if z["drop"][j] > 1.5:
            a = max(0, j - int(2.5 / HOP))
            b = max(b, min(n - 1, j + int(4 / HOP)))
            anchored = True

    # Fin du mouvement : on cherche un creux de mouvement dans les 3 s qui suivent.
    m = _smooth(z["mouvement"], int(0.5 / HOP))
    look = min(n - 1, b + int(3 / HOP), a + lmax)
    if look > b:
        b = b + int(np.argmin(m[b:look + 1]))

    # Durées min / max.
    if b - a < lmin:
        extra = lmin - (b - a)
        if anchored:
            b = min(n - 1, b + extra)
        else:
            a = max(0, a - extra // 2)
            b = min(n - 1, a + lmin)
        a = max(0, b - max(lmin, b - a))
    if b - a > lmax:
        if anchored:
            b = a + lmax
        else:
            a = max(a, i - lmax // 2)
            b = a + lmax
    return a, min(b, n - 1)


def pick_extracts(clips: List[Clip], scores: Dict[str, Dict[str, np.ndarray]],
                  n: int = 30, min_len: float = 4.0, max_len: float = 12.0, gap: float = 10.0,
                  per_clip: int = 6, weights: Dict[str, float] = None,
                  min_score: float = 0.0) -> List[Extract]:
    """Choisit les N meilleurs moments ; chaque extrait a une durée adaptée (min_len..max_len)."""
    weights = weights or DEFAULT_WEIGHTS
    lmin, lmax = max(1, int(min_len / HOP)), max(1, int(max_len / HOP))
    G = int(gap / HOP)
    candidates = []
    for c in clips:
        tot = scores[c.name]["total"]
        if len(tot) < lmin:
            continue
        candidates.append((c, _smooth(tot, lmin)))
    out: List[Extract] = []
    taken = {c.name: 0 for c, _ in candidates}
    masks = {c.name: np.zeros(len(w), bool) for c, w in candidates}
    used = {c.name: np.zeros(len(w), bool) for c, w in candidates}
    while len(out) < n:
        best = None
        for c, win in candidates:
            if taken[c.name] >= per_clip:
                continue
            w = np.where(masks[c.name], -np.inf, win)
            i = int(np.argmax(w))
            if np.isfinite(w[i]) and (best is None or w[i] > best[2]):
                best = (c, i, float(w[i]))
        if best is None or best[2] < min_score:
            break
        c, i, sc = best
        z = scores[c.name]
        a, b = _bounds(z, i, lmin, lmax)
        # Jamais de chevauchement avec un extrait déjà retenu.
        u = used[c.name]
        while a < i and u[a]:
            a += 1
        while b > i and u[b]:
            b -= 1
        left = np.nonzero(u[a:i])[0]
        if len(left):
            a = a + int(left[-1]) + 1
        right = np.nonzero(u[i:b + 1])[0]
        if len(right):
            b = i + int(right[0]) - 1
        u[a:b + 1] = True
        masks[c.name][max(0, a - G): b + G] = True
        masks[c.name][i] = True
        taken[c.name] += 1
        contrib = {k: float(weights[k] * z[k][a:b + 1].mean()) for k in weights}
        raisons = [LABELS[k] for k, v in sorted(contrib.items(), key=lambda kv: -kv[1]) if v > 0.5][:3]
        out.append(Extract(
            clip=c.name, start=round(a * HOP, 2), end=round((b + 1) * HOP, 2), score=round(sc, 2),
            raisons=raisons or ["ambiance"], source=str(c.analysis_path),
            hq=str(c.hq_path) if c.hq_path else "",
        ))
    return out

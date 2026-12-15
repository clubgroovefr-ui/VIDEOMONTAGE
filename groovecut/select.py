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


def pick_extracts(clips: List[Clip], scores: Dict[str, Dict[str, np.ndarray]],
                  n: int = 30, length: float = 5.0, gap: float = 10.0,
                  per_clip: int = 6, weights: Dict[str, float] = None,
                  min_score: float = 0.0) -> List[Extract]:
    """Choisit les N meilleurs extraits, espacés d'au moins `gap` secondes."""
    weights = weights or DEFAULT_WEIGHTS
    L = max(1, int(length / HOP))
    G = int(gap / HOP)
    candidates = []
    for c in clips:
        tot = scores[c.name]["total"]
        if len(tot) < L:
            continue
        win = _smooth(tot, L)
        candidates.append((c, win))
    out: List[Extract] = []
    taken = {c.name: 0 for c, _ in candidates}
    masks = {c.name: np.zeros(len(w), bool) for c, w in candidates}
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
        a = max(0, i - L // 2)
        b = min(len(masks[c.name]), a + L)
        a = max(0, b - L)
        masks[c.name][max(0, a - G): b + G] = True
        taken[c.name] += 1
        z = scores[c.name]
        contrib = {k: float(weights[k] * z[k][a:b].mean()) for k in weights}
        raisons = [LABELS[k] for k, v in sorted(contrib.items(), key=lambda kv: -kv[1]) if v > 0.5][:3]
        out.append(Extract(
            clip=c.name, start=round(a * HOP, 2), end=round(b * HOP, 2), score=round(sc, 2),
            raisons=raisons or ["ambiance"], source=str(c.analysis_path),
            hq=str(c.hq_path) if c.hq_path else "",
        ))
    return out

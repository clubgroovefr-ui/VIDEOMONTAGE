"""Analyse d'un rush (sur le proxy) : une mesure toutes les 0,25 s.

Signaux mesurés, sans IA, uniquement avec ffmpeg + numpy :
- mouvement   : différence moyenne entre deux images (foule qui saute, bras levés)
- lumiere     : variation de luminosité (stroboscopes, flashs, jeux de lumière)
- couleur     : saturation (lumières de club colorées)
- nettete     : variance du laplacien (flou = pénalité)
- luminosite  : image trop sombre = pénalité
- energie     : volume sonore (dB)
- basses      : énergie des basses ; un saut brutal = un drop
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Dict

import numpy as np

from .probe import Clip

HOP = 0.25           # secondes entre deux mesures
VW, VH = 96, 54      # taille d'analyse de l'image
SR = 11025           # fréquence d'échantillonnage audio d'analyse

FEATURES = ["mouvement", "lumiere", "couleur", "nettete", "luminosite", "energie", "basses"]


def _stream(cmd, chunk):
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        while True:
            buf = proc.stdout.read(chunk)
            if not buf:
                break
            yield buf
    finally:
        proc.stdout.close()
        proc.wait()


def video_features(path: Path, n: int, prog=None, hw: bool = False) -> Dict[str, np.ndarray]:
    fsize = VW * VH * 3
    # gros fichier HQ sans proxy : décodage matériel du Mac (repli automatique sur le logiciel sinon)
    acc = ["-hwaccel", "videotoolbox"] if hw and sys.platform == "darwin" else []
    cmd = ["ffmpeg", "-v", "error", *acc, "-i", str(path), "-an",
           "-vf", f"fps={1 / HOP},scale={VW}:{VH},format=rgb24",
           "-f", "rawvideo", "-"]
    bright, sat, sharp, motion = [], [], [], []
    prev = None
    rest = b""
    last_pct = -1
    for buf in _stream(cmd, fsize * 32):
        buf = rest + buf
        k = len(buf) // fsize
        rest = buf[k * fsize:]
        if k == 0:
            continue
        frames = np.frombuffer(buf[: k * fsize], np.uint8).reshape(k, VH, VW, 3)
        gray = frames.mean(axis=3, dtype=np.float32)
        bright.extend(gray.mean(axis=(1, 2)))
        mx = frames.max(axis=3).astype(np.int16)
        mn = frames.min(axis=3).astype(np.int16)
        sat.extend((mx - mn).mean(axis=(1, 2)))
        lap = (gray[:, 1:-1, 2:] + gray[:, 1:-1, :-2] + gray[:, 2:, 1:-1] + gray[:, :-2, 1:-1]
               - 4 * gray[:, 1:-1, 1:-1])
        sharp.extend(lap.var(axis=(1, 2)))
        seq = gray if prev is None else np.concatenate([prev[None], gray])
        d = np.abs(np.diff(seq, axis=0)).mean(axis=(1, 2))
        if prev is None:
            d = np.concatenate([[0.0], d])
        motion.extend(d)
        prev = gray[-1]
        if prog:
            pct = min(99, int(100 * len(bright) / max(1, n)))
            if pct >= last_pct + 5:
                last_pct = pct
                prog(pct)
    if hw and acc and len(bright) < 0.5 * n:  # le décodage matériel a échoué : on refait en logiciel
        return video_features(path, n, prog, hw=False)
    out = {
        "luminosite": np.asarray(bright, np.float32),
        "couleur": np.asarray(sat, np.float32),
        "nettete": np.asarray(sharp, np.float32),
        "mouvement": np.asarray(motion, np.float32),
    }
    b = out["luminosite"]
    flick = np.abs(np.diff(b, prepend=b[:1] if len(b) else b))
    out["lumiere"] = flick.astype(np.float32)
    return {k: _fit(v, n) for k, v in out.items()}


def audio_features(path: Path, n: int, has_audio: bool) -> Dict[str, np.ndarray]:
    if not has_audio:
        return {"energie": np.zeros(n, np.float32), "basses": np.zeros(n, np.float32)}
    hop = int(SR * HOP)
    cmd = ["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(SR),
           "-f", "f32le", "-"]
    freqs = np.fft.rfftfreq(hop, 1 / SR)
    bass_band = (freqs >= 40) & (freqs <= 150)
    energy, bass = [], []
    rest = np.zeros(0, np.float32)
    window = np.hanning(hop).astype(np.float32)
    for buf in _stream(cmd, hop * 4 * 512):
        x = np.concatenate([rest, np.frombuffer(buf, np.float32)])
        k = len(x) // hop
        rest = x[k * hop:]
        if k == 0:
            continue
        frames = x[: k * hop].reshape(k, hop)
        rms = np.sqrt((frames ** 2).mean(axis=1) + 1e-10)
        energy.extend(20 * np.log10(rms))
        spec = np.abs(np.fft.rfft(frames * window, axis=1))
        bass.extend(10 * np.log10((spec[:, bass_band] ** 2).sum(axis=1) + 1e-10))
    return {"energie": _fit(np.asarray(energy, np.float32), n),
            "basses": _fit(np.asarray(bass, np.float32), n)}


def _fit(v: np.ndarray, n: int) -> np.ndarray:
    if len(v) >= n:
        return v[:n]
    pad = v[-1] if len(v) else 0.0
    return np.concatenate([v, np.full(n - len(v), pad, np.float32)])


def analyze(clip: Clip, cache_dir: Path, prog=None) -> Dict[str, np.ndarray]:
    """Analyse un clip, avec cache (une analyse déjà faite n'est pas refaite)."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    src = clip.analysis_path
    cache = cache_dir / f"{clip.name}.npz"
    meta = cache_dir / f"{clip.name}.json"
    stamp = {"path": str(src), "size": src.stat().st_size, "mtime": src.stat().st_mtime, "hop": HOP}
    if cache.exists() and meta.exists() and json.loads(meta.read_text()) == stamp:
        data = np.load(cache)
        return {k: data[k] for k in data.files}
    n = max(1, int(clip.duration / HOP))
    feats = video_features(src, n, prog, hw=not clip.is_proxy and (clip.width or 0) * (clip.height or 0) > 2_100_000)
    feats.update(audio_features(src, n, clip.audio_channels > 0))
    np.savez_compressed(cache, **feats)
    meta.write_text(json.dumps(stamp))
    return feats

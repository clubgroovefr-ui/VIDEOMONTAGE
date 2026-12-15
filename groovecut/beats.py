"""Détection du tempo et de la grille des temps (beats), en numpy pur."""
from __future__ import annotations

import subprocess
from typing import Tuple

import numpy as np

SR = 11025
HOP = 128


def load_audio(path: str, start: float, dur: float, sr: int = SR) -> np.ndarray:
    out = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", f"{start:.3f}", "-i", path, "-t", f"{dur:.3f}",
         "-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"],
        capture_output=True, check=False)
    return np.frombuffer(out.stdout, np.float32)


def onset_envelope(x: np.ndarray, sr: int = SR, fmax: float = None) -> np.ndarray:
    n_fft = 1024
    # Décalage pour que l'indice d'une trame corresponde au moment de l'attaque.
    x = np.concatenate([np.zeros(768, np.float32), x])
    if len(x) < n_fft * 2:
        return np.zeros(1, np.float32)
    n = 1 + (len(x) - n_fft) // HOP
    idx = np.arange(n_fft)[None, :] + HOP * np.arange(n)[:, None]
    frames = x[idx] * np.hanning(n_fft).astype(np.float32)
    mag = np.log1p(10 * np.abs(np.fft.rfft(frames, axis=1)))
    # On privilégie les basses / bas-médiums (kick).
    freqs = np.fft.rfftfreq(n_fft, 1 / sr)
    w = np.where(freqs < 250, 2.0, 1.0)
    if fmax is not None:
        w = np.where(freqs <= fmax, 1.0, 0.0)
    flux = (np.maximum(0, np.diff(mag, axis=0)) * w).sum(axis=1)
    flux = np.concatenate([[0], flux])
    flux = flux - np.convolve(flux, np.ones(16) / 16, mode="same")
    return np.maximum(flux, 0).astype(np.float32)


def beat_grid(x: np.ndarray, sr: int = SR, bpm_range=(95, 150)) -> Tuple[float, float, float]:
    """Retourne (bpm, phase_s, confiance). Les temps sont à phase + k * 60/bpm."""
    env = onset_envelope(x, sr)
    fps = sr / HOP
    if len(env) < fps * 4:
        return 120.0, 0.0, 0.0
    e = env - env.mean()
    ac = np.correlate(e, e, mode="full")[len(e) - 1:]
    lo, hi = int(fps * 60 / bpm_range[1]), int(fps * 60 / bpm_range[0]) + 1
    seg = ac[lo:hi]
    # Légère préférence autour de 124 BPM (house / club).
    lags = np.arange(lo, hi)
    bpms = 60 * fps / lags
    seg = seg * np.exp(-0.5 * (np.log2(bpms / 124) / 0.5) ** 2)
    k = int(np.argmax(seg))
    lag = float(lags[k])
    if 0 < k < len(seg) - 1:  # interpolation parabolique
        a, b, c = seg[k - 1], seg[k], seg[k + 1]
        den = a - 2 * b + c
        if den != 0:
            lag += 0.5 * (a - c) / den
    conf = float(seg[k] / (ac[0] + 1e-9))
    period = lag / fps
    # Phase : décalage qui aligne le mieux la grille sur les attaques.
    # Phase calée sur le kick (basses seules), pas sur les charleys.
    benv = onset_envelope(x, sr, fmax=180)[: len(env)]
    if benv.max() > 0:
        env = benv
    g = np.exp(-0.5 * (np.arange(-4, 5) / 1.5) ** 2)
    envs = np.convolve(env, g / g.sum(), mode="same")
    best, best_p = -1.0, 0.0
    for p in np.linspace(0, period, 96, endpoint=False):
        pos = np.round((p + np.arange(0, len(env) / fps - p, period)) * fps).astype(int)
        pos = pos[pos < len(env)]
        s = envs[pos].sum()
        if s > best:
            best, best_p = s, float(p)
    return 60.0 / period, best_p, conf

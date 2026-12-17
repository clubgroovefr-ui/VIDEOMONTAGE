"""Inventaire des rushs : lecture des métadonnées et appariement proxy <-> HQ."""
from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

PROXY_EXTS = {".lrf"}
VIDEO_EXTS = {".mp4", ".mov", ".mxf", ".m4v"}


@dataclass
class Clip:
    """Un rush : sa version d'analyse (proxy si dispo) et sa version HQ."""

    name: str
    analysis_path: Path
    hq_path: Optional[Path]
    duration: float = 0.0
    fps_num: int = 30
    fps_den: int = 1
    width: int = 0
    height: int = 0
    audio_channels: int = 0
    creation_time: str = ""
    camera: str = ""
    hq_width: int = 0
    hq_height: int = 0
    extra: dict = field(default_factory=dict)

    @property
    def fps(self) -> float:
        return self.fps_num / self.fps_den

    @property
    def slowmo(self) -> float:
        """Facteur de ralenti (ex. 8.0 pour du 240 i/s lu à 30), 0 sinon."""
        return float(self.extra.get("ralenti", 0))

    @property
    def is_proxy(self) -> bool:
        return self.analysis_path.suffix.lower() in PROXY_EXTS


def ffprobe(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    )
    return json.loads(out.stdout)


def _fill_from_probe(clip: Clip, info: dict) -> None:
    fmt = info.get("format", {})
    clip.duration = float(fmt.get("duration", 0) or 0)
    tags = fmt.get("tags", {}) or {}
    clip.creation_time = tags.get("creation_time", "")
    for s in info.get("streams", []):
        if s.get("codec_type") == "video" and not clip.width:
            clip.width = int(s.get("width", 0))
            clip.height = int(s.get("height", 0))
            num, _, den = (s.get("avg_frame_rate") or s.get("r_frame_rate") or "30/1").partition("/")
            try:
                clip.fps_num, clip.fps_den = int(num), int(den or 1)
                if clip.fps_num == 0:
                    raise ValueError
            except ValueError:
                clip.fps_num, clip.fps_den = 30, 1
            if not clip.duration:
                clip.duration = float(s.get("duration", 0) or 0)
        elif s.get("codec_type") == "audio" and not clip.audio_channels:
            clip.audio_channels = int(s.get("channels", 0))


_NON_CAM = {"hq", "proxy", "proxies", "proxys", "lrf", "dcim"}


def _cam_dir(d: Path) -> Path:
    """Dossier « caméra » d'un fichier : on remonte au-dessus de HQ / PROXY / DCIM / DJI_001."""
    while d.name.lower() in _NON_CAM or d.name.upper().startswith(("DJI_0", "100MEDIA")):
        d = d.parent
    return d


def is_disk_root(folder: Path) -> bool:
    """Racine d'un disque (ex. /Volumes/DD ESCU) : on ne descend pas dans les sous-dossiers (autres events)."""
    folder = Path(folder)
    return folder.parent == Path("/Volumes") or os.path.ismount(str(folder))


def _skip_dir(rel_parts) -> bool:
    return any(x.startswith(".") or x.startswith("$") or x == "groovecut" for x in rel_parts)


def scan(folder: Path, skipped: Optional[list] = None) -> List[Clip]:
    """Liste les rushs d'un dossier (récursif) et apparie chaque proxy à sa HQ.

    Règle d'appariement : même nom de base, dans n'importe quel sous-dossier
    (ex. DJI_..._D.LRF <-> DJI_..._D.MP4). À la racine d'un disque, seulement les fichiers
    de la racine. Les fichiers illisibles sont ignorés et ajoutés à `skipped` (nom, raison).
    """
    folder = Path(folder)
    skipped = skipped if skipped is not None else []
    proxies, hqs = {}, {}
    # dossier de l'event + ses sous-dossiers caméra (Pocket3_A, Insta360…) ; un sous-event (ex. COM) est à part
    from .rangement import fichiers_event
    files = folder.iterdir() if is_disk_root(folder) else fichiers_event(folder)
    for p in sorted(files):
        try:
            if not p.is_file() or p.name.startswith("."):
                continue
            if _skip_dir(p.relative_to(folder).parts[:-1]):
                continue
            if p.stat().st_size == 0 and p.suffix.lower() in PROXY_EXTS | VIDEO_EXTS:
                skipped.append((p.name, "fichier vide"))
                continue
        except OSError:
            continue
        ext = p.suffix.lower()
        key = (p.stem, _cam_dir(p.parent))  # multicam : même nom dans CAM A et CAM B = deux rushs
        if ext in PROXY_EXTS:
            proxies[key] = p
        elif ext in VIDEO_EXTS:
            # Live Photo de l'iPhone : le petit .MOV à côté de la photo du même nom n'est pas un rush
            if ext == ".mov" and any(p.with_suffix(e).exists() for e in (".HEIC", ".heic", ".JPG", ".jpg", ".JPEG", ".jpeg")):
                skipped.append((p.name, "vidéo d'une Live Photo"))
                continue
            hqs[key] = p

    clips: List[Clip] = []
    keys = sorted(set(proxies) | set(hqs), key=lambda k: (k[0], str(k[1])))
    n_stem = {}
    for k in keys:
        n_stem[k[0]] = n_stem.get(k[0], 0) + 1
    for key in keys:
        stem = key[0]
        proxy, hq = proxies.get(key), hqs.get(key)
        name = stem if n_stem[stem] == 1 else f"{stem}_{key[1].name.replace(' ', '')}"
        clip = Clip(name=name, analysis_path=proxy or hq, hq_path=hq)
        try:
            _fill_from_probe(clip, ffprobe(clip.analysis_path))
        except (subprocess.CalledProcessError, ValueError, OSError):
            if proxy is not None and hq is not None:  # proxy abîmé : on analyse la HQ à la place
                clip.analysis_path = hq
                try:
                    _fill_from_probe(clip, ffprobe(hq))
                except (subprocess.CalledProcessError, ValueError, OSError):
                    skipped.append((clip.analysis_path.name, "illisible : fichier abîmé ou copie incomplète"))
                    continue
            else:
                skipped.append((clip.analysis_path.name, "illisible : fichier abîmé ou copie incomplète"))
                continue
        if clip.duration < 1 or not clip.width:
            skipped.append((clip.analysis_path.name, "pas de vidéo exploitable"))
            continue
        if hq is not None:
            try:
                hq_info = ffprobe(hq)
            except (subprocess.CalledProcessError, ValueError, OSError):
                hq_info = {}
                clip.hq_path = None if clip.analysis_path != hq else hq
                skipped.append((hq.name, "HQ illisible, le proxy est utilisé à la place"))
            for s in hq_info.get("streams", []):
                if s.get("codec_type") == "video":
                    clip.hq_width, clip.hq_height = int(s.get("width", 0)), int(s.get("height", 0))
                    break
        # Ralenti DJI : vidéo sans son + fichier .AAC à côté (son en temps réel, plus court).
        if clip.audio_channels == 0:
            for ext in (".AAC", ".aac"):
                aac = clip.analysis_path.with_suffix(ext)
                if aac.exists():
                    try:
                        adur = float(ffprobe(aac).get("format", {}).get("duration", 0) or 0)
                    except (subprocess.CalledProcessError, ValueError):
                        adur = 0
                    if adur > 0 and clip.duration / adur > 1.5:
                        clip.extra["ralenti"] = round(clip.duration / adur, 1)
                    break
        # Caméra = dossier caméra (CAM A, Pocket3_A, Insta360…) sinon vide.
        cd = _cam_dir(clip.analysis_path.parent)
        clip.camera = cd.name if cd != folder and folder in cd.parents else ""
        clips.append(clip)
    return clips

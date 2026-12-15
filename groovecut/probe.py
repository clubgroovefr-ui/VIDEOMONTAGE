"""Inventaire des rushs : lecture des métadonnées et appariement proxy <-> HQ."""
from __future__ import annotations

import json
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


def scan(folder: Path) -> List[Clip]:
    """Liste les rushs d'un dossier (récursif) et apparie chaque proxy à sa HQ.

    Règle d'appariement : même nom de base, dans n'importe quel sous-dossier
    (ex. DJI_..._D.LRF <-> DJI_..._D.MP4).
    """
    folder = Path(folder)
    proxies, hqs = {}, {}
    for p in sorted(folder.rglob("*")):
        if not p.is_file() or p.name.startswith("._"):
            continue
        ext = p.suffix.lower()
        if ext in PROXY_EXTS:
            proxies[p.stem] = p
        elif ext in VIDEO_EXTS and "groovecut" not in p.parts:
            hqs[p.stem] = p

    clips: List[Clip] = []
    for stem in sorted(set(proxies) | set(hqs)):
        proxy, hq = proxies.get(stem), hqs.get(stem)
        clip = Clip(name=stem, analysis_path=proxy or hq, hq_path=hq)
        _fill_from_probe(clip, ffprobe(clip.analysis_path))
        if hq is not None:
            hq_info = ffprobe(hq)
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
        # Caméra = nom du sous-dossier direct (CAM-A, POCKET-1...) sinon vide.
        rel = clip.analysis_path.relative_to(folder)
        clip.camera = rel.parts[-2] if len(rel.parts) > 1 else ""
        clips.append(clip)
    return clips

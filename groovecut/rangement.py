"""Lecture d'un dossier de rushs rangé par event (ex. « VIDEO CAM »), sans dépendance externe.

Règles :
- un event = un dossier qui contient des vidéos, directement ou dans des sous-dossiers « caméra »
  (Pocket3_A, Insta360, 01_Rushes, HQ, PROXY…), qui sont fusionnés avec lui ;
- un autre sous-dossier qui contient des vidéos (ex. NANNA/COM, BRADERIE/CHABADA) est un sous-event à part ;
- les dossiers de projet (Premiere, exports, assets, audio…) et « groovecut » sont ignorés ;
- les photos (JPG, HEIC, DNG) et les panoramas DJI (dossiers PANO_xxxx.JPG) sont comptés à part.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Iterator, List, Optional

VIDEO = {".lrf", ".mp4", ".mov"}
PHOTO = {".jpg", ".jpeg", ".heic", ".heif", ".dng", ".png"}
_CAM = re.compile(r"^(\d+[ _.-]*)?(rush|vid|cam|pocket|osmo|insta|gopro|dji|dcim|hq|proxy|proxie|proxys|clip|\d{3}media)", re.I)
_SEUL = re.compile(r"^([a-d]|\d+|cam[ _-]?[a-d0-9])$", re.I)
_IGNORE = re.compile(r"^(\d+[ _.-]*)?(project|projet|export|asset|audio|music|musique|render|rendu|graphi|gfx|premiere|"
                     r"adobe|after|davinci|resolve|capcut|final|lut|doc|groovecut|montage|edit|livrable|master|backup|sauvegarde)", re.I)
_DJI_DATE = re.compile(r"(?:DJI|PANO|IMG|VID|LRV)_(\d{4})(\d{2})(\d{2})")
_PERSO = re.compile(r"perso|vacance|voyage|holiday|famille|week-?end", re.I)


def _visible(p: Path) -> bool:
    return not p.name.startswith((".", "$", "._"))


_PHOTOS = re.compile(r"^(photos?|images?|pics?|iphone|t[ée]l[ée]phone|tel)\b", re.I)


def est_camera(name: str) -> bool:
    """Dossier qui appartient à l'event (une caméra, ou les photos et vidéos du téléphone)."""
    return bool(_CAM.match(name) or _SEUL.match(name) or _PHOTOS.match(name))


def ignore(name: str) -> bool:
    return bool(_IGNORE.match(name)) or name.startswith((".", "$"))


def dossiers_event(folder: Path, prof: int = 3) -> List[Path]:
    """Le dossier de l'event et ses sous-dossiers caméra (récursif, limité)."""
    out = [folder]
    if prof <= 0:
        return out
    try:
        subs = sorted(d for d in folder.iterdir() if d.is_dir() and _visible(d))
    except OSError:
        return out
    for d in subs:
        if not ignore(d.name) and est_camera(d.name):
            out += dossiers_event(d, prof - 1)
    return out


def fichiers_event(folder: Path) -> Iterator[Path]:
    for d in dossiers_event(Path(folder)):
        try:
            for p in sorted(d.iterdir()):
                if p.is_file() and _visible(p):
                    yield p
        except OSError:
            continue


def _a_des_videos(folder: Path) -> bool:
    for p in fichiers_event(folder):
        if p.suffix.lower() in VIDEO:
            return True
    return False


def photos_event(folder: Path, prof: int = 4) -> List[Path]:
    """Photos de l'event, sous-dossiers compris (ex. PHOTOS), sans les sous-events ni les panoramas DJI."""
    out = []
    try:
        items = sorted(folder.iterdir())
    except OSError:
        return out
    for p in items:
        if not _visible(p):
            continue
        if p.is_file() and p.suffix.lower() in PHOTO and p.suffix.lower() != ".dng" and not p.name.upper().startswith("PANO_"):
            out.append(p)
        elif p.is_dir() and prof > 0 and not ignore(p.name):
            if not est_camera(p.name) and _a_des_videos(p):
                continue  # sous-event : ses photos sont à lui
            out += photos_event(p, prof - 1)
    return out


def _sous_dossiers(folder: Path) -> List[Path]:
    try:
        return sorted(d for d in folder.iterdir() if d.is_dir() and _visible(d) and not ignore(d.name))
    except OSError:
        return []


def _date(p: Path) -> Optional[str]:
    m = _DJI_DATE.search(p.name)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return None


def resume(folder: Path) -> dict:
    """Ce que contient un event : rushs, proxys, photos, panoramas, taille, date, analyse faite ou non."""
    n_v = n_lrf = n_mp4 = n_ph = 0
    taille = 0
    dates = []
    t_min = None
    for p in fichiers_event(folder):
        ext = p.suffix.lower()
        if ext in VIDEO:
            n_v += 1
            n_lrf += ext == ".lrf"
            n_mp4 += ext in (".mp4", ".mov")
            try:
                st = p.stat()
                taille += st.st_size
                t_min = st.st_mtime if t_min is None else min(t_min, st.st_mtime)
            except OSError:
                pass
            d = _date(p)
            if d:
                dates.append(d)
    panos = 0
    for d in _sous_dossiers(folder):
        try:
            if any(f.name.upper().startswith("PANO_") for f in d.iterdir()):
                panos += 1
        except OSError:
            pass
    if dates:
        date = min(dates)
    elif t_min:
        date = datetime.fromtimestamp(t_min).strftime("%Y-%m-%d")
    else:
        date = ""
    gc = folder / "groovecut"
    stems = {}
    for p in fichiers_event(folder):
        if p.suffix.lower() in VIDEO:
            stems.setdefault((str(p.parent), p.stem), set()).add(p.suffix.lower())  # même nom dans 2 cams = 2 rushs
    sans_proxy = sum(1 for s in stems.values() if ".lrf" not in s)
    cams = set()
    for d in dossiers_event(folder)[1:]:
        try:
            if any(p.suffix.lower() in VIDEO for p in d.iterdir() if p.is_file()):
                cams.add(d.name)
        except OSError:
            pass
    cams = sorted(cams)
    mc = {}
    try:
        mc = json.loads((gc / "multicam.json").read_text(encoding="utf-8")) if (gc / "multicam.json").exists() else {}
    except (OSError, ValueError):
        mc = {}
    n_ph = len(photos_event(folder))
    return {"rushs": len(stems), "photos": n_ph, "panos": panos, "taille": taille, "date": date,
            "annee": date[:4], "sans_proxy": sans_proxy, "cams": cams,
            "synchro": min([v for k, v in (mc.get("confiance") or {}).items() if k != mc.get("ref")] or [None], key=lambda v: v or 0)
            if mc.get("ref") else None,
            "analyse": (gc / "extraits.json").exists(),
            "reels": len(list((gc / "reels").glob("*.mp4"))) if (gc / "reels").exists() else 0}


def lister(racine: Path, prof: int = 4, _parent: str = "", _event: bool = False) -> List[dict]:
    """Tous les events sous un dossier : [{chemin, nom, groupe}] (groupe = l'event parent d'un sous-event)."""
    out = []
    # sous un event, les dossiers caméra lui appartiennent ; ailleurs (ex. « VIDEO CAM ») on les parcourt
    subs = [d for d in _sous_dossiers(racine) if not (_event and est_camera(d.name))]
    for d in subs:
        est = _a_des_videos(d)
        enfants = lister(d, prof - 1, d.name, est) if prof > 1 else []
        if est:
            out.append({"chemin": str(d), "nom": d.name, "groupe": _parent})
        # un dossier sans vidéo qui range beaucoup d'events (ex. VIDEO CAM) n'est pas un « groupe »
        if not est and len(enfants) >= 3:
            for e in enfants:
                if e["groupe"] == d.name:
                    e["groupe"] = ""
        out += enfants
    return out


def type_defaut(nom: str) -> str:
    return "perso" if _PERSO.search(nom) else "event"

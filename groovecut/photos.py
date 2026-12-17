"""Photos d'un event (téléphone, appareil) pour le récap : repérage, note, tri ★/✕, mise en forme.

Où sont les photos d'un event :
  - dans le dossier de l'event, n'importe quel sous-dossier (ex. NANNA/PHOTOS), sauf les sous-events ;
  - dans un dossier « PHOTOS… » rangé à côté des events (ex. VIDEO CAM/PHOTOS TEL) : chaque photo
    va à l'event du même jour (avant 8 h du matin, c'est la soirée de la veille).

Trois formes dans le montage :
  - polaroid : la photo dans un cadre blanc avec le nom de l'event, pour ouvrir son bloc ;
  - rafale   : 3 à 5 photos, une par temps, sur un passage énergique ;
  - zoom     : un lent mouvement (Ken Burns) sur un break ou une intro.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

from . import rangement

EXT = {".jpg", ".jpeg", ".heic", ".heif", ".png"}
_NOMDATE = re.compile(r"(20\d{2})[-_]?(\d{2})[-_]?(\d{2})[-_ T]?(\d{2})?(\d{2})?(\d{2})?")
_DOSSIER_PHOTOS = re.compile(r"^(photos?|images?|pics?|iphone|tel|t[ée]l[ée]phone)\b", re.I)
PART_MAX = 0.20  # part du récap occupée par les photos, au maximum


# ---------- repérage ----------
def _photos_dossier(folder: Path) -> List[Path]:
    return rangement.photos_event(folder)


def jour_de(t: dt.datetime) -> str:
    return (t - dt.timedelta(days=1) if t.hour < 8 else t).strftime("%Y-%m-%d")


def jours_event(folder: Path) -> set:
    """Jours de l'event d'après les noms des rushs DJI (date brute et date « soirée »)."""
    out = set()
    for p in rangement.fichiers_event(folder):
        m = re.search(r"_(\d{4})(\d{2})(\d{2})(\d{2})\d{4}_", p.name)
        if p.suffix.lower() in rangement.VIDEO and m:
            t = dt.datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)))
            out |= {t.strftime("%Y-%m-%d"), jour_de(t)}
    return out


def dossiers_partages(folder: Path) -> List[Path]:
    """Dossiers « PHOTOS… » rangés à côté de l'event (ou à côté de l'event parent)."""
    out = []
    for base in (folder.parent, folder.parent.parent):
        try:
            out += [d for d in sorted(base.iterdir()) if d.is_dir() and _DOSSIER_PHOTOS.match(d.name)
                    and not rangement._a_des_videos(d)]
        except OSError:
            pass
    return out


# ---------- lecture ----------
def _date_exif(img) -> Optional[dt.datetime]:
    try:
        ex = img.getexif()
        v = ex.get_ifd(0x8769).get(36867) or ex.get(306)
        if v:
            return dt.datetime.strptime(str(v)[:19], "%Y:%m:%d %H:%M:%S")
    except Exception:  # noqa: BLE001
        pass
    return None


def _date_nom(p: Path) -> Optional[dt.datetime]:
    m = _NOMDATE.search(p.stem)
    if not m:
        return None
    try:
        return dt.datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4) or 12),
                           int(m.group(5) or 0), int(m.group(6) or 0))
    except ValueError:
        return None


def jpeg(src: Path, cache: Path, maxi: int = 2400) -> Optional[Path]:
    """Une copie JPEG lisible par Pillow (HEIC de l'iPhone converti avec sips sur Mac)."""
    if src.suffix.lower() in (".jpg", ".jpeg", ".png"):
        return src
    cache.mkdir(parents=True, exist_ok=True)
    dst = cache / (hashlib.md5(str(src).encode()).hexdigest()[:14] + ".jpg")
    if dst.exists() and dst.stat().st_mtime >= src.stat().st_mtime:
        return dst
    if sys.platform == "darwin" and shutil.which("sips"):
        subprocess.run(["sips", "-s", "format", "jpeg", "-s", "formatOptions", "88", "-Z", str(maxi), str(src),
                        "--out", str(dst)], capture_output=True, check=False)
    if not dst.exists():
        try:
            import pillow_heif  # type: ignore
            pillow_heif.register_heif_opener()
            from PIL import Image
            Image.open(src).convert("RGB").save(dst, quality=88)
        except Exception:  # noqa: BLE001
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-frames:v", "1", "-q:v", "3", str(dst)],
                           capture_output=True, check=False)
    return dst if dst.exists() and dst.stat().st_size > 0 else None


def ouvrir(path: str):
    from PIL import Image, ImageOps
    im = Image.open(path)
    im = ImageOps.exif_transpose(im)
    return im.convert("RGB")


# ---------- note ----------
def _mesures(im) -> Tuple[float, float, float, int]:
    """Netteté, exposition (0-1), couleur, empreinte (dHash 64 bits)."""
    from PIL import Image
    s = im.copy()
    s.thumbnail((480, 480))
    g = np.asarray(s.convert("L"), dtype=np.float32) / 255.0
    lap = -4 * g[1:-1, 1:-1] + g[:-2, 1:-1] + g[2:, 1:-1] + g[1:-1, :-2] + g[1:-1, 2:]
    net = float(lap.var() * 1e4)
    m = float(g.mean())
    clip = float(((g > 0.98) | (g < 0.02)).mean())
    expo = max(0.0, 1.0 - abs(m - 0.42) * 2.2 - clip * 2.0)
    c = np.asarray(s, dtype=np.float32)
    rg, yb = c[..., 0] - c[..., 1], 0.5 * (c[..., 0] + c[..., 1]) - c[..., 2]
    col = float(np.sqrt(rg.std() ** 2 + yb.std() ** 2) + 0.3 * np.sqrt(rg.mean() ** 2 + yb.mean() ** 2))
    h = np.asarray(im.convert("L").resize((9, 8), Image.BILINEAR), dtype=np.int16)
    bits = (h[:, 1:] > h[:, :-1]).flatten()
    emp = int("".join("1" if b else "0" for b in bits), 2)
    return net, expo, col, emp


def _visages(im) -> int:
    try:
        import cv2
    except ImportError:
        return 0
    if not hasattr(cv2, "CascadeClassifier"):
        return 0
    s = im.copy()
    s.thumbnail((640, 640))
    g = np.asarray(s.convert("L"))
    c = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    return len(c.detectMultiScale(g, 1.15, 5, minSize=(24, 24)))


def _rangs(v: List[float]) -> List[float]:
    if len(v) < 2:
        return [0.5] * len(v)
    o = np.argsort(np.argsort(v))
    return [float(x) / (len(v) - 1) for x in o]


def analyser(event: Path, log=print, prog=None) -> dict:
    """Repère et note les photos de l'event -> <event>/groovecut/photos.json (refait seulement si besoin)."""
    event = Path(event)
    gc = event / "groovecut"
    f = gc / "photos.json"
    propres = _photos_dossier(event)
    jours = None
    partagees = []
    for d in dossiers_partages(event):
        for p in _photos_dossier(d):
            partagees.append(p)
    srcs = [(p, "event") for p in propres] + [(p, "partage") for p in partagees]
    sig = hashlib.md5(json.dumps(sorted(f"{p}|{p.stat().st_size}|{int(p.stat().st_mtime)}" for p, _ in srcs)).encode()).hexdigest()
    ancien = {}
    if f.exists():
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            if d.get("sig") == sig:
                return d
            ancien = {x["src"]: x for x in d.get("items", [])}
        except ValueError:
            pass
    items = []
    vdir = gc / "photos" / "v"
    vdir.mkdir(parents=True, exist_ok=True)
    for i, (p, origine) in enumerate(srcs):
        if prog:
            prog(i, len(srcs))
        st = p.stat()
        a = ancien.get(str(p))
        if a and a.get("taille") == st.st_size:
            if origine == "partage":
                if jours is None:
                    jours = jours_event(event)
                if a.get("jour") not in jours:
                    continue
            items.append(a)
            continue
        if origine == "partage":  # photo d'un dossier commun : seulement si elle est du jour de l'event
            if jours is None:
                jours = jours_event(event)
            t = _date_nom(p)
            if t and jour_de(t) not in jours and t.strftime("%Y-%m-%d") not in jours:
                continue
        j = jpeg(p, gc / "photos" / "conv")
        if not j:
            log(f"  photo illisible : {p.name}")
            continue
        try:
            im = ouvrir(str(j))
        except Exception:  # noqa: BLE001
            log(f"  photo illisible : {p.name}")
            continue
        t = _date_exif(im) or _date_nom(p) or dt.datetime.fromtimestamp(st.st_mtime)
        if origine == "partage":
            if jours is None:
                jours = jours_event(event)
            if jour_de(t) not in jours:
                continue
        net, expo, col, emp = _mesures(im)
        v = vdir / (hashlib.md5(str(p).encode()).hexdigest()[:14] + ".jpg")
        if not v.exists():
            s = im.copy()
            s.thumbnail((360, 360))
            s.save(v, quality=82)
        items.append({"src": str(p), "jpg": str(j), "taille": st.st_size, "date": t.strftime("%Y-%m-%d %H:%M:%S"),
                      "jour": jour_de(t), "w": im.width, "h": im.height, "orient": "v" if im.height > im.width else "h",
                      "net": round(net, 2), "expo": round(expo, 3), "col": round(col, 2), "visages": _visages(im),
                      "emp": emp, "vignette": str(v)})
    # note : netteté et couleur comparées aux autres photos de l'event, exposition, visages
    rn, rc = _rangs([x["net"] for x in items]), _rangs([x["col"] for x in items])
    for x, a, b in zip(items, rn, rc):
        x["score"] = round(0.4 * a + 0.25 * b + 0.25 * x["expo"] + 0.1 * min(1, x.get("visages", 0)), 3)
    # rafales du téléphone : on ne garde que la meilleure de photos presque identiques
    items.sort(key=lambda x: x["date"])
    tps = [dt.datetime.fromisoformat(x["date"]) for x in items]
    for x in items:
        x["doublon"] = False
    for i, x in enumerate(items):
        j = i - 1
        while j >= 0 and (tps[i] - tps[j]).total_seconds() <= 30:
            y = items[j]
            if not y["doublon"] and bin(x["emp"] ^ y["emp"]).count("1") <= 10:
                (y if y["score"] < x["score"] else x)["doublon"] = True
                if x["doublon"]:
                    break
            j -= 1
    d = {"sig": sig, "items": items}
    gc.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"  {event.name} : {len(items)} photo(s), {sum(1 for x in items if x['doublon'])} doublon(s) écartés")
    return d


def choix(event: Path) -> Dict[str, str]:
    f = Path(event) / "groovecut" / "photos_choix.json"
    try:
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    except ValueError:
        return {}


def choisir(event: Path, src: str, action: str) -> Dict[str, str]:
    c = choix(event)
    c[src] = "" if c.get(src) == action else action
    c = {k: v for k, v in c.items() if v}
    f = Path(event) / "groovecut" / "photos_choix.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(c, ensure_ascii=False, indent=1), encoding="utf-8")
    return c


def pour_recap(event: Path, n: int = 10, log=print) -> List[dict]:
    """Les meilleures photos de l'event pour le récap : ★ d'abord, sans les ✕ ni les doublons."""
    d = analyser(event, log=log)
    c = choix(event)
    ok = [x for x in d["items"] if c.get(x["src"]) != "ban" and (not x["doublon"] or c.get(x["src"]) == "fav")]
    ok.sort(key=lambda x: (c.get(x["src"]) != "fav", -x["score"]))
    return [dict(x, event=str(event), fav=c.get(x["src"]) == "fav") for x in ok[:n]]


# ---------- mise en forme ----------
def _cover(im, w: int, h: int):
    from PIL import Image
    r = max(w / im.width, h / im.height)
    s = im.resize((max(w, round(im.width * r)), max(h, round(im.height * r))), Image.LANCZOS)
    x, y = (s.width - w) // 2, (s.height - h) // 2
    if s.height > s.width * 1.05 and h < s.height:  # portrait : on garde plutôt le haut (les visages)
        y = int((s.height - h) * 0.35)
    return s.crop((x, y, x + w, y + h))


def _fond(im, w: int, h: int):
    from PIL import ImageEnhance, ImageFilter
    b = _cover(im, max(2, w // 8), max(2, h // 8)).filter(ImageFilter.GaussianBlur(3))
    b = ImageEnhance.Brightness(b).enhance(0.55)
    return b.resize((w, h))


def _contenir(im, w: int, h: int):
    from PIL import Image
    bg = _fond(im, w, h)
    r = min(w / im.width, h / im.height)
    s = im.resize((round(im.width * r), round(im.height * r)), Image.LANCZOS)
    bg.paste(s, ((w - s.width) // 2, (h - s.height) // 2))
    return bg


def _ajuste(im, w: int, h: int):
    """Même orientation que le format : plein cadre ; sinon la photo entière sur son fond flouté."""
    meme = (im.height >= im.width) == (h >= w)
    return _cover(im, w, h) if meme else _contenir(im, w, h)


def _polaroid(im, w: int, h: int, nom: str = "", sous: str = "", police: str = ""):
    from PIL import Image, ImageDraw, ImageFilter
    from . import habillage
    bg = _fond(im, w, h)
    vertical = h >= w
    cw = int((w * 0.74) if vertical else (h * 0.62))  # largeur de la carte
    bord = int(cw * 0.055)
    pw = cw - 2 * bord
    ph = int(pw * (1.0 if not vertical else 1.08))
    bas = int(cw * 0.27)
    ch = bord + ph + bas
    carte = Image.new("RGB", (cw, ch), (246, 244, 238))
    carte.paste(_cover(im, pw, ph), (bord, bord))
    d = ImageDraw.Draw(carte)
    if nom:
        size = int(bas * 0.36)
        font = habillage._police(police, size) if police else habillage._font(size)
        while font.getlength(nom) > pw and size > 12:
            size -= 2
            font = habillage._police(police, size) if police else habillage._font(size)
        y = bord + ph + int(bas * (0.18 if sous else 0.3))
        d.text(((cw - font.getlength(nom)) / 2, y), nom, fill=(20, 20, 20), font=font)
        if sous:
            f2 = habillage._font(int(bas * 0.2))
            d.text(((cw - f2.getlength(sous)) / 2, y + size * 1.2), sous, fill=(110, 110, 110), font=f2)
    ang = -3.0
    rc = carte.convert("RGBA").rotate(ang, expand=True, resample=Image.BICUBIC)
    ombre = Image.new("RGBA", rc.size, (0, 0, 0, 0))
    ombre.paste((0, 0, 0, 150), mask=rc.split()[3])
    ombre = ombre.filter(ImageFilter.GaussianBlur(max(4, cw // 40)))
    x, y = (w - rc.width) // 2, int((h - rc.height) * (0.42 if vertical else 0.5))
    out = bg.convert("RGBA")
    out.alpha_composite(ombre, (x + cw // 50, y + cw // 30))
    out.alpha_composite(rc, (x, y))
    return out.convert("RGB")


def canevas(p: dict, w: int, h: int, police: str = ""):
    """L'image de fond d'un plan photo, à la taille donnée (avant mouvement)."""
    im = ouvrir(p["photo_jpg"])
    if p["forme"] == "polaroid":
        return _polaroid(im, w, h, p.get("nom", ""), p.get("sous", ""), police)
    return _ajuste(im, w, h)


def vignette(p: dict, size: Tuple[int, int], dst: Path) -> None:
    canevas(p, *size).save(dst, quality=85)


def rendre(p: dict, frames: int, dst: Path, size: Tuple[int, int], fps: float, col: str = "", apercu: bool = False,
           fade_out: bool = False) -> None:
    """Un plan photo en vidéo muette : léger zoom (polaroid), petit coup de zoom sur le temps (rafale),
    lent mouvement de Ken Burns (zoom)."""
    w, h = size
    k = 2.0 if apercu else 1.5  # image plus grande que la sortie : mouvement sans saccades
    W, H = int(w * k) // 2 * 2, int(h * k) // 2 * 2
    tmp = dst.with_suffix(".jpg")
    F = max(1, frames)
    if p["forme"] == "zoom":
        im = ouvrir(p["photo_jpg"])
        meme = (im.height >= im.width) == (h >= w)
        if meme:  # lent zoom avant avec une légère dérive
            canevas(p, W, H).save(tmp, quality=92)
            z = f"1.0+0.10*on/{F}"
            x = f"(iw-iw/zoom)*(0.35+0.3*on/{F})"
            y = f"(ih-ih/zoom)*0.4"
        else:  # photo dans l'autre sens : on la parcourt d'un bord à l'autre, plein cadre
            from PIL import Image
            r = max(W / im.width, H / im.height)
            big = im.resize((max(W, round(im.width * r)), max(H, round(im.height * r))), Image.LANCZOS)
            big.save(tmp, quality=92)
            horiz = big.width > W
            span = (big.width - W) if horiz else (big.height - H)
            course = min(span, int((W if horiz else H) * 0.6))  # pas trop vite
            d0 = (span - course) // 2
            mv = f"{d0}+{course}*n/{F}"
            xy = f"x='{mv}':y=0" if horiz else f"x=0:y='{mv}'"
            vf = f"crop={W}:{H}:{xy},scale={w}:{h}:flags=lanczos"
            _ffmpeg(tmp, vf, F, dst, fps, col, apercu, fade_out)
            tmp.unlink(missing_ok=True)
            return
    else:
        canevas(p, W, H).save(tmp, quality=92)
        if p["forme"] == "rafale":
            z = "1.0+0.07*max(0\\,1-on/5)"
        else:
            z = f"1.0+0.05*on/{F}"
        x, y = "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    vf = f"zoompan=z='{z}':x='{x}':y='{y}':d={F}:s={w}x{h}:fps={fps}"
    _ffmpeg(tmp, vf, F, dst, fps, col, apercu, fade_out)
    tmp.unlink(missing_ok=True)


def _ffmpeg(src: Path, vf: str, F: int, dst: Path, fps: float, col: str, apercu: bool, fade_out: bool) -> None:
    loop = [] if vf.startswith("zoompan") else ["-loop", "1", "-framerate", str(fps)]
    vf += col + f",fps={fps},setsar=1,format=yuv420p"
    if fade_out:
        vf += f",fade=t=out:st={max(0, F / fps - 0.5):.2f}:d=0.5"
    enc = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "30"] if apercu else \
        ["-c:v", "libx264", "-preset", "veryfast", "-crf", "19"]
    subprocess.run(["ffmpeg", "-v", "error", "-y"] + loop + ["-i", str(src), "-vf", vf, "-frames:v", str(F), "-an"]
                   + enc + [str(dst)], check=True)


# ---------- place dans le récap ----------
def _fin(slot: dict, mini: float, marge: float = 0.9) -> Optional[float]:
    """Fin (relative, sur un temps) d'un passage photo d'au moins `mini` s au début de la case,
    s'il reste assez de case pour la vidéo ; None = la photo prend toute la case."""
    d = slot["b"] - slot["a"]
    for t in slot["temps"]:
        if t >= mini - 0.05:
            return round(t, 3) if d - t >= marge else None
    return None


def placer(bloc: List[int], slots: List[dict], photos: List[dict], budget: float, nom: str, sous: str,
           uid: str, alterne: bool = False) -> Dict[int, dict]:
    """Choisit les passages photo d'un bloc d'event : {case: {forme, photos, nom, sous, pid, fin}}.

    fin = la photo occupe le début de la case jusqu'à ce temps, la vidéo reprend ensuite ;
    sans fin, la photo prend toute la case.
    """
    out: Dict[int, dict] = {}
    if not photos or not bloc or budget < 1.0:
        return out
    ordre = sorted(bloc, key=lambda k: slots[k]["a"])
    reste = list(photos)

    def duree(k, fin):
        return fin if fin else slots[k]["b"] - slots[k]["a"]

    # 1. le polaroid ouvre le bloc, avec le nom de l'event (environ une mesure)
    k = ordre[0]
    fin = _fin(slots[k], 1.6)
    if duree(k, fin) <= budget + 0.6 and len(ordre) >= 2:
        ph = max(reste[:4], key=lambda x: (x.get("fav", False), x.get("visages", 0) > 0, x["score"]))
        reste.remove(ph)
        out[k] = {"forme": "polaroid", "photos": [ph], "nom": nom, "sous": sous, "pid": f"{uid}p", "fin": fin}
        budget -= duree(k, fin)
    libres = [k for k in ordre[1:] if k not in out]

    # 2. une rafale, une photo par temps, au début de la case la plus énergique
    def rafale():
        nonlocal budget
        if len(reste) >= 3 and len(libres) >= 2:
            k = max(libres, key=lambda k: slots[k]["energie"])
            tps = [t for t in slots[k]["temps"] if t > 0.05]
            n = min(5, len(reste), len(tps))
            while n >= 3 and tps[n - 1] > budget + 0.3:
                n -= 1
            if n >= 3:
                fin = round(tps[n - 1], 3) if slots[k]["b"] - slots[k]["a"] - tps[n - 1] >= 0.9 else None
                pr = sorted(reste[:n], key=lambda x: x["date"])
                for x in pr:
                    reste.remove(x)
                out[k] = {"forme": "rafale", "photos": pr, "nom": nom, "sous": sous, "pid": f"{uid}r", "fin": fin}
                budget -= duree(k, fin)
                libres.remove(k)

    # 3. un lent zoom sur la case la plus calme (break, intro)
    def zoom():
        nonlocal budget
        if reste and budget >= 1.8 and len(libres) >= 2:
            k = min(libres, key=lambda k: slots[k]["energie"])
            fin = _fin(slots[k], min(3.0, budget))
            if duree(k, fin) <= budget + 0.6:
                out[k] = {"forme": "zoom", "photos": [reste.pop(0)], "nom": nom, "sous": sous, "pid": f"{uid}z", "fin": fin}
                budget -= duree(k, fin)
                libres.remove(k)
    # un event sur deux commence par le zoom : les deux formes se partagent l'année
    for f in ((zoom, rafale) if alterne else (rafale, zoom)):
        f()
    return out


def plans_photo(pa: dict, slot: dict) -> List[dict]:
    """Les plans d'un passage photo (une rafale : une photo par temps)."""
    a = slot["a"]
    b = a + pa["fin"] if pa.get("fin") else slot["b"]
    ph = pa["photos"]
    bornes = [a, b]
    if pa["forme"] == "rafale" and len(ph) > 1:
        tps = [a + t for t in slot["temps"] if 0.05 < t < b - a - 0.05][:len(ph) - 1]
        bornes = [a] + tps + [b]
    out = []
    for j, (x, y) in enumerate(zip(bornes[:-1], bornes[1:])):
        p = ph[j % len(ph)]
        out.append({"photo": p["src"], "photo_jpg": p["jpg"], "photo_event": p.get("event", ""), "forme": pa["forme"],
                    "orient": p.get("orient", "h"), "nom": pa["nom"], "sous": pa["sous"],
                    "pid": pa["pid"] + (str(j) if pa["forme"] == "rafale" else ""),
                    "clip": "", "start": 0.0, "dur": round(y - x, 3), "score": p.get("score", 0.0),
                    "a": round(x, 3), "b": round(y, 3)})
    return out

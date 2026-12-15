"""Habillage d'un Reel validé : logo, accroche d'ouverture, ligne de l'event, carton de fin.

Les textes sont dessinés en PNG avec Pillow puis posés par ffmpeg (pas besoin de freetype dans ffmpeg).
Tout reste dans les zones sûres communes à Instagram et TikTok (marges prudentes).
"""
from __future__ import annotations

import subprocess
import tempfile
import shutil
from pathlib import Path

W, H = 1080, 1920
# Zones masquées par l'interface (union Instagram Reels + TikTok, arrondie vers le haut).
SAFE_VERTICAL = {"top": 220, "bottom": 330, "left": 60, "right": 130}
SAFE_HORIZONTAL = {"top": 60, "bottom": 90, "left": 90, "right": 90}  # marges de titrage classiques
SAFE = dict(SAFE_VERTICAL)


def _dims(w: int, h: int) -> None:
    global W, H
    W, H = w, h
    SAFE.clear()
    SAFE.update(SAFE_HORIZONTAL if w > h else SAFE_VERTICAL)

FONTS = [
    "/System/Library/Fonts/Supplemental/Arial Black.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]


def _font(size: int):
    from PIL import ImageFont
    for f in FONTS:
        if Path(f).exists():
            try:
                return ImageFont.truetype(f, size)
            except OSError:
                continue
    return ImageFont.load_default()


def _wrap(draw, text: str, font, max_w: int) -> list:
    lines = []
    for para in text.split("\n"):
        cur = ""
        for word in para.split():
            test = (cur + " " + word).strip()
            if draw.textlength(test, font=font) <= max_w or not cur:
                cur = test
            else:
                lines.append(cur)
                cur = word
        if cur:
            lines.append(cur)
    return lines


def _text(img, text: str, size: int, y_center: int, max_w: int, stroke: int = 6) -> None:
    """Texte centré dans la zone sûre, blanc avec contour noir (lisible sur tout fond)."""
    from PIL import ImageDraw
    d = ImageDraw.Draw(img)
    font = _font(size)
    lines = _wrap(d, text, font, max_w)
    lh = int(size * 1.15)
    y = y_center - lh * len(lines) // 2
    x0 = SAFE["left"] + (W - SAFE["left"] - SAFE["right"]) // 2
    for line in lines:
        w = d.textlength(line, font=font)
        d.text((x0 - w / 2, y), line, font=font, fill=(255, 255, 255, 255),
               stroke_width=stroke, stroke_fill=(0, 0, 0, 230))
        y += lh


def _logo(img, logo: str, width: int, x: int, y: int, center: bool = False) -> None:
    from PIL import Image
    try:
        lg = Image.open(logo).convert("RGBA")
    except Exception:  # noqa: BLE001
        return
    r = width / lg.width
    lg = lg.resize((width, max(1, int(lg.height * r))), Image.LANCZOS)
    if center:
        x, y = x - lg.width // 2, y - lg.height // 2
    img.alpha_composite(lg, (int(x), int(y)))


def overlays(cfg: dict, folder: Path) -> dict:
    from PIL import Image
    folder.mkdir(parents=True, exist_ok=True)
    max_w = W - SAFE["left"] - SAFE["right"] - 40
    out = {}
    base = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    if cfg.get("logo") and Path(cfg["logo"]).exists():
        _logo(base, cfg["logo"], 190, SAFE["left"] + 24, SAFE["top"] + 16)
    if cfg.get("ligne"):
        _text(base, cfg["ligne"], 44, H - SAFE["bottom"] - 70, max_w, stroke=4)
    out["base"] = folder / "base.png"
    base.save(out["base"])
    if cfg.get("accroche"):
        hook = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        _text(hook, cfg["accroche"], 84, int(H * 0.333), max_w, stroke=7)
        out["hook"] = folder / "hook.png"
        hook.save(out["hook"])
    if cfg.get("fin"):
        end = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        if cfg.get("logo") and Path(cfg["logo"]).exists():
            _logo(end, cfg["logo"], 460, W // 2, int(H * 0.432), center=True)
        if cfg.get("fin_texte"):
            _text(end, cfg["fin_texte"], 58, int(H * 0.615) if H > W else int(H * 0.78), max_w, stroke=5)
        out["end"] = folder / "end.png"
        end.save(out["end"])
    return out


def duration(path: str) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                       capture_output=True, text=True, check=True)
    return float(r.stdout.strip())


def _size(path: str) -> tuple:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                        "-of", "csv=p=0", path], capture_output=True, text=True, check=True)
    w, h = r.stdout.strip().split(",")[:2]
    return int(w), int(h)


def habiller(src: str, dst: str, cfg: dict) -> str:
    """cfg : logo (chemin png), accroche, ligne, fin (bool), fin_texte, accroche_duree (s), fin_duree (s)."""
    dur = duration(src)
    _dims(*_size(src))
    hook_d = float(cfg.get("accroche_duree", 2.5))
    end_d = float(cfg.get("fin_duree", 1.8)) if cfg.get("fin") else 0.0
    t_end = max(0.0, dur - end_d)
    tmp = Path(tempfile.mkdtemp(prefix="groovecut_hab_"))
    try:
        ov = overlays(cfg, tmp)
        args = ["ffmpeg", "-v", "error", "-y", "-i", src]
        chain, last, n = [], "[0:v]", 1

        def img(path):
            nonlocal n
            args.extend(["-loop", "1", "-framerate", "30", "-t", f"{dur:.3f}", "-i", str(path)])
            n += 1
            return f"[{n - 1}:v]"

        b = img(ov["base"])
        en = f":enable='lt(t,{t_end:.3f})'" if end_d else ""
        chain.append(f"{last}{b}overlay=0:0{en}[v1]")
        last = "[v1]"
        if "hook" in ov:
            h = img(ov["hook"])
            chain.append(f"{h}format=rgba,fade=t=in:st=0:d=0.15:alpha=1,"
                         f"fade=t=out:st={max(0.2, hook_d - 0.35):.2f}:d=0.35:alpha=1[hk]")
            chain.append(f"{last}[hk]overlay=0:0:enable='lt(t,{hook_d:.2f})'[v2]")
            last = "[v2]"
        if "end" in ov:
            e = img(ov["end"])
            chain.append(f"{last}drawbox=x=0:y=0:w=iw:h=ih:color=black@0.6:t=fill:enable='gte(t,{t_end:.3f})'[v3]")
            chain.append(f"{e}format=rgba,fade=t=in:st={t_end:.3f}:d=0.3:alpha=1[en]")
            chain.append(f"[v3][en]overlay=0:0:enable='gte(t,{t_end:.3f})'[v4]")
            last = "[v4]"
        args += ["-filter_complex", ";".join(chain), "-map", last, "-map", "0:a?", "-c:v", "libx264",
                 "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p", "-c:a", "copy",
                 "-t", f"{dur:.3f}", "-write_tmcd", "0", "-movflags", "+faststart", dst]
        subprocess.run(args, check=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return dst

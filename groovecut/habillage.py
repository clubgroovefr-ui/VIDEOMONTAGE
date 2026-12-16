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


def _text(img, text: str, size: int, y_center: int, max_w: int, stroke: int = 6, police: str = "") -> None:
    """Texte centré dans la zone sûre, blanc avec contour noir (lisible sur tout fond)."""
    from PIL import ImageDraw
    d = ImageDraw.Draw(img)
    font = _police(police, size) if police else _font(size)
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
    # récap : le nom de chaque event quand ses images arrivent
    for i, t in enumerate(cfg.get("titres") or []):
        im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        y = int(H * 0.60) if H > W else int(H * 0.70)
        _text(im, (t.get("texte") or "").upper(), 132 if H > W else 100, y, max_w, stroke=7, police=cfg.get("sig_police", ""))
        if t.get("sous"):
            _text(im, t["sous"], 50, y + (112 if H > W else 92), max_w, stroke=5)
        out[f"titre{i}"] = folder / f"titre{i}.png"
        im.save(out[f"titre{i}"])
    return out


def _police(path: str, size: int):
    from PIL import ImageFont
    if path and Path(path).exists():
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            pass
    return _font(size)


def signature_masques(mot: str, police: str, duree: float, folder: Path, fps: int = 30) -> int:
    """Masques (blanc = lettres) d'un mot géant qui apparaît lettre par lettre, puis zoome doucement.

    Retourne le nombre d'images. Les lettres arrivent en grossissant légèrement (1,35 -> 1) avec un fondu.
    """
    from PIL import Image, ImageChops, ImageDraw
    folder.mkdir(parents=True, exist_ok=True)
    mot = " ".join(mot.strip().upper().split())[:24] or "GROOVE"
    zone_w = W - SAFE["left"] - SAFE["right"]
    zone_h = H - SAFE["top"] - SAFE["bottom"]
    cy = (SAFE["top"] + H - SAFE["bottom"]) // 2
    # Vertical : un mot par ligne pour des lettres plus grosses ; horizontal : une seule ligne.
    lines = mot.split(" ") if (H > W and " " in mot) else [mot]
    ref = _police(police, 600)
    widest = max(ref.getlength(l) for l in lines)
    asc, desc = ref.getmetrics()
    lh0 = (asc + desc) * 0.92
    size = int(600 * min(zone_w * 0.94 / max(1.0, widest), zone_h * (0.62 if H > W else 0.5) / (lh0 * len(lines))))
    font = _police(police, max(40, size))
    asc, desc = font.getmetrics()
    lh = (asc + desc) * 0.92
    y_top = cy - lh * len(lines) / 2
    glyphs = []
    for li, line in enumerate(lines):
        x0 = SAFE["left"] + (zone_w - font.getlength(line)) / 2
        for i, ch in enumerate(line):
            if ch == " ":
                continue
            gx = x0 + font.getlength(line[:i])
            gw = font.getlength(ch)
            g = Image.new("L", (int(gw * 1.4) + 40, asc + desc + 40), 0)
            ImageDraw.Draw(g).text((20 + int(gw * 0.2), 20), ch, font=font, fill=255)
            glyphs.append((g, gx - 20 - gw * 0.2, y_top + li * lh - 20, len(glyphs)))
    n_l = max(1, len(glyphs))
    stagger = min(0.09, 0.8 / n_l)
    anim = 0.45
    t_in = stagger * (n_l - 1) + anim
    n = int(round(duree * fps)) + 2
    for k in range(n):
        t = k / fps
        fr = Image.new("L", (W, H), 0)
        for g, gx, gy, i in glyphs:
            u = min(1.0, max(0.0, (t - i * stagger) / anim))
            if u <= 0:
                continue
            e = 1 - (1 - u) ** 3
            sc = 1.35 - 0.35 * e
            gw, gh = g.size
            gi = g.resize((max(1, int(gw * sc)), max(1, int(gh * sc))), Image.BILINEAR) if abs(sc - 1) > 1e-3 else g
            if e < 1:
                gi = gi.point(lambda v, e=e: int(v * e))
            px = int(gx + gw / 2 - gi.size[0] / 2)
            py = int(gy + gh / 2 - gi.size[1] / 2 + 30 * (1 - e))
            layer = Image.new("L", (W, H), 0)
            layer.paste(gi, (px, py))
            fr = ImageChops.lighter(fr, layer)
        if t > t_in:  # zoom lent une fois le mot posé
            z = 1 + 0.05 * min(1.0, (t - t_in) / max(0.1, duree - t_in))
            big = fr.resize((int(W * z), int(H * z)), Image.BILINEAR)
            ox, oy = (big.size[0] - W) // 2, (big.size[1] - H) // 2
            fr = big.crop((ox, oy, ox + W, oy + H))
        fr.save(folder / f"m_{k:04d}.png")
    return n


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
    sig = bool(cfg.get("signature")) and bool((cfg.get("sig_mot") or "").strip())
    if sig:
        cfg = dict(cfg, fin=False)  # la signature remplace le carton de fin
        end_d = min(float(cfg.get("sig_duree", 2.6)), max(1.0, dur - 1.0))
    else:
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
        for i, t in enumerate(cfg.get("titres") or []):
            t0 = float(t.get("t", 0)) + (hook_d if "hook" in ov and float(t.get("t", 0)) < hook_d else 0.0)
            d = 1.9
            if f"titre{i}" not in ov or t0 + 0.6 > t_end:
                continue
            ti = img(ov[f"titre{i}"])
            chain.append(f"{ti}format=rgba,fade=t=in:st={t0:.2f}:d=0.25:alpha=1,"
                         f"fade=t=out:st={t0 + d - 0.35:.2f}:d=0.35:alpha=1[ti{i}]")
            chain.append(f"{last}[ti{i}]overlay=0:0:enable='between(t,{t0:.2f},{t0 + d:.2f})'[vt{i}]")
            last = f"[vt{i}]"
        if sig:
            nfr = signature_masques(cfg["sig_mot"], cfg.get("sig_police", ""), end_d, tmp / "sig")
            args.extend(["-framerate", "30", "-i", str(tmp / "sig" / "m_%04d.png")])
            m = f"[{n}:v]"
            n += 1
            T = f"{t_end:.3f}"
            chain.append(f"{last}split=2[hd][sg0]")
            chain.append(f"[hd]trim=end={T},setpts=PTS-STARTPTS,format=yuv420p[head]")
            chain.append(f"[sg0]trim=start={T},setpts=PTS-STARTPTS,split=2[sa][sb]")
            chain.append(f"{m}format=gray,trim=end_frame={nfr},setpts=PTS-STARTPTS[mk]")
            if cfg.get("sig_style", "video") == "blanc":
                chain.append("[sa]eq=brightness=-0.18:saturation=0.8[bgs]")
                chain.append(f"color=white:s={W}x{H}:r=30:d={end_d + 0.2:.2f}[wh]")
                chain.append("[wh][mk]alphamerge,format=yuva420p,colorchannelmixer=aa=0.92[let]")
                chain.append("[bgs][let]overlay=0:0:shortest=1,format=yuv420p[seg]")
                chain.append("[sb]nullsink")
            else:  # la vidéo nette dans les lettres, le reste flouté et assombri
                chain.append("[sa]split=2[sa1][sa2]")
                chain.append("[sa2]boxblur=20:2,eq=brightness=-0.32:saturation=0.55,format=yuva420p,"
                             "fade=t=in:st=0:d=0.5:alpha=1[blur]")
                chain.append("[sa1][blur]overlay=0:0[bgs]")
                chain.append("[sb]eq=brightness=0.16:contrast=1.25:saturation=1.35[sbb]")
                chain.append("[sbb][mk]alphamerge[let]")
                chain.append("[bgs][let]overlay=0:0:shortest=1,format=yuv420p[seg]")
            chain.append("[head][seg]concat=n=2:v=1:a=0[vsig]")
            last = "[vsig]"
        args += ["-filter_complex", ";".join(chain), "-map", last, "-map", "0:a?", "-c:v", "libx264",
                 "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p", "-c:a", "copy",
                 "-t", f"{dur:.3f}", "-write_tmcd", "0", "-movflags", "+faststart", dst]
        subprocess.run(args, check=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return dst

"""Aperçus (vignettes + mini-vidéos) et rapport HTML des extraits proposés."""
from __future__ import annotations

import html
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import List

from .select import Extract


def _thumb(e: Extract, out: Path) -> None:
    if out.exists():
        return
    mid = (e.start + e.end) / 2
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{mid:.2f}", "-i", e.source,
                    "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "4", str(out)], check=False)


def _preview(e: Extract, out: Path) -> None:
    if out.exists():
        return
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{e.start:.2f}", "-i", e.source,
                    "-t", f"{e.end - e.start:.2f}", "-vf", "scale=-2:360",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
                    "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(out)], check=False)


def _tc(s: float) -> str:
    m, sec = divmod(s, 60)
    h, m = divmod(int(m), 60)
    return f"{h:02d}:{m:02d}:{sec:05.2f}"


def build(extracts: List[Extract], out_dir: Path, title: str, previews: bool = True) -> Path:
    media = out_dir / "apercus"
    media.mkdir(parents=True, exist_ok=True)
    names = [f"{i:02d}_{e.clip}_{e.start:.2f}-{e.end:.2f}" for i, e in enumerate(extracts, 1)]
    keep = set(names)
    for old in media.iterdir():
        if old.suffix in (".jpg", ".mp4") and old.stem not in keep:
            old.unlink()
    jobs = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        for e, n in zip(extracts, names):
            jobs.append(pool.submit(_thumb, e, media / f"{n}.jpg"))
            if previews:
                jobs.append(pool.submit(_preview, e, media / f"{n}.mp4"))
        for j in jobs:
            j.result()

    cards = []
    ranked = sorted(range(len(extracts)), key=lambda i: -extracts[i].score)
    for rank, i in enumerate(ranked, 1):
        e, n = extracts[i], names[i]
        vid = (f'<video controls preload="none" poster="apercus/{n}.jpg" src="apercus/{n}.mp4"></video>'
               if previews else f'<img src="apercus/{n}.jpg" alt="">')
        tags = "".join(f"<span>{html.escape(r)}</span>" for r in e.raisons)
        cards.append(
            f'<article data-id="{i + 1}"><label class="pick"><input type="checkbox" checked> garder</label>'
            f"{vid}<div class=meta><b>#{rank}</b> · score {e.score}<br>"
            f"<code>{html.escape(e.clip)}</code><br>{_tc(e.start)} → {_tc(e.end)}</div>"
            f'<div class=tags>{tags}</div></article>'
        )
    data = json.dumps([e.to_dict() for e in extracts], ensure_ascii=False)
    page = f"""<!DOCTYPE html><html lang="fr"><meta charset="utf-8">
<title>{html.escape(title)}</title>
<style>
body{{font:15px system-ui,sans-serif;margin:0;background:#111;color:#eee}}
header{{position:sticky;top:0;background:#000;padding:12px 20px;display:flex;gap:16px;align-items:center;z-index:2}}
h1{{font-size:18px;margin:0;flex:1}}
button{{background:#e5ff00;color:#000;border:0;padding:8px 14px;border-radius:6px;font-weight:600;cursor:pointer}}
main{{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:14px;padding:20px}}
article{{background:#1d1d1d;border-radius:10px;overflow:hidden;position:relative}}
article.off{{opacity:.35}}
video,img{{width:100%;aspect-ratio:16/9;background:#000;display:block;object-fit:cover}}
.meta{{padding:8px 10px;font-size:13px;color:#bbb}} .meta b{{color:#fff}}
.tags{{padding:0 10px 10px;display:flex;gap:6px;flex-wrap:wrap}}
.tags span{{background:#333;border-radius:20px;padding:2px 9px;font-size:12px}}
.pick{{position:absolute;top:8px;left:8px;background:#000c;padding:3px 8px;border-radius:6px;font-size:12px;z-index:1}}
</style>
<header><h1>{html.escape(title)} — {len(extracts)} extraits proposés</h1>
<span id=count></span><button id=dl>Télécharger ma sélection</button></header>
<main>{''.join(cards)}</main>
<script>
const DATA={data};
const boxes=[...document.querySelectorAll('article input')];
function upd(){{boxes.forEach(b=>b.closest('article').classList.toggle('off',!b.checked));
document.getElementById('count').textContent=boxes.filter(b=>b.checked).length+' gardés';}}
boxes.forEach(b=>b.onchange=upd);upd();
document.getElementById('dl').onclick=()=>{{
const ids=boxes.filter(b=>b.checked).map(b=>+b.closest('article').dataset.id);
const sel=DATA.filter((_,i)=>ids.includes(i+1));
const a=document.createElement('a');
a.href=URL.createObjectURL(new Blob([JSON.stringify(sel,null,2)],{{type:'application/json'}}));
a.download='selection.json';a.click();}};
</script></html>"""
    path = out_dir / "extraits.html"
    path.write_text(page, encoding="utf-8")
    return path

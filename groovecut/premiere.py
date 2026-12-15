"""Export d'une séquence Premiere Pro (format XML Final Cut Pro 7, importable via Fichier > Importer)."""
from __future__ import annotations

from pathlib import Path
from typing import Dict, List
from urllib.parse import quote
from xml.sax.saxutils import escape

from .probe import Clip
from .select import Extract


def _rate(clip: Clip):
    fps = clip.fps
    ntsc = abs(fps * 1001 / 1000 - round(fps * 1001 / 1000)) < 0.01 and clip.fps_den == 1001
    timebase = int(round(fps * 1001 / 1000)) if ntsc else int(round(fps))
    return timebase, "TRUE" if ntsc else "FALSE"


def _pathurl(p: Path) -> str:
    return "file://localhost" + quote(str(Path(p).resolve()))


def build_xml(extracts: List[Extract], clips: Dict[str, Clip], name: str, use_hq: bool = True) -> str:
    if not extracts:
        raise ValueError("Aucun extrait à exporter")
    first = clips[extracts[0].clip]
    tb, ntsc = _rate(first)
    width = (first.hq_width if use_hq and first.hq_width else first.width) or 1920
    height = (first.hq_height if use_hq and first.hq_height else first.height) or 1080

    files_done = set()
    vitems, aitems = [], []
    t = 0
    for i, e in enumerate(extracts, 1):
        c = clips[e.clip]
        media = c.hq_path if (use_hq and c.hq_path) else c.analysis_path
        ctb, cntsc = _rate(c)
        src_dur = int(round(c.duration * ctb))
        fin, fout = int(round(e.start * ctb)), int(round(e.end * ctb))
        dur = fout - fin
        fid = f"file-{c.name}"
        if fid in files_done:
            file_xml = f'<file id="{escape(fid)}"/>'
        else:
            files_done.add(fid)
            audio = (f"<audio><samplecharacteristics><depth>16</depth><samplerate>48000</samplerate>"
                     f"</samplecharacteristics><channelcount>{max(1, c.audio_channels)}</channelcount></audio>"
                     if c.audio_channels else "")
            file_xml = (
                f'<file id="{escape(fid)}"><name>{escape(Path(media).name)}</name>'
                f"<pathurl>{escape(_pathurl(media))}</pathurl>"
                f"<rate><timebase>{ctb}</timebase><ntsc>{cntsc}</ntsc></rate>"
                f"<duration>{src_dur}</duration>"
                f"<media><video><samplecharacteristics>"
                f"<width>{c.hq_width or c.width}</width><height>{c.hq_height or c.height}</height>"
                f"</samplecharacteristics></video>{audio}</media></file>"
            )
        label = f"{i:02d} {' + '.join(e.raisons)} ({e.score})"
        common = (
            f"<name>{escape(label)}</name><enabled>TRUE</enabled><duration>{src_dur}</duration>"
            f"<rate><timebase>{ctb}</timebase><ntsc>{cntsc}</ntsc></rate>"
            f"<start>{t}</start><end>{t + dur}</end><in>{fin}</in><out>{fout}</out>"
        )
        vitems.append(f'<clipitem id="v{i}">{common}{file_xml}</clipitem>')
        if c.audio_channels:
            aitems.append(
                f'<clipitem id="a{i}">{common}<file id="{escape(fid)}"/>'
                f"<sourcetrack><mediatype>audio</mediatype><trackindex>1</trackindex></sourcetrack></clipitem>"
            )
        t += dur

    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n<xmeml version="4">'
        f"<sequence id=\"seq-1\"><name>{escape(name)}</name><duration>{t}</duration>"
        f"<rate><timebase>{tb}</timebase><ntsc>{ntsc}</ntsc></rate>"
        "<media><video><format><samplecharacteristics>"
        f"<rate><timebase>{tb}</timebase><ntsc>{ntsc}</ntsc></rate>"
        f"<width>{width}</width><height>{height}</height>"
        "<pixelaspectratio>square</pixelaspectratio></samplecharacteristics></format>"
        f"<track>{''.join(vitems)}</track></video>"
        f"<audio><track>{''.join(aitems)}</track></audio></media></sequence></xmeml>\n"
    )

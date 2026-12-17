"""Ligne de commande Groove Cut.

  groovecut extraits /chemin/vers/event      -> propose les meilleurs extraits
  groovecut premiere selection.json /chemin/vers/event -> séquence Premiere depuis ta sélection
"""
from __future__ import annotations

import argparse
import json
from dataclasses import asdict
import shutil
import sys
import time
from pathlib import Path

from . import analyze as an
from . import capcut, premiere, reels, remplacer, report
from .probe import Clip, scan
from .select import DEFAULT_WEIGHTS, Extract, pick_extracts, score_event


def _check_ffmpeg():
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        sys.exit("ffmpeg est introuvable. Sur Mac : brew install ffmpeg")


def _scan(event: Path):
    """Inventaire des rushs ; les fichiers illisibles sont signalés au lieu de tout arrêter."""
    skipped = []
    clips = scan(event, skipped)
    for name, why in skipped:
        print(f"Ignoré : {name} ({why})", flush=True)
    return clips


def _analyze_all(clips, cache, verbose=False):
    feats, ok = {}, []
    t0 = time.time()
    for i, c in enumerate(clips, 1):
        if verbose:
            print(f"  [{i}/{len(clips)}] analyse {c.analysis_path.name} ({c.duration / 60:.1f} min)…", flush=True)
        try:
            feats[c.name] = an.analyze(c, cache, prog=(lambda p: print(f"    progression {p} %", flush=True)) if verbose else None)
            ok.append(c)
        except Exception as e:  # noqa: BLE001  fichier abîmé au milieu : on continue sans lui
            print(f"Ignoré : {c.analysis_path.name} (lecture impossible pendant l'analyse : {str(e)[:80]})", flush=True)
    if verbose:
        print(f"Analyse terminée en {time.time() - t0:.0f} s.")
    return ok, feats


def _order(extracts, clips):
    return sorted(extracts, key=lambda e: (clips[e.clip].creation_time, e.clip, e.start))


def cmd_extraits(a):
    _check_ffmpeg()
    event = Path(a.event).expanduser().resolve()
    out = Path(a.sortie).expanduser().resolve() if a.sortie else event / "groovecut"
    weights = dict(DEFAULT_WEIGHTS)
    for kv in a.poids or []:
        k, _, v = kv.partition("=")
        if k not in weights:
            sys.exit(f"Poids inconnu : {k} (possibles : {', '.join(weights)})")
        weights[k] = float(v)

    clips = _scan(event)
    if not clips:
        sys.exit(f"Aucun rush lisible trouvé dans {event}")
    total = sum(c.duration for c in clips)
    nprox = sum(c.is_proxy for c in clips)
    print(f"{len(clips)} rushs, {total / 60:.0f} min au total, {nprox} analysés sur proxy.")

    clips, feats = _analyze_all(clips, out / "cache", verbose=True)
    if not clips:
        sys.exit("Aucun rush n'a pu être analysé.")

    scores = score_event(clips, feats, weights)
    extracts = pick_extracts(clips, scores, n=a.n, min_len=a.duree_min, max_len=a.duree_max, gap=a.ecart,
                             per_clip=a.max_par_rush, weights=weights,
                             min_score=a.score_min)
    byname = {c.name: c for c in clips}
    extracts = _order(extracts, byname)
    out.mkdir(parents=True, exist_ok=True)
    (out / "extraits.json").write_text(
        json.dumps([e.to_dict() for e in extracts], ensure_ascii=False, indent=2), encoding="utf-8")
    page = report.build(extracts, out, title=event.name, previews=not a.sans_apercus)
    xml = out / "premiere_selects.xml"
    xml.write_text(premiere.build_xml(extracts, byname, name=f"{event.name} - selects"), encoding="utf-8")
    _synchro(clips, out)
    print(f"\n{len(extracts)} extraits proposés.")
    sans_hq = sorted({e.clip for e in extracts if not byname[e.clip].hq_path})
    if sans_hq:
        print(f"  Attention : {len(sans_hq)} rush(s) sans fichier HQ trouvé, la séquence pointe vers le proxy .LRF.")
    print(f"  Rapport à ouvrir : {page}")
    print(f"  Séquence Premiere : {xml}  (Fichier > Importer)")


def _synchro(clips, gc: Path) -> dict:
    """Multicam : cale les caméras entre elles par le son (refait seulement si les rushs ont changé)."""
    from . import multicam
    if not multicam.cameras(clips):
        return {}
    sig = sorted(f"{c.name}:{c.camera}:{round(c.duration, 1)}" for c in clips)
    old = multicam.lire(gc)
    if old.get("sig") == sig:
        return old
    print("Multicam : synchro des caméras par le son…", flush=True)
    mc = multicam.synchroniser(clips)
    mc["sig"] = sig
    gc.mkdir(parents=True, exist_ok=True)
    (gc / "multicam.json").write_text(json.dumps(mc, ensure_ascii=False, indent=1), encoding="utf-8")
    return mc


def cmd_multicam(a):
    event = Path(a.event).expanduser().resolve()
    clips = _scan(event)
    mc = _synchro(clips, event / "groovecut")
    print(json.dumps({k: v for k, v in mc.items() if k != "sig"}, ensure_ascii=False) if mc else "Une seule caméra.")


def cmd_premiere(a):
    event = Path(a.event).expanduser().resolve()
    clips = {c.name: c for c in _scan(event)}
    sel = json.loads(Path(a.selection).read_text(encoding="utf-8"))
    extracts = [Extract(clip=d["clip"], start=d["start"], end=d["end"], score=d["score"],
                        raisons=d["raisons"], source=d["source"], hq=d["hq"]) for d in sel]
    extracts = _order(extracts, clips)
    out = Path(a.sortie) if a.sortie else event / "groovecut" / "premiere_selection.xml"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(premiere.build_xml(extracts, clips, name=f"{event.name} - ma selection"), encoding="utf-8")
    print(f"Séquence Premiere : {out}")


def cmd_capcut(a):
    _check_ffmpeg()
    event = Path(a.event).expanduser().resolve()
    clips = {c.name: c for c in _scan(event)}
    src = Path(a.selection) if a.selection else event / "groovecut" / "extraits.json"
    if not src.exists():
        sys.exit(f"Introuvable : {src}. Lance d'abord : groovecut extraits \"{event}\"")
    sel = json.loads(src.read_text(encoding="utf-8"))
    extracts = [Extract(clip=d["clip"], start=d["start"], end=d["end"], score=d["score"],
                        raisons=d["raisons"], source=d["source"], hq=d["hq"]) for d in sel
                if d["clip"] in clips]
    extracts = _order(extracts, clips)
    out = Path(a.sortie) if a.sortie else event / "groovecut" / "capcut"
    print(f"Export de {len(extracts)} clips vers {out} ({'1080p léger' if a.leger else 'qualité HQ, sans réencodage'})")
    files = capcut.export(extracts, out, leger=a.leger)
    print(f"\n{len(files)} clips prêts. Dans CapCut : Importer > sélectionne tout le dossier {out}")


def cmd_reels(a):
    _check_ffmpeg()
    event = Path(a.event).expanduser().resolve()
    out = event / "groovecut"
    clips = _scan(event)
    if not clips:
        sys.exit(f"Aucun rush lisible trouvé dans {event}")
    print(f"{len(clips)} rushs. Analyse (instantanée si déjà faite)…")
    clips, feats = _analyze_all(clips, out / "cache")
    scores = score_event(clips, feats)
    extracts = pick_extracts(clips, scores, n=60, min_len=3.0, max_len=10.0, gap=6.0, per_clip=12)
    if not extracts:
        sys.exit("Aucun moment fort trouvé.")
    t0 = time.time()
    res = reels.make_reels(clips, scores, extracts, out / "reels", n_variants=a.variantes,
                           total=a.duree, son=a.son, son_debut=a.son_debut)
    print(f"\n{len(res)} Reels prêts en {time.time() - t0:.0f} s dans {out / 'reels'}")


def _load_event(event: Path):
    out = event / "groovecut"
    clips = _scan(event)
    if not clips:
        sys.exit(f"Aucun rush lisible trouvé dans {event}")
    clips, feats = _analyze_all(clips, out / "cache")
    scores = score_event(clips, feats)
    extracts = pick_extracts(clips, scores, n=60, min_len=3.0, max_len=10.0, gap=6.0, per_clip=12)
    if not extracts:
        sys.exit("Aucun moment fort trouvé.")
    return clips, scores, extracts


def _clip_to_dict(c: Clip) -> dict:
    d = asdict(c)
    d["analysis_path"] = str(c.analysis_path)
    d["hq_path"] = str(c.hq_path) if c.hq_path else None
    return d


def _clips_from_plan(plan: dict) -> dict:
    out = {}
    for name, d in plan["clips"].items():
        d = dict(d)
        d["analysis_path"] = Path(d["analysis_path"])
        d["hq_path"] = Path(d["hq_path"]) if d["hq_path"] else None
        out[name] = Clip(**d)
    return out


def _save_plan(plan: dict, path: Path, byname: dict) -> None:
    reels.vignettes(plan, byname, path.parent / "vignettes")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def cmd_plan(a):
    """Prépare un storyboard (sans rendu) dans <event>/groovecut/plan/plan.json."""
    _check_ffmpeg()
    event = Path(a.event).expanduser().resolve()
    clips, scores, extracts = _load_event(event)
    gc = event / "groovecut"

    def lire(name):
        try:
            return json.loads((gc / name).read_text(encoding="utf-8")) if (gc / name).exists() else []
        except ValueError:
            return []
    from . import multicam
    mc = _synchro(clips, gc)
    t0 = multicam.chronologie(clips, mc) if mc.get("ref") else {}
    plan = reels.plan_reel(clips, scores, extracts, total=a.duree, style=a.style, variante=a.variante,
                           son=a.son, son_debut=a.son_debut, fmt=a.format,
                           favoris=lire("favoris.json"), utilises=lire("utilises.json"), bannis=lire("bannis.json"),
                           angles=t0 or None)
    if t0:
        plan["multicam"] = {"t0": t0, "cameras": mc.get("cameras", []), "confiance": mc.get("confiance", {})}
    byname = {c.name: c for c in clips}
    plan["clips"] = {c.name: _clip_to_dict(c) for c in clips}  # tous : pour remplacer un plan par n'importe quel rush
    remplacer.ecrire_index(gc, plan["clips"], scores, extracts)
    plan["event"] = str(event)
    dst = Path(a.sortie) if a.sortie else event / "groovecut" / "plan" / "plan.json"
    _save_plan(plan, dst, byname)
    print(f"Storyboard prêt : {len(plan['plans'])} plans, {plan['bpm']} BPM -> {dst}")


MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre",
        "novembre", "décembre"]


def cmd_recap(a):
    """Récap de plusieurs events : un bloc par event dans l'ordre de l'année -> <dossier>/groovecut/plan/plan.json."""
    _check_ffmpeg()
    dossier = Path(a.dossier).expanduser().resolve()
    gc = dossier / "groovecut"
    clips, scores, extracts, favoris, bannis, groupes = [], {}, [], [], [], []
    vus = set()
    for ev in a.events:
        ev = Path(ev).expanduser().resolve()
        try:
            cl, sc, ex = _load_event(ev)
        except SystemExit as e:
            print(f"  {ev.name} ignoré : {e}")
            continue
        cl = [c for c in cl if c.name not in vus]  # un rush copié dans deux events ne compte qu'une fois
        if not cl:
            continue
        names = {c.name for c in cl}
        vus |= names
        clips += cl
        scores.update({k: v for k, v in sc.items() if k in names})
        extracts += [e for e in ex if e.clip in names]
        favoris += [f for f in _lire(ev / "groovecut", "favoris.json") if f.get("clip") in names]
        bannis += [b for b in _lire(ev / "groovecut", "bannis.json") if b.get("clip") in names]
        debut = min((c.creation_time for c in cl if c.creation_time), default="")
        date = f"{MOIS[int(debut[5:7]) - 1]} {debut[:4]}" if len(debut) >= 7 and debut[5:7].isdigit() else ""
        ph = []
        if not a.sans_photos:
            from . import photos
            try:
                ph = photos.pour_recap(ev)
            except Exception as e:  # noqa: BLE001  (une photo à problème ne bloque pas le récap)
                print(f"  {ev.name} : photos ignorées ({e})")
        groupes.append({"nom": ev.name, "date": date, "debut": debut, "chemin": str(ev), "clips": sorted(names),
                        "photos": ph})
    if not groupes:
        sys.exit("Aucun event analysé avec des moments forts.")
    groupes.sort(key=lambda g: g["debut"] or "9999")
    print(f"Récap de {len(groupes)} events : " + ", ".join(g["nom"] for g in groupes))
    plan = reels.plan_reel(clips, scores, extracts, total=a.duree, style=a.style, variante=a.variante,
                           son=a.son, son_debut=a.son_debut, fmt=a.format, favoris=favoris,
                           utilises=_lire(gc, "utilises.json"), bannis=bannis, groupes=groupes)
    plan["nom"] = "Récap"
    plan["clips"] = {c.name: _clip_to_dict(c) for c in clips}
    plan["event"] = str(dossier)
    plan["recap"] = [{"nom": g["nom"], "chemin": g["chemin"], "date": g["date"]} for g in groupes]
    remplacer.ecrire_index(gc, plan["clips"], scores, extracts)
    _save_plan(plan, gc / "plan" / "plan.json", {c.name: c for c in clips})
    print(f"Storyboard prêt : {len(plan['plans'])} plans, {plan['bpm']} BPM")


def cmd_photos(a):
    from . import photos
    d = photos.analyser(Path(a.event).expanduser().resolve(),
                        prog=lambda i, n: print(f"  photo [{i + 1}/{n}]", flush=True) if i % 5 == 0 else None)
    print(f"{len(d['items'])} photo(s)")


def cmd_retoucher(a):
    path = Path(a.plan)
    plan = json.loads(path.read_text(encoding="utf-8"))
    byname = _clips_from_plan(plan)
    reels.edit_plan(plan, byname, a.case, a.action)
    _save_plan(plan, path, byname)
    print("ok")


def _lire(gc: Path, name: str) -> list:
    try:
        return json.loads((gc / name).read_text(encoding="utf-8")) if (gc / name).exists() else []
    except ValueError:
        return []


def cmd_candidats(a):
    """Extraits de remplacement pour une case, classés par compatibilité -> plan/candidats.json."""
    path = Path(a.plan)
    plan = json.loads(path.read_text(encoding="utf-8"))
    gc = Path(plan["event"]) / "groovecut"
    info, z = remplacer.lire_index(gc)
    ex = _lire(gc, "utilises.json") + [dict(m, dur=m["end"] - m["start"]) for m in _lire(gc, "bannis.json")]
    if a.tous:  # tous les extraits de l'event, images à la demande (api/strip)
        ban = [dict(m, dur=m["end"] - m["start"]) for m in _lire(gc, "bannis.json")]
        out = remplacer.candidats(plan, info, z, a.case, None, exclus=_lire(gc, "utilises.json"), tous=True)
        out = [c for c in out if not any(b["clip"] == c["clip"] and b["start"] < c["start"] + c["dur"] and c["start"] < b["start"] + b["dur"] for b in ban)]
        (path.parent / "candidats_tous.json").write_text(json.dumps({"case": a.case, "energie": round(remplacer.energie_case(plan, a.case), 2), "candidats": out}, ensure_ascii=False), encoding="utf-8")
        print(f"{len(out)} extraits")
        return
    out = remplacer.candidats(plan, info, z, a.case, path.parent / "candidats", exclus=ex)
    for f in (path.parent / "candidats").glob("*.jpg"):  # on ne garde que les images de cette liste
        if str(f) not in {c["strip"] for c in out}:
            f.unlink()
    (path.parent / "candidats.json").write_text(json.dumps({"case": a.case, "energie": round(remplacer.energie_case(plan, a.case), 2), "candidats": out}, ensure_ascii=False),
                                                encoding="utf-8")
    print(f"{len(out)} extraits proposés")


def cmd_bande(a):
    """Une image par seconde d'un rush -> groovecut/bandes/<rush>/ et plan/bande.json."""
    path = Path(a.plan)
    plan = json.loads(path.read_text(encoding="utf-8"))
    gc = Path(plan["event"]) / "groovecut"
    info, z = remplacer.lire_index(gc)
    if a.clip not in info["clips"]:
        sys.exit("Rush inconnu.")
    out = remplacer.bande(info, z, a.clip, gc / "bandes", plan=plan, exclus=_lire(gc, "utilises.json"))
    (path.parent / "bande.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print(f"{len(out['images'])} images")


def cmd_remplacer(a):
    path = Path(a.plan)
    plan = json.loads(path.read_text(encoding="utf-8"))
    gc = Path(plan["event"]) / "groovecut"
    info, z = remplacer.lire_index(gc)
    for n, d in info["clips"].items():
        plan["clips"].setdefault(n, d)
    byname = _clips_from_plan(plan)
    if a.clip not in byname:
        sys.exit("Rush inconnu.")
    remplacer.remplacer(plan, byname, z, a.case, a.clip, a.t, libre=a.exact)
    _save_plan(plan, path, byname)
    print("ok")


def cmd_tri(a):
    """Analyse (si besoin) et liste les meilleurs moments de l'event pour les trier avant le montage."""
    _check_ffmpeg()
    event = Path(a.event).expanduser().resolve()
    clips, scores, extracts = _load_event(event)
    gc = event / "groovecut"
    remplacer.ecrire_index(gc, {c.name: _clip_to_dict(c) for c in clips}, scores, extracts)
    info, z = remplacer.lire_index(gc)
    out = remplacer.tri(info, z, gc / "tri", n=a.n)
    (gc / "tri.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print(f"{len(out)} moments à trier -> {gc / 'tri.json'}")


def cmd_rendu(a):
    _check_ffmpeg()
    path = Path(a.plan)
    plan = json.loads(path.read_text(encoding="utf-8"))
    byname = _clips_from_plan(plan)
    if a.apercu:
        out = path.parent / "apercu.mp4"
    else:
        rdir = Path(plan["event"]) / "groovecut" / "reels"
        stamp = time.strftime("%Y%m%d-%H%M%S")
        tag = "_16x9" if plan.get("format") == "16:9" else ""
        out = Path(a.sortie) if a.sortie else rdir / f"reel_{plan['label']}{tag}_{stamp}.mp4"
    t0 = time.time()
    info = reels.render_plan(plan, byname, out, apercu=a.apercu)
    if not a.apercu:  # garde le storyboard exact de ce rendu (sert à ne pas réutiliser ses moments)
        side = out.parent / ".plans"
        side.mkdir(parents=True, exist_ok=True)
        (side / (out.stem + ".json")).write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    print(f"-> {out} ({info['plans']} plans, {time.time() - t0:.0f} s)")


def cmd_couleur(a):
    """Règle la colorimétrie d'un storyboard (les vignettes sont refaites avec le nouveau rendu)."""
    from . import couleur
    path = Path(a.plan)
    plan = json.loads(path.read_text(encoding="utf-8"))
    cfg = dict(couleur.DEFAUT)
    cfg.update(plan.get("couleur") or {})
    cfg.update(json.loads(a.reglages))
    if cfg.get("look") not in couleur.LOOKS:
        cfg["look"] = "aucun"
    if cfg.get("lut") and not Path(cfg["lut"]).exists():
        cfg["lut"] = ""
    plan["couleur"] = cfg
    _save_plan(plan, path, _clips_from_plan(plan))
    print("ok")


def cmd_habiller(a):
    """Habille un Reel de la bibliothèque d'après les réglages enregistrés dans sa fiche .json."""
    _check_ffmpeg()
    from . import habillage
    fiche = Path(a.fiche)
    e = json.loads(fiche.read_text(encoding="utf-8"))
    src = fiche.with_name(e["fichier"])
    dst = fiche.with_name(src.stem + "_habille.mp4")
    t0 = time.time()
    habillage.habiller(str(src), str(dst), e.get("habillage", {}))
    e["habille"] = dst.name
    fiche.write_text(json.dumps(e, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"-> {dst} ({time.time() - t0:.0f} s)")


def main(argv=None):
    p = argparse.ArgumentParser(prog="groovecut", description="Propose des extraits à partir des rushs d'un event.")
    sub = p.add_subparsers(dest="cmd", required=True)

    e = sub.add_parser("extraits", help="analyse un dossier d'event et propose les meilleurs extraits")
    e.add_argument("event", help="dossier de l'event (proxys .LRF et/ou vidéos HQ, sous-dossiers acceptés)")
    e.add_argument("-n", type=int, default=30, help="nombre d'extraits (défaut 30)")
    e.add_argument("--duree-min", type=float, default=4.0, help="durée minimum d'un extrait en s (défaut 4)")
    e.add_argument("--duree-max", type=float, default=12.0, help="durée maximum d'un extrait en s (défaut 12)")
    e.add_argument("--ecart", type=float, default=10.0, help="écart minimum entre deux extraits d'un même rush (s)")
    e.add_argument("--max-par-rush", type=int, default=6, help="extraits max par rush (défaut 6)")
    e.add_argument("--score-min", type=float, default=0.0,
                   help="score minimum d'un extrait (défaut 0 ; baisse-le pour en avoir plus)")
    e.add_argument("--poids", nargs="*", metavar="SIGNAL=VALEUR",
                   help="ex. --poids drop=2 lumiere=0.3 (signaux : " + ", ".join(DEFAULT_WEIGHTS) + ")")
    e.add_argument("--sans-apercus", action="store_true", help="vignettes seulement, pas de mini-vidéos")
    e.add_argument("--sortie", help="dossier de sortie (défaut : <event>/groovecut)")
    e.set_defaults(func=cmd_extraits)

    s = sub.add_parser("premiere", help="crée une séquence Premiere à partir de selection.json")
    s.add_argument("selection")
    s.add_argument("event")
    s.add_argument("--sortie")
    s.set_defaults(func=cmd_premiere)

    k = sub.add_parser("capcut", help="exporte les extraits en clips HQ numérotés, à glisser dans CapCut")
    k.add_argument("event")
    k.add_argument("--selection", help="selection.json téléchargé depuis le rapport (défaut : tous les extraits)")
    k.add_argument("--leger", action="store_true", help="réencode en 1080p H.264 (plus fluide sur un petit Mac)")
    k.add_argument("--sortie")
    k.set_defaults(func=cmd_capcut)

    r = sub.add_parser("reels", help="fabrique des Reels 9:16 prêts à poster, calés sur la musique")
    r.add_argument("event")
    r.add_argument("--variantes", type=int, default=3, help="nombre de Reels (défaut 3)")
    r.add_argument("--duree", type=float, default=20.0, help="durée d'un Reel en s (15 à 30, défaut 20)")
    r.add_argument("--son", nargs="*", help="un ou plusieurs fichiers audio (un par Reel) à la place de la musique de l'event")
    r.add_argument("--son-debut", type=float, default=None, help="début forcé dans le son (s) ; sinon calé sur le drop")
    r.set_defaults(func=cmd_reels)

    pl = sub.add_parser("plan", help="prépare un storyboard de Reel sans le rendre (pour le modifier avant)")
    pl.add_argument("event")
    pl.add_argument("--style", choices=list(reels.STYLES), default="A", help="A best-of, B énergie, C ambiance")
    pl.add_argument("--duree", type=float, default=20.0)
    pl.add_argument("--variante", type=int, default=0, help="numéro de proposition (0, 1, 2…)")
    pl.add_argument("--format", choices=["9:16", "16:9"], default="9:16", help="9:16 Reel/TikTok ou 16:9 horizontal")
    pl.add_argument("--son", nargs="*")
    pl.add_argument("--son-debut", type=float, default=None)
    pl.add_argument("--sortie")
    pl.set_defaults(func=cmd_plan)

    rt = sub.add_parser("retoucher", help="modifie une case du storyboard")
    rt.add_argument("plan")
    rt.add_argument("case", type=int)
    rt.add_argument("action", choices=["changer", "retirer", "cadrage", "angle"])
    rt.set_defaults(func=cmd_retoucher)

    rd = sub.add_parser("rendu", help="rend un storyboard : --apercu (rapide) ou HD")
    rd.add_argument("plan")
    rd.add_argument("--apercu", action="store_true")
    rd.add_argument("--sortie")
    rd.set_defaults(func=cmd_rendu)

    rc = sub.add_parser("recap", help="récap de plusieurs events (ex. l'année), un bloc par event dans l'ordre")
    rc.add_argument("dossier", help="dossier de travail du récap (le storyboard y est rangé)")
    rc.add_argument("--events", nargs="+", required=True)
    rc.add_argument("--style", choices=list(reels.STYLES), default="A")
    rc.add_argument("--duree", type=float, default=60.0)
    rc.add_argument("--variante", type=int, default=0)
    rc.add_argument("--format", choices=["9:16", "16:9"], default="9:16")
    rc.add_argument("--son", nargs="*")
    rc.add_argument("--son-debut", type=float, default=None)
    rc.add_argument("--sans-photos", action="store_true", help="n'utiliser que les vidéos")
    rc.set_defaults(func=cmd_recap)
    pa = sub.add_parser("photos", help="repère et note les photos d'un event (pour le récap et le tri)")
    pa.add_argument("event")
    pa.set_defaults(func=cmd_photos)

    mu = sub.add_parser("multicam", help="cale les caméras d'un event entre elles grâce au son")
    mu.add_argument("event")
    mu.set_defaults(func=cmd_multicam)

    ca = sub.add_parser("candidats", help="extraits de remplacement pour une case, classés par compatibilité")
    ca.add_argument("plan")
    ca.add_argument("case", type=int)
    ca.add_argument("--tous", action="store_true", help="tous les extraits de l'event, déjà utilisés compris")
    ca.set_defaults(func=cmd_candidats)

    ba = sub.add_parser("bande", help="une image par seconde d'un rush (pour choisir un moment)")
    ba.add_argument("plan")
    ba.add_argument("clip")
    ba.set_defaults(func=cmd_bande)

    rp = sub.add_parser("remplacer", help="met un moment précis dans une case, recalé sur la musique")
    rp.add_argument("plan")
    rp.add_argument("case", type=int)
    rp.add_argument("clip")
    rp.add_argument("t", type=float)
    rp.add_argument("--exact", action="store_true", help="garde l'instant tel quel (pas de recherche autour)")
    rp.set_defaults(func=cmd_remplacer)

    tr = sub.add_parser("tri", help="liste les meilleurs moments de l'event pour les trier (★ / ✕) avant le montage")
    tr.add_argument("event")
    tr.add_argument("--n", type=int, default=40)
    tr.set_defaults(func=cmd_tri)

    co = sub.add_parser("couleur", help="règle la colorimétrie d'un storyboard (look, intensité, LUT…)")
    co.add_argument("plan")
    co.add_argument("reglages", help='JSON, ex. {"look": "club", "force": 2, "nettete": true}')
    co.set_defaults(func=cmd_couleur)

    hb = sub.add_parser("habiller", help="ajoute logo, accroche, nom de l'event et carton de fin à un Reel validé")
    hb.add_argument("fiche", help="fiche .json du Reel dans la bibliothèque")
    hb.set_defaults(func=cmd_habiller)

    a = p.parse_args(argv)
    a.func(a)


if __name__ == "__main__":
    main()

"""Groove Cut — l'app Mac : une petite interface locale (navigateur), sans Terminal.

Lancé par « Groove Cut.app ». N'utilise que la bibliothèque standard de Python : il installe
lui-même le reste (ffmpeg, numpy, OpenCV) au premier lancement, puis lance le pipeline.
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

VERSION = "0.18.0"
PORT = 8765
SUP = Path.home() / "Library" / "Application Support" / "GrooveCut"
CODE = SUP / "code"
VENV = SUP / "venv"
BIN = SUP / "bin"
REPO = "clubgroovefr-ui/VIDEOMONTAGE"
REF = "claude/project-thread-grlbw2"
FFMPEG_URL = "https://evermeet.cx/ffmpeg/{tool}-9.1.zip"
VIDEO_EXT = {".lrf", ".mp4", ".mov"}
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".aif", ".aiff", ".flac"}
SONS = Path.home() / "Music" / "Groove Cut Sons"
LIB = Path.home() / "Movies" / "Groove Cut Reels"
LOGO = SUP / "logo.png"
REGLAGES = SUP / "reglages.json"
REGLAGES_DEF = {"ville": "Lille", "compte": "", "dj": "", "fin_texte": "Groove Club · booking DJ",
                "sig_mot": "GROOVE CLUB", "sig_style": "video", "fin_mode": "carton"}
LUT = SUP / "luts" / "lut.cube"
FONTS_DIR = SUP / "fonts"
COULEUR_DEF = {"look": "club", "force": 2, "auto": True, "nettete": True, "bruit": False, "vignette": False, "lut": False}


def police_actuelle():
    if FONTS_DIR.exists():
        for f in sorted(FONTS_DIR.iterdir()):
            if f.suffix.lower() in (".otf", ".ttf", ".ttc"):
                return f
    return None


def couleur_args(c: dict) -> str:
    d = dict(c)
    d["lut"] = str(LUT) if c.get("lut") and LUT.exists() else ""
    return json.dumps(d)

STATE = {"etape": "pret", "tache": "", "message": "", "progress": 0.0, "event": "", "resultat": None,
         "erreur": "", "log": [], "maj": ""}
LOCK = threading.Lock()


def log(msg: str) -> None:
    with LOCK:
        STATE["log"] = (STATE["log"] + [msg])[-200:]
        STATE["message"] = msg


def notify(title: str, text: str) -> None:
    if sys.platform == "darwin":
        t = text.replace('"', "'")
        subprocess.run(["osascript", "-e", f'display notification "{t}" with title "{title}" sound name "Glass"'],
                       check=False)


def env_ok() -> bool:
    return (VENV / "bin" / "python").exists() and (BIN / "ffmpeg").exists() and (BIN / "ffprobe").exists()


def setup(progress_base=0.0, progress_span=0.15) -> None:
    """Installe ffmpeg et l'environnement Python (une seule fois)."""
    SUP.mkdir(parents=True, exist_ok=True)
    BIN.mkdir(exist_ok=True)
    for i, tool in enumerate(("ffmpeg", "ffprobe")):
        if shutil.which(tool) and not (BIN / tool).exists():
            os.symlink(shutil.which(tool), BIN / tool)
        if not (BIN / tool).exists():
            log(f"Installation : téléchargement de {tool}…")
            with urllib.request.urlopen(FFMPEG_URL.format(tool=tool), timeout=120) as r:
                data = r.read()
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                z.extract(tool, BIN)
            (BIN / tool).chmod(0o755)
        STATE["progress"] = progress_base + progress_span * (0.2 + 0.2 * i)
    py = VENV / "bin" / "python"
    if not py.exists():
        log("Installation : environnement Python…")
        subprocess.run([sys.executable, "-m", "venv", str(VENV)], check=True)
        subprocess.run([str(py), "-m", "pip", "install", "-q", "--upgrade", "pip"], check=False)
    if subprocess.run([str(py), "-c", "import numpy"], capture_output=True).returncode != 0:
        log("Installation : numpy…")
        subprocess.run([str(py), "-m", "pip", "install", "-q", "numpy>=1.20"], check=True)
    STATE["progress"] = progress_base + progress_span * 0.7
    ensure_pillow()
    if subprocess.run([str(py), "-c", "import cv2"], capture_output=True).returncode != 0:
        log("Installation : détection de visages (OpenCV)…")
        r = subprocess.run([str(py), "-m", "pip", "install", "-q", "--only-binary", ":all:",
                            "opencv-python-headless<5"], check=False)
        if r.returncode != 0:
            log("Détection de visages indisponible : le cadrage suivra le mouvement.")
    STATE["progress"] = progress_base + progress_span


def ensure_pillow() -> None:
    """Pillow sert à dessiner les textes et le logo de l'habillage."""
    py = VENV / "bin" / "python"
    if subprocess.run([str(py), "-c", "import PIL"], capture_output=True).returncode != 0:
        log("Installation : module d'habillage (Pillow)…")
        subprocess.run([str(py), "-m", "pip", "install", "-q", "--only-binary", ":all:", "pillow"], check=True)


def check_update() -> None:
    """Met à jour le code depuis GitHub si le repo est accessible publiquement. Silencieux sinon."""
    try:
        req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/commits/{REF}",
                                     headers={"Accept": "application/vnd.github+json", "User-Agent": "groovecut-app"})
        with urllib.request.urlopen(req, timeout=8) as r:
            sha = json.load(r)["sha"]
        mark = CODE / ".sha"
        if mark.exists() and mark.read_text().strip() == sha:
            STATE["maj"] = "à jour"
            return
        with urllib.request.urlopen(f"https://codeload.github.com/{REPO}/tar.gz/{sha}", timeout=60) as r:
            data = r.read()
        tmp = SUP / "code.new"
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        with tarfile.open(fileobj=io.BytesIO(data)) as t:
            for m in t.getmembers():
                parts = Path(m.name).parts
                if len(parts) < 2 or parts[1] != "groovecut" or m.issym() or m.islnk() or ".." in parts:
                    continue
                m.name = str(Path(*parts[1:]))
                t.extract(m, tmp)
        if all((tmp / "groovecut" / f).exists() for f in ("cli.py", "app_server.py", "app_ui.html")):
            shutil.rmtree(CODE / "groovecut", ignore_errors=True)
            CODE.mkdir(parents=True, exist_ok=True)
            shutil.move(str(tmp / "groovecut"), str(CODE / "groovecut"))
            mark.write_text(sha)
            STATE["maj"] = "mise à jour installée, redémarrage…"
            restart_when_idle()
        shutil.rmtree(tmp, ignore_errors=True)
    except Exception:
        STATE["maj"] = "pas de mise à jour automatique"


def _is_root(folder: Path) -> bool:
    return folder.parent == Path("/Volumes") or os.path.ismount(str(folder))


def _files(folder: Path):
    """Fichiers d'un event ; à la racine d'un disque, seulement ceux de la racine."""
    return folder.iterdir() if _is_root(folder) else folder.rglob("*")


def code_id() -> str:
    """Identifiant du code qui tourne : build de l'app + commit de la mise à jour."""
    b = (CODE / "BUILD").read_text().strip() if (CODE / "BUILD").exists() else "?"
    sha = (CODE / ".sha").read_text().strip()[:7] if (CODE / ".sha").exists() else ""
    return f"build {b}" + (f" · maj {sha}" if sha else "")


RUNNING_ID = ""


def restart_when_idle() -> None:
    """Relance le serveur sur le nouveau code dès qu'aucun traitement ne tourne (la page se reconnecte seule)."""
    def loop():
        while STATE["etape"] in ("travail", "installation") or QUEUE["marche"]:
            time.sleep(2)
        time.sleep(1)
        os.chdir(str(CODE))
        os.execve(sys.executable, [sys.executable, "-m", "groovecut.app_server"],
                  dict(os.environ, GROOVECUT_NO_BROWSER="1"))
    threading.Thread(target=loop, daemon=True).start()


def _rerr(e: Exception) -> str:
    return f"{e} (v{VERSION}, {RUNNING_ID})"


def count_rushs(folder: Path) -> int:
    n = 0
    try:
        for p in _files(folder):
            if p.suffix.lower() in VIDEO_EXT and "groovecut" not in p.parts and not p.name.startswith("._"):
                n += 1
                if n > 999:
                    break
    except (PermissionError, OSError):
        pass
    return n


EVENTS_META = SUP / "events.json"
_EV_CACHE = {"t": 0.0, "data": None}


def meta_events() -> dict:
    try:
        return json.loads(EVENTS_META.read_text(encoding="utf-8")) if EVENTS_META.exists() else {}
    except ValueError:
        return {}


def find_events(force: bool = False) -> list:
    """Events sur les disques branchés (et dossiers ajoutés) : un dossier de rushs, rangé ou non dans un dossier
    général (ex. VIDEO CAM). Les sous-dossiers caméra sont fusionnés, les autres sous-dossiers sont des sous-events."""
    from groovecut import rangement
    if not force and _EV_CACHE["data"] is not None and time.time() - _EV_CACHE["t"] < 20:
        return _EV_CACHE["data"]
    roots = [Path("/Volumes")] if Path("/Volumes").exists() else []
    extra = SUP / "dossiers.json"
    try:
        manual = json.loads(extra.read_text()) if extra.exists() else []
    except ValueError:
        manual = []
    meta = meta_events()
    found, seen = [], set()

    def add(chemin: str, nom: str, groupe: str = "", racine: bool = False):
        if chemin in seen:
            return
        seen.add(chemin)
        p = Path(chemin)
        try:
            r = rangement.resume(p) if not racine else {
                "rushs": count_rushs(p), "photos": 0, "panos": 0, "taille": 0, "date": "", "annee": "", "sans_proxy": 0,
                "analyse": (p / "groovecut" / "extraits.json").exists(), "reels": 0}
        except OSError:
            return
        if not r["rushs"]:
            return
        m = meta.get(chemin, {})
        found.append(dict(r, chemin=chemin, nom=nom + (" (racine du disque)" if racine else ""), groupe=groupe,
                          disque=p.parts[2] if len(p.parts) > 2 else "",
                          type=m.get("type") or rangement.type_defaut(groupe + " " + nom),
                          extraits=r["analyse"]))

    def add_dossier(d: Path):
        """Un dossier ajouté à la main : un event, ou un dossier qui range des events."""
        est = rangement._a_des_videos(d)
        if est:
            add(str(d), d.name)
        for e in rangement.lister(d, 4, d.name if est else "", est):
            add(e["chemin"], e["nom"], e["groupe"])

    for m in manual:
        try:
            add_dossier(Path(m))
        except OSError:
            pass
    for root in roots:
        try:
            disks = [d for d in root.iterdir() if d.is_dir() and not d.name.startswith(".")
                     and d.name not in ("Macintosh HD", "Recovery", "Preboot")]
        except OSError:
            continue
        for disk in disks:
            try:
                if any(f.is_file() and f.suffix.lower() in VIDEO_EXT and not f.name.startswith("._") for f in disk.iterdir()):
                    add(str(disk), disk.name, racine=True)  # rushs posés directement à la racine du disque
                for e in rangement.lister(disk, 4):
                    add(e["chemin"], e["nom"], e["groupe"])
            except (PermissionError, OSError):
                continue
    found.sort(key=lambda e: (e["date"] or "0000", e["nom"]), reverse=True)
    _EV_CACHE.update(t=time.time(), data=found)
    return found


def list_sons() -> list:
    SONS.mkdir(parents=True, exist_ok=True)
    return [{"nom": f.stem, "chemin": str(f)} for f in sorted(SONS.iterdir(), key=lambda f: f.name.lower())
            if f.is_file() and f.suffix.lower() in AUDIO_EXT and not f.name.startswith(".")]


def _env() -> dict:
    return dict(os.environ, PYTHONPATH=str(CODE), PATH=f"{BIN}:{os.environ.get('PATH', '')}", PYTHONUNBUFFERED="1")


def _gc(*args, on_line=None) -> None:
    """Lance une commande groovecut dans l'environnement installé ; lève une erreur lisible si elle échoue."""
    p = subprocess.Popen([str(VENV / "bin" / "python"), "-m", "groovecut"] + [str(a) for a in args],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=_env())
    EN_COURS["proc"] = p
    lines = []
    for line in p.stdout:
        line = line.rstrip()
        if not line:
            continue
        lines.append(line)
        if on_line:
            on_line(line)
    if p.wait() != 0:
        msg = [x for x in lines if "Error" not in x[:6]][-3:] or lines[-3:]
        raise RuntimeError(" / ".join(x.strip() for x in msg))


EN_COURS = {"proc": None}


def plan_path(event: str) -> Path:
    return Path(event) / "groovecut" / "plan" / "plan.json"


def _analyse_a_jour(event: Path) -> bool:
    ex = event / "groovecut" / "extraits.json"
    if not ex.exists():
        return False
    t = ex.stat().st_mtime
    try:
        for f in _files(event):
            if f.suffix.lower() in VIDEO_EXT and "groovecut" not in f.parts and f.stat().st_mtime > t:
                return False
    except OSError:
        pass
    return True


def _son_args(son: str) -> list:
    if son == "tous":
        files = [x["chemin"] for x in list_sons()]
        return ["--son"] + files if files else []
    return ["--son", son] if son else []


def run_preparer(event: str, duree: float, style: str, son: str, variante: int, fmt: str = "9:16") -> None:
    """Analyse (si besoin) puis prépare le storyboard. Aucun rendu vidéo."""
    try:
        with LOCK:
            STATE.update(etape="travail", tache="preparer", progress=0.0, event=event, resultat=None,
                         erreur="", log=[])
        if not env_ok():
            setup(0.0, 0.15)
        base = 0.15 if STATE["progress"] >= 0.15 else 0.0
        ignores = []

        def noter(line):
            line = line.strip()
            if line.startswith("Ignoré :") and line[9:] not in ignores:
                ignores.append(line[9:])
                return True
            return False
        if not _analyse_a_jour(Path(event)):
            log("Analyse des rushs…")

            cur = {"k": 1, "n": 1}

            def prog(line):
                if noter(line):
                    return
                m = re.search(r"\[(\d+)/(\d+)\]", line)
                if m:
                    k, n = int(m.group(1)), int(m.group(2))
                    cur.update(k=k, n=n)
                    STATE["progress"] = base + (0.8 - base) * (k - 1) / max(1, n)
                    log(f"Analyse {k}/{n}")
                m = re.search(r"progression (\d+) %", line)
                if m:
                    STATE["progress"] = base + (0.8 - base) * (cur["k"] - 1 + int(m.group(1)) / 100) / max(1, cur["n"])
                    log(f"Analyse {cur['k']}/{cur['n']} · {m.group(1)} %")
            _gc("extraits", event, on_line=prog)
        STATE["progress"] = max(STATE["progress"], 0.8)
        log("Préparation du storyboard…")
        _gc("plan", event, "--duree", duree, "--style", style, "--variante", variante, "--format", fmt,
            *_son_args(son),
            on_line=lambda line: noter(line) or log(line.strip()))
        log("Couleur…")
        _gc("couleur", plan_path(event), couleur_args(reglages().get("couleur") or COULEUR_DEF))
        with LOCK:
            STATE.update(etape="fini", progress=1.0, resultat={"plan": str(plan_path(event)), "ignores": ignores})
        log("Storyboard prêt.")
    except Exception as e:  # noqa: BLE001
        with LOCK:
            STATE.update(etape="erreur", erreur=_rerr(e))


RECAPS = SUP / "recaps"
LOT = {"stop": False}


def _cafe():
    if sys.platform == "darwin":  # pas de mise en veille pendant un long traitement (l'écran peut s'éteindre)
        try:
            return subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
        except OSError:
            return None
    return None


def run_lot(events: list) -> None:
    """Analyse plusieurs events à la suite (la nuit), sans mise en veille. S'arrête proprement entre deux events."""
    caf = _cafe()
    LOT["stop"] = False
    faits, rates = 0, []
    from groovecut import rangement
    lents = {}
    for ev in events:
        try:
            lents[ev] = rangement.resume(Path(ev))["sans_proxy"]
        except OSError:
            lents[ev] = 0
    events = sorted(events, key=lambda e: lents[e] > 0)  # sans proxy (lents) à la fin
    try:
        with LOCK:
            STATE.update(etape="travail", tache="lot", progress=0.0, event=f"{len(events)} events", resultat=None,
                         erreur="", log=[])
        if not env_ok():
            setup(0.0, 0.05)
        n = len(events)
        for i, ev in enumerate(events):
            if LOT["stop"]:
                log("Analyse arrêtée.")
                break
            nom = Path(ev).name

            cur = {"k": 1, "t": 1}

            def prog(line, i=i, nom=nom, cur=cur):
                m = re.search(r"\[(\d+)/(\d+)\]", line)
                if m:
                    cur.update(k=int(m.group(1)), t=int(m.group(2)))
                    STATE["progress"] = (i + (cur["k"] - 1) / max(1, cur["t"])) / n
                    log(f"{nom} ({i + 1}/{n}) : rush {cur['k']}/{cur['t']}" + (" · sans proxy, lent" if lents[ev] else ""))
                m = re.search(r"progression (\d+) %", line)
                if m:
                    p = int(m.group(1)) / 100
                    STATE["progress"] = (i + (cur["k"] - 1 + p) / max(1, cur["t"])) / n
                    log(f"{nom} ({i + 1}/{n}) : rush {cur['k']}/{cur['t']} · {m.group(1)} %" + (" · sans proxy, lent" if lents[ev] else ""))
            log(f"{nom} ({i + 1}/{n})…")
            try:
                _gc("extraits", ev, on_line=prog)
                faits += 1
            except Exception as e:  # noqa: BLE001  un event raté n'arrête pas les autres
                if LOT["stop"]:
                    log("Analyse arrêtée (le rush en cours sera refait la prochaine fois).")
                    break
                rates.append(f"{nom} : {e}")
            _EV_CACHE["data"] = None
        with LOCK:
            STATE.update(etape="fini", progress=1.0, resultat={"lot": faits, "rates": rates})
        log(f"{faits} event(s) analysé(s)" + (f", {len(rates)} en erreur" if rates else ""))
        notify("Groove Cut", f"Analyse terminée : {faits} event(s)" + (f", {len(rates)} en erreur" if rates else ""))
    except Exception as e:  # noqa: BLE001
        with LOCK:
            STATE.update(etape="erreur", erreur=_rerr(e))
    finally:
        if caf:
            caf.terminate()


def run_recap(nom: str, events: list, duree: float, style: str, son: str, variante: int, fmt: str,
              photos: bool = True) -> None:
    """Récap : analyse les events qui ne le sont pas encore, puis prépare le storyboard du récap."""
    dossier = RECAPS / (re.sub(r"[/:]+", "-", nom).strip() or "Récap")
    caf = _cafe()
    try:
        with LOCK:
            STATE.update(etape="travail", tache="preparer", progress=0.0, event=str(dossier), resultat=None,
                         erreur="", log=[])
        if not env_ok():
            setup(0.0, 0.1)
        dossier.mkdir(parents=True, exist_ok=True)
        todo = [e for e in events if not _analyse_a_jour(Path(e))]
        for i, ev in enumerate(todo):
            log(f"Analyse de {Path(ev).name} ({i + 1}/{len(todo)})…")
            _gc("extraits", ev)
            STATE["progress"] = 0.7 * (i + 1) / len(todo)
        _EV_CACHE["data"] = None
        log("Préparation du récap…")
        _gc("recap", dossier, "--events", *events, "--duree", duree, "--style", style, "--variante", variante,
            "--format", fmt, *_son_args(son), *([] if photos else ["--sans-photos"]), on_line=lambda line: log(line.strip()))
        log("Couleur…")
        _gc("couleur", plan_path(str(dossier)), couleur_args(reglages().get("couleur") or COULEUR_DEF))
        (dossier / "recap.json").write_text(json.dumps({"nom": nom, "events": events}, ensure_ascii=False),
                                            encoding="utf-8")
        with LOCK:
            STATE.update(etape="fini", progress=1.0, resultat={"plan": str(plan_path(str(dossier))), "ignores": []})
        log("Storyboard du récap prêt.")
    except Exception as e:  # noqa: BLE001
        with LOCK:
            STATE.update(etape="erreur", erreur=_rerr(e))
    finally:
        if caf:
            caf.terminate()


def run_tri(event: str) -> None:
    """Analyse (si besoin) puis liste les meilleurs moments à trier (★ / ✕) avant le montage."""
    try:
        with LOCK:
            STATE.update(etape="travail", tache="tri", progress=0.0, event=event, resultat=None, erreur="", log=[])
        if not env_ok():
            setup(0.0, 0.15)
        base = 0.15 if STATE["progress"] >= 0.15 else 0.0

        def prog(line):
            m = re.search(r"\[(\d+)/(\d+)\]", line)
            if m:
                k, n = int(m.group(1)), int(m.group(2))
                STATE["progress"] = base + (0.8 - base) * (k - 1) / max(1, n)
                log(f"Analyse {k}/{n}")
        if not _analyse_a_jour(Path(event)):
            log("Analyse des rushs…")
            _gc("extraits", event, on_line=prog)
        STATE["progress"] = max(STATE["progress"], 0.8)
        log("Images des meilleurs moments…")
        _gc("tri", event)
        with LOCK:
            STATE.update(etape="fini", progress=1.0, resultat={"tri": True})
        log("Moments prêts à trier.")
    except Exception as e:  # noqa: BLE001
        with LOCK:
            STATE.update(etape="erreur", erreur=_rerr(e))


def run_photos(event: str) -> None:
    """Repère et note les photos d'un event (pour le tri ★/✕ et le récap)."""
    try:
        with LOCK:
            STATE.update(etape="travail", tache="photos", progress=0.0, event=event, resultat=None, erreur="", log=[])
        if not env_ok():
            setup(0.0, 0.15)

        def prog(line):
            m = re.search(r"\[(\d+)/(\d+)\]", line)
            if m:
                STATE["progress"] = int(m.group(1)) / max(1, int(m.group(2)))
                log(f"Photo {m.group(1)}/{m.group(2)}")
        log("Lecture des photos…")
        _gc("photos", event, on_line=prog)
        with LOCK:
            STATE.update(etape="fini", progress=1.0, resultat={"photos": True})
        log("Photos prêtes à trier.")
    except Exception as e:  # noqa: BLE001
        with LOCK:
            STATE.update(etape="erreur", erreur=_rerr(e))


def photos_liste(event: str) -> dict:
    gc = Path(event) / "groovecut"
    try:
        d = json.loads((gc / "photos.json").read_text(encoding="utf-8")) if (gc / "photos.json").exists() else None
    except ValueError:
        d = None
    try:
        ch = json.loads((gc / "photos_choix.json").read_text(encoding="utf-8")) if (gc / "photos_choix.json").exists() else {}
    except ValueError:
        ch = {}
    from groovecut import rangement
    n = len(rangement.photos_event(Path(event)))
    if d is None:
        return {"analyse": False, "trouvees": n, "items": []}
    return {"analyse": True, "trouvees": n, "items": [
        {"i": i, "vignette": x["vignette"], "date": x["date"], "orient": x["orient"], "score": x["score"],
         "doublon": x.get("doublon", False), "fav": ch.get(x["src"]) == "fav", "ban": ch.get(x["src"]) == "ban",
         "nom": Path(x["src"]).name} for i, x in enumerate(d["items"])]}


def photo_choisir(event: str, i: int, action: str) -> None:
    gc = Path(event) / "groovecut"
    d = json.loads((gc / "photos.json").read_text(encoding="utf-8"))
    src = d["items"][i]["src"]
    f = gc / "photos_choix.json"
    ch = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    ch[src] = "" if ch.get(src) == action else action
    f.write_text(json.dumps({k: v for k, v in ch.items() if v}, ensure_ascii=False, indent=1), encoding="utf-8")


def _chev(m: dict, clip: str, a: float, b: float) -> bool:
    return m["clip"] == clip and a < m.get("end", m["start"] + m.get("dur", 2.0)) and b > m["start"]


def tri_liste(event: str) -> list:
    f = Path(event) / "groovecut" / "tri.json"
    if not f.exists():
        return []
    try:
        items = json.loads(f.read_text(encoding="utf-8"))
    except ValueError:
        return []
    favs, bans = moments_lire(event, "favoris.json"), moments_lire(event, "bannis.json")
    deja = moments_lire(event, "utilises.json")
    for m in items:
        m["fav"] = any(_chev(x, m["clip"], m["start"], m["end"]) for x in favs)
        m["ban"] = any(_chev(x, m["clip"], m["start"], m["end"]) for x in bans)
        m["deja"] = any(_chev(x, m["clip"], m["start"], m["end"]) for x in deja)
    return items


def tri_marquer(event: str, i: int, action: str) -> list:
    items = tri_liste(event)
    m = items[i]
    favs = [x for x in moments_lire(event, "favoris.json") if not _chev(x, m["clip"], m["start"], m["end"])]
    bans = [x for x in moments_lire(event, "bannis.json") if not _chev(x, m["clip"], m["start"], m["end"])]
    if action == "fav" and not m["fav"]:
        favs.append({"clip": m["clip"], "start": m["coeur"], "dur": 2.0})
    if action == "ban" and not m["ban"]:
        bans.append({"clip": m["clip"], "start": m["start"], "end": m["end"]})
    moments_ecrire(event, "favoris.json", favs)
    moments_ecrire(event, "bannis.json", bans)
    return tri_liste(event)


def run_hd(event: str, plan=None, quiet: bool = False) -> str:
    """Rend en HD le storyboard actuel (ou celui donné) et seulement lui. Retourne le chemin du Reel."""
    plan = plan or plan_path(event)
    try:
        with LOCK:
            STATE.update(etape="travail", tache="hd", progress=0.02, event=event, resultat=None, erreur="", log=[])
        log("Rendu HD…")
        out = []

        def prog(line):
            m = re.search(r"\[(\d+)/(\d+)\]", line)
            if m:
                k, n = int(m.group(1)), int(m.group(2))
                STATE["progress"] = 0.95 * k / max(1, n)
                log(f"Rendu HD : plan {k}/{n}")
            elif line.startswith("->"):
                out.append(line[2:].split(" (")[0].strip())
        _gc("rendu", plan, on_line=prog)
        reel = out[-1] if out else ""
        with LOCK:
            STATE.update(etape="fini", progress=1.0, resultat={"reel": reel, "dossier": str(Path(reel).parent)})
        log("Reel HD prêt !")
        if not quiet:
            notify("Groove Cut", f"Ton Reel HD est prêt ({Path(event).name})")
        return reel
    except Exception as e:  # noqa: BLE001
        with LOCK:
            STATE.update(etape="erreur", erreur="rendu HD : " + _rerr(e))
        if not quiet:
            notify("Groove Cut", "Problème pendant le rendu HD, ouvre l'app pour voir le détail.")
        raise


# --- File d'attente HD : on prépare plusieurs Reels, le Mac les rend un par un (même la nuit). ---
FILE = SUP / "file.json"
QLOCK = threading.Lock()
QUEUE = {"marche": False}


def file_lire() -> list:
    try:
        return json.loads(FILE.read_text(encoding="utf-8")) if FILE.exists() else []
    except ValueError:
        return []


def file_ecrire(items: list) -> None:
    SUP.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(FILE)


def file_ajouter(event: str) -> dict:
    src = plan_path(event)
    p = json.loads(src.read_text(encoding="utf-8"))
    dest = src.parent / "file"
    dest.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    snap = dest / f"{stamp}_{p['label']}.json"
    shutil.copy2(src, snap)  # instantané : tu peux continuer à modifier le storyboard
    item = {"id": snap.stem, "plan": str(snap), "event": event, "nom": p["nom"], "duree": p["duree"], "format": p.get("format", "9:16"),
            "plans": len(p["plans"]), "statut": "attente", "reel": "", "erreur": "", "ajoute": time.strftime("%H:%M")}
    with QLOCK:
        items = file_lire()
        items.append(item)
        file_ecrire(items)
    return item


def file_maj(id_: str, **kw) -> None:
    with QLOCK:
        items = file_lire()
        for it in items:
            if it["id"] == id_:
                it.update(kw)
        file_ecrire(items)


def run_file() -> None:
    """Rend tous les Reels en attente, l'un après l'autre ; chacun est ajouté à la bibliothèque."""
    caf = None
    if sys.platform == "darwin":  # empêche la mise en veille pendant la file (l'écran peut s'éteindre)
        try:
            caf = subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
        except OSError:
            caf = None
    faits, rates = 0, 0
    try:
        while True:
            items = [i for i in file_lire() if i["statut"] == "attente"]
            if not items or not QUEUE["marche"]:
                break
            it = items[0]
            file_maj(it["id"], statut="en cours")
            try:
                reel = run_hd(it["event"], it["plan"], quiet=True)
                e = valider(reel)
                file_maj(it["id"], statut="fait", reel=reel, biblio=e["id"])
                faits += 1
            except Exception as ex:  # noqa: BLE001
                file_maj(it["id"], statut="erreur", erreur=str(ex)[:300])
                rates += 1
    finally:
        QUEUE["marche"] = False
        if caf:
            caf.terminate()
    if faits or rates:
        notify("Groove Cut", f"File terminée : {faits} Reel(s) HD dans ta bibliothèque" + (f", {rates} en erreur" if rates else ""))


def _nom_rush(n: str) -> str:
    """DJI_20261122001017_0355_D(_CAMB) -> 0355, le numéro affiché par le Pocket."""
    m = re.search(r"_(\d{4})_[A-Z](?:_|$)", n)
    return m.group(1) if m else n[-4:]


def plan_public(event: str):
    f = plan_path(event)
    if not f.exists():
        return None
    p = json.loads(f.read_text(encoding="utf-8"))
    ap = f.parent / "apercu.mp4"
    favs = moments_lire(event, "favoris.json")
    deja = moments_lire(event, "utilises.json")

    chx = {}

    def est(lst, x):
        if x.get("photo"):
            ev = x.get("photo_event") or event
            if ev not in chx:
                f = Path(ev) / "groovecut" / "photos_choix.json"
                try:
                    chx[ev] = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
                except ValueError:
                    chx[ev] = {}
            return chx[ev].get(x["photo"]) == "fav"
        return any(m["clip"] == x["clip"] and abs(m["start"] - x["start"]) < 1.0 for m in lst)
    return {"nom": p["nom"], "style": p["style"], "duree": p["duree"], "variante": p["variante"],
            "bpm": p["bpm"], "son": Path(p["son"]["src"]).stem if p["son"]["externe"] else "",
            "reserve": len(p["reserve"]), "parties": len(p.get("sections") or [1]),
            "apercu": str(ap) if ap.exists() and ap.stat().st_mtime >= f.stat().st_mtime else "",
            "plans": [{"type": x["type"], "a": x["a"], "b": x["b"], "mode": x.get("mode"),
                       "vignette": x.get("vignette", ""), "rush": _nom_rush(x["clip"]), "clip": x["clip"],
                       "cam": ((p.get("clips") or {}).get(x["clip"]) or {}).get("camera") or ("Principale" if p.get("multicam") else ""), "partie": x.get("partie", 0), "favori": est(favs, x),
                       "photo": bool(x.get("photo")), "forme": x.get("forme", "")} for x in p["plans"]],
            "format": p.get("format", "9:16"), "favoris": len(favs), "deja": len(deja),
            "titres": p.get("titres") or [], "recap": [r["nom"] for r in p.get("recap") or []],
            "multicam": (p.get("multicam") or {}).get("cameras") or [],
            "couleur": dict(COULEUR_DEF, **{k: v for k, v in (p.get("couleur") or {}).items() if k != "lut"},
                            lut=bool((p.get("couleur") or {}).get("lut")))}


PLAN_LOCK = threading.Lock()


def moments_lire(event: str, name: str) -> list:
    f = Path(event) / "groovecut" / name
    try:
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
    except ValueError:
        return []


def moments_ecrire(event: str, name: str, items: list) -> None:
    f = Path(event) / "groovecut" / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")


def favori_basculer(event: str, k: int) -> bool:
    p = json.loads(plan_path(event).read_text(encoding="utf-8"))
    x = p["plans"][k]
    if x.get("photo"):  # photo : ★ dans les choix de photos de son event
        ev = x.get("photo_event") or event
        f = Path(ev) / "groovecut" / "photos_choix.json"
        ch = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        on = ch.get(x["photo"]) != "fav"
        ch[x["photo"]] = "fav" if on else ""
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({a: b for a, b in ch.items() if b}, ensure_ascii=False, indent=1), encoding="utf-8")
        return on
    favs = moments_lire(event, "favoris.json")
    keep = [m for m in favs if not (m["clip"] == x["clip"] and abs(m["start"] - x["start"]) < 1.0)]
    on = len(keep) == len(favs)
    if on:
        keep.append({"clip": x["clip"], "start": x["start"], "dur": round(x["b"] - x["a"], 3)})
    moments_ecrire(event, "favoris.json", keep)
    return on


# --- Import direct d'une carte SD / d'un Pocket 3 branché ---
IMPORT_EXT = {".mp4", ".mov", ".lrf", ".aac"}
VOLUMES = Path("/Volumes")


def _volumes() -> list:
    if not VOLUMES.exists():
        return []
    out = []
    for d in sorted(VOLUMES.iterdir()):
        if d.is_dir() and not d.name.startswith(".") and d.name not in ("Macintosh HD", "Recovery", "Preboot"):
            out.append(d)
    return out


def _date_event(name: str) -> str:
    """DJI_20261122001017_... -> 2026-11-21 : avant 8 h du matin, c'est la soirée de la veille."""
    m = re.match(r"DJI_(\d{4})(\d{2})(\d{2})(\d{2})", name)
    if not m:
        return time.strftime("%Y-%m-%d")
    import datetime
    d = datetime.datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)))
    if d.hour < 8:
        d -= datetime.timedelta(days=1)
    return d.strftime("%Y-%m-%d")


def carte_fichiers(vol: Path) -> list:
    dcim = vol / "DCIM"
    if not dcim.is_dir():
        return []
    files = []
    try:
        for f in dcim.rglob("*"):
            if f.is_file() and not f.name.startswith(".") and f.suffix.lower() in IMPORT_EXT:
                files.append(f)
    except OSError:
        pass
    return sorted(files)


def cartes() -> list:
    out = []
    for v in _volumes():
        files = carte_fichiers(v)
        vids = [f for f in files if f.suffix.lower() in (".mp4", ".mov")]
        if not vids:
            continue
        dates = sorted({_date_event(f.name) for f in vids})
        brutes = sorted({f"{m.group(1)}-{m.group(2)}-{m.group(3)}" for m in
                         (re.search(r"_(\d{4})(\d{2})(\d{2})\d{6}_", f.name) for f in vids) if m})
        out.append({"nom": v.name, "chemin": str(v), "rushs": len(vids), "jours": sorted(set(dates) | set(brutes)),
                    "taille": sum(f.stat().st_size for f in files), "dates": dates,
                    "proxys": sum(1 for f in files if f.suffix.lower() == ".lrf")})
    return out


_RANG = {"t": 0.0, "data": []}


def rangements() -> list:
    """Dossiers qui rangent des events (ex. DD ESCU/VIDEO CAM) : la bonne destination pour un import."""
    from groovecut import rangement
    if time.time() - _RANG["t"] < 60:
        return _RANG["data"]
    out = []
    for v in _volumes():
        if (v / "DCIM").is_dir() or not os.access(str(v), os.W_OK):
            continue
        cands = []
        try:
            for d in sorted(v.iterdir()):
                if d.is_dir() and not rangement.ignore(d.name) and not d.name.startswith("."):
                    cands.append(d)
                    try:
                        cands += [x for x in sorted(d.iterdir()) if x.is_dir() and not rangement.ignore(x.name)]
                    except OSError:
                        pass
        except OSError:
            continue
        for d in cands:
            try:
                if rangement._a_des_videos(d):
                    continue
                n = sum(1 for x in d.iterdir() if x.is_dir() and not rangement.ignore(x.name) and rangement._a_des_videos(x))
                if n >= 3:
                    out.append({"nom": f"{v.name} › {d.name}", "chemin": str(d), "libre": shutil.disk_usage(str(d)).free,
                                "rangement": True})
            except OSError:
                continue
    _RANG.update(t=time.time(), data=out)
    return out


def destinations(exclure: str = "") -> list:
    out = [r for r in rangements() if not r["chemin"].startswith(exclure + "/")] if exclure else list(rangements())
    for v in _volumes():
        if str(v) == exclure or (v / "DCIM").is_dir() or not os.access(str(v), os.W_OK):
            continue
        try:
            libre = shutil.disk_usage(str(v)).free
        except OSError:
            continue
        out.append({"nom": v.name, "chemin": str(v), "libre": libre})
    home = Path.home() / "Movies" / "Groove Cut Rushs"
    try:
        out.append({"nom": "Mac (Vidéos › Groove Cut Rushs)", "chemin": str(home),
                    "libre": shutil.disk_usage(str(Path.home())).free})
    except OSError:
        pass
    return out


def run_import(carte: str, dest: str, nom: str, analyser: bool, ajout: bool = False, cam: str = "") -> None:
    """Copie les rushs (vidéo HQ, proxy .LRF, son .AAC des ralentis) à plat dans <dest>/<nom>.

    Rien n'est effacé de la carte. Un fichier déjà présent (même nom, même taille) n'est pas recopié.
    """
    try:
        with LOCK:
            STATE.update(etape="travail", tache="import", progress=0.0, event=nom, resultat=None, erreur="", log=[])
        files = carte_fichiers(Path(carte))
        if not files:
            raise RuntimeError("aucun rush trouvé sur la carte")
        ev = Path(dest) / nom
        ev.mkdir(parents=True, exist_ok=True)
        dossier = ev / cam if cam else ev  # multicam : chaque carte dans son dossier caméra
        dossier.mkdir(parents=True, exist_ok=True)
        todo, deja = [], 0
        for f in files:
            t = dossier / f.name
            if t.exists() and t.stat().st_size == f.stat().st_size:
                deja += 1
                continue
            if t.exists():  # même nom, autre fichier (2e caméra) : on garde les deux
                t = dossier / f"{f.stem}_cam2{f.suffix}"
                if t.exists() and t.stat().st_size == f.stat().st_size:
                    deja += 1
                    continue
            todo.append((f, t))
        total = sum(f.stat().st_size for f, _ in todo)
        libre = shutil.disk_usage(str(ev)).free
        if total > libre - 2 * 1024 ** 3:
            raise RuntimeError(f"pas assez de place sur la destination : il faut {total / 1e9:.1f} Go, "
                               f"il reste {libre / 1e9:.1f} Go")
        log(f"Import de {len(todo)} fichiers ({total / 1e9:.1f} Go)" + (f", {deja} déjà présents" if deja else ""))
        done, t0 = 0, time.time()
        for i, (f, t) in enumerate(todo, 1):
            tmp = t.with_name("." + t.name + ".part")
            with open(f, "rb") as src, open(tmp, "wb") as dst:
                while True:
                    buf = src.read(8 << 20)
                    if not buf:
                        break
                    dst.write(buf)
                    done += len(buf)
                    el = time.time() - t0
                    STATE["progress"] = (0.9 if analyser else 1.0) * done / max(1, total)
                    reste = (total - done) / (done / el) if done and el > 1 else 0
                    STATE["message"] = (f"Copie {i}/{len(todo)} · {done / 1e9:.1f}/{total / 1e9:.1f} Go"
                                        + (f" · encore ~{reste / 60:.0f} min" if reste > 60 else ""))
            if tmp.stat().st_size != f.stat().st_size:
                tmp.unlink()
                raise RuntimeError(f"copie incomplète de {f.name} (carte retirée ?)")
            shutil.copystat(f, tmp)
            tmp.replace(t)
        log(f"Copie terminée : {len(todo)} fichiers dans {ev}")
        _EV_CACHE["data"] = None
        f_ = SUP / "dossiers.json"
        cur = json.loads(f_.read_text()) if f_.exists() else []
        if str(ev) not in cur:
            f_.write_text(json.dumps([str(ev)] + cur))
        r = reglages()
        if not ajout:
            r["import_dest"] = dest
        REGLAGES.write_text(json.dumps(r, ensure_ascii=False), encoding="utf-8")
        with LOCK:
            STATE.update(etape="fini", progress=1.0, event=str(ev), resultat={"event": str(ev), "copies": len(todo),
                                                                             "deja": deja, "analyser": analyser})
        notify("Groove Cut", f"Import terminé : {nom}. Tu peux éjecter la carte.")
        if analyser:
            run_preparer(str(ev), 20.0, "A", "", 0)
    except Exception as e:  # noqa: BLE001
        with LOCK:
            STATE.update(etape="erreur", erreur="import : " + _rerr(e))
        notify("Groove Cut", "Problème pendant l'import, ouvre l'app pour voir le détail.")


def _sans_trace(fn, *a):
    try:
        fn(*a)
    except Exception:  # noqa: BLE001  l'erreur est déjà affichée dans l'app
        pass


def reglages() -> dict:
    r = dict(REGLAGES_DEF)
    if REGLAGES.exists():
        try:
            r.update(json.loads(REGLAGES.read_text(encoding="utf-8")))
        except ValueError:
            pass
    return r


def fiche(id_: str):
    if not id_ or "/" in id_ or ".." in id_ or not LIB.exists():
        return None
    for f in LIB.rglob(id_ + ".json"):
        return f
    return None


def entree(f: Path) -> dict:
    e = json.loads(f.read_text(encoding="utf-8"))
    e["id"] = f.stem
    e["chemin"] = str(f.with_name(e["fichier"]))
    e["chemin_habille"] = str(f.with_name(e["habille"])) if e.get("habille") and f.with_name(e["habille"]).exists() else ""
    e["dossier"] = str(f.parent)
    return e


def biblio() -> list:
    if not LIB.exists():
        return []
    out = []
    for f in LIB.rglob("*.json"):
        try:
            e = entree(f)
            if Path(e["chemin"]).exists():
                out.append(e)
        except (ValueError, KeyError, OSError):
            continue
    return sorted(out, key=lambda e: e.get("valide_le", ""), reverse=True)


def valider(reel: str) -> dict:
    src = Path(reel)
    if src.suffix.lower() != ".mp4" or not src.exists() or "groovecut" not in src.parts:
        raise ValueError("Reel introuvable")
    event = src.parents[2].name if len(src.parents) > 2 else "event"
    m = re.match(r"reel_([A-Z])_([^_]+)", src.stem)
    style = m.group(2) if m else ""
    stamp = time.strftime("%Y-%m-%d_%H%M%S")
    dest = LIB / event
    dest.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^\w\-]+", "-", f"{stamp}_{event}_{style}").strip("-")
    shutil.copy2(src, dest / (stem + ".mp4"))
    plan = {}
    pf = src.parent / ".plans" / (src.stem + ".json")
    if not pf.exists():
        pf = src.parents[1] / "plan" / "plan.json"
    if pf.exists():
        try:
            plan = json.loads(pf.read_text(encoding="utf-8"))
        except ValueError:
            pass
    if plan.get("plans") and plan.get("event"):  # ces moments ne reviendront plus dans les prochains montages
        deja = moments_lire(plan["event"], "utilises.json")
        deja += [{"clip": x["clip"], "start": x["start"], "dur": round(x["b"] - x["a"], 3), "reel": stem}
                 for x in plan["plans"] if x.get("clip")]
        moments_ecrire(plan["event"], "utilises.json", deja)
    e = {"fichier": stem + ".mp4", "event": event, "valide_le": time.strftime("%Y-%m-%d %H:%M"),
         "format": plan.get("format", "9:16"),
         "style": plan.get("nom", style), "duree": plan.get("duree"),
         "son": Path(plan["son"]["src"]).stem if plan.get("son", {}).get("externe") else "musique de l'event",
         "statut": {"insta": False, "tiktok": False}, "habille": "", "habillage": {}, "post": {},
         "titres": plan.get("titres") or []}
    (dest / (stem + ".json")).write_text(json.dumps(e, ensure_ascii=False, indent=1), encoding="utf-8")
    return entree(dest / (stem + ".json"))


def run_habiller(f: Path) -> None:
    try:
        with LOCK:
            STATE.update(etape="travail", tache="habiller", progress=0.1, event=str(f), resultat=None,
                         erreur="", log=[])
        ensure_pillow()
        log("Habillage en cours…")
        STATE["progress"] = 0.3
        _gc("habiller", f, on_line=lambda line: log(line.strip()))
        with LOCK:
            STATE.update(etape="fini", progress=1.0, resultat={"id": f.stem})
        log("Habillage prêt !")
    except Exception as e:  # noqa: BLE001
        with LOCK:
            STATE.update(etape="erreur", erreur="habillage : " + _rerr(e))


def osa(script: str) -> str:
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    return r.stdout.strip()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path == "/":
            body = (Path(__file__).with_name("app_ui.html")).read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)
        elif u.path == "/api/ping":
            self._json({"ok": True, "version": VERSION, "code": RUNNING_ID, "etape": STATE["etape"]})
        elif u.path == "/api/state":
            with LOCK:
                self._json(dict(STATE, version=VERSION, code=RUNNING_ID, installe=env_ok()))
        elif u.path == "/api/events":
            self._json(find_events(q.get("frais") == "1"))
        elif u.path == "/api/event_type":
            meta = meta_events()
            ch = q.get("event", "")
            meta.setdefault(ch, {})["type"] = q.get("type") if q.get("type") in ("perso", "cache") else "event"
            SUP.mkdir(parents=True, exist_ok=True)
            EVENTS_META.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
            _EV_CACHE["data"] = None
            self._json({"ok": True})
        elif u.path == "/api/choisir":
            path = osa('POSIX path of (choose folder with prompt "Choisis un event, ou ton dossier qui range tous tes events (ex. VIDEO CAM)")')
            _EV_CACHE["data"] = None
            if path:
                f = SUP / "dossiers.json"
                SUP.mkdir(parents=True, exist_ok=True)
                cur = json.loads(f.read_text()) if f.exists() else []
                path = path.rstrip("/")
                if path not in cur:
                    f.write_text(json.dumps([path] + cur))
            self._json({"chemin": path})
        elif u.path == "/api/sons":
            self._json({"dossier": str(SONS), "sons": list_sons()})
        elif u.path == "/api/ajouter_son":
            out = osa('set L to choose file with prompt "Choisis un ou plusieurs sons (mp3, wav, m4a)" '
                      'with multiple selections allowed\nset R to ""\nrepeat with f in L\n'
                      'set R to R & POSIX path of f & linefeed\nend repeat\nreturn R')
            SONS.mkdir(parents=True, exist_ok=True)
            added = 0
            for line in out.splitlines():
                f = Path(line.strip())
                if f.is_file() and f.suffix.lower() in AUDIO_EXT:
                    shutil.copy2(f, SONS / f.name)
                    added += 1
            self._json({"ajoutes": added, "sons": list_sons()})
        elif u.path == "/api/ouvrir_sons":
            SONS.mkdir(parents=True, exist_ok=True)
            subprocess.run(["open", str(SONS)], check=False)
            self._json({"ok": True})
        elif u.path in ("/api/preparer", "/api/hd"):
            if QUEUE["marche"]:
                return self._json({"ok": False, "erreur": "la file d'attente HD tourne : mets-la en pause ou attends la fin"}, 409)
            if STATE["etape"] in ("travail", "installation"):
                msg = "un traitement est déjà en cours" if STATE["etape"] == "travail" else "installation en cours, patiente"
                return self._json({"ok": False, "erreur": msg}, 409)
            ev = q.get("event", "")
            if not ev or not Path(ev).is_dir():
                return self._json({"ok": False, "erreur": "dossier introuvable"}, 400)
            if u.path == "/api/hd":
                if not plan_path(ev).exists():
                    return self._json({"ok": False, "erreur": "prépare d'abord le montage"}, 400)
                threading.Thread(target=lambda: _sans_trace(run_hd, ev), daemon=True).start()
            else:
                style = q.get("style", "A") if q.get("style", "A") in ("A", "B", "C") else "A"
                threading.Thread(target=run_preparer, daemon=True, args=(
                    ev, min(120.0, max(10.0, float(q.get("duree", 20)))), style, q.get("son", ""), int(q.get("variante", 0)),
                    "16:9" if q.get("format") == "16:9" else "9:16")).start()
            self._json({"ok": True})
        elif u.path == "/api/lot":
            if q.get("action") in ("arreter", "maintenant"):
                LOT["stop"] = True
                if q.get("action") == "maintenant" and STATE.get("tache") == "lot" and EN_COURS["proc"]:
                    try:
                        EN_COURS["proc"].terminate()  # ffmpeg s'arrête avec lui ; les rushs finis restent en cache
                    except OSError:
                        pass
                return self._json({"ok": True})
            if QUEUE["marche"] or STATE["etape"] in ("travail", "installation"):
                return self._json({"ok": False, "erreur": "un traitement est déjà en cours"}, 409)
            try:
                evs = [e for e in json.loads(q.get("events", "[]")) if Path(e).is_dir()]
            except ValueError:
                evs = []
            if not evs:
                return self._json({"ok": False, "erreur": "aucun event à analyser"}, 400)
            threading.Thread(target=lambda: _sans_trace(run_lot, evs), daemon=True).start()
            self._json({"ok": True})
        elif u.path == "/api/recap":
            if QUEUE["marche"] or STATE["etape"] in ("travail", "installation"):
                return self._json({"ok": False, "erreur": "un traitement est déjà en cours"}, 409)
            try:
                evs = [e for e in json.loads(q.get("events", "[]")) if Path(e).is_dir()]
            except ValueError:
                evs = []
            if len(evs) < 2:
                return self._json({"ok": False, "erreur": "coche au moins 2 events"}, 400)
            style = q.get("style", "A") if q.get("style", "A") in ("A", "B", "C") else "A"
            nom = q.get("nom", "").strip()[:60] or "Récap"
            threading.Thread(target=lambda: _sans_trace(run_recap, nom, evs, min(180.0, max(20.0, float(q.get("duree", 60)))),
                                                        style, q.get("son", ""), int(q.get("variante", 0)),
                                                        "16:9" if q.get("format") == "16:9" else "9:16",
                                                        q.get("photos", "1") == "1"), daemon=True).start()
            self._json({"ok": True, "dossier": str(RECAPS / (re.sub(r"[/:]+", "-", nom).strip() or "Récap"))})
        elif u.path == "/api/recaps":
            out = []
            if RECAPS.exists():
                for d in sorted(RECAPS.iterdir()):
                    f = d / "recap.json"
                    if f.exists():
                        try:
                            out.append(dict(json.loads(f.read_text(encoding="utf-8")), dossier=str(d)))
                        except ValueError:
                            pass
            self._json({"recaps": out})
        elif u.path == "/api/plan":
            self._json({"plan": plan_public(q.get("event", "")), "lut_dispo": LUT.exists()})
        elif u.path in ("/api/retoucher", "/api/apercu"):
            ev = q.get("event", "")
            if not plan_path(ev).exists():
                return self._json({"ok": False, "erreur": "prépare d'abord le montage"}, 400)
            if STATE["etape"] == "travail":
                return self._json({"ok": False, "erreur": "un traitement est déjà en cours"}, 409)
            if not PLAN_LOCK.acquire(blocking=False):
                return self._json({"ok": False, "erreur": "patiente, modification en cours"}, 409)
            try:
                if u.path == "/api/retoucher":
                    act = q.get("action", "")
                    if act not in ("changer", "retirer", "cadrage", "angle"):
                        return self._json({"ok": False, "erreur": "action inconnue"}, 400)
                    _gc("retoucher", plan_path(ev), int(q.get("case", 0)), act)
                else:
                    _gc("rendu", plan_path(ev), "--apercu")
                self._json({"ok": True, "plan": plan_public(ev)})
            except Exception as e:  # noqa: BLE001
                self._json({"ok": False, "erreur": str(e)}, 500)
            finally:
                PLAN_LOCK.release()
        elif u.path in ("/api/candidats", "/api/bande", "/api/remplacer"):
            ev = q.get("event", "")
            if not plan_path(ev).exists():
                return self._json({"ok": False, "erreur": "prépare d'abord le montage"}, 400)
            if not (Path(ev) / "groovecut" / "index" / "index.json").exists():
                return self._json({"ok": False, "erreur": "storyboard d'une ancienne version : clique « Autre proposition » pour en refaire un"}, 400)
            if STATE["etape"] == "travail" and u.path == "/api/remplacer":
                return self._json({"ok": False, "erreur": "un traitement est déjà en cours"}, 409)
            if not PLAN_LOCK.acquire(blocking=False):
                return self._json({"ok": False, "erreur": "patiente, modification en cours"}, 409)
            try:
                pp = plan_path(ev)
                if u.path == "/api/candidats" and q.get("tous") == "1":
                    _gc("candidats", pp, int(q.get("case", 0)), "--tous")
                    self._json(dict(json.loads((pp.parent / "candidats_tous.json").read_text(encoding="utf-8")), ok=True))
                elif u.path == "/api/candidats":
                    _gc("candidats", pp, int(q.get("case", 0)))
                    self._json(dict(json.loads((pp.parent / "candidats.json").read_text(encoding="utf-8")), ok=True))
                elif u.path == "/api/bande":
                    _gc("bande", pp, q.get("clip", ""))
                    self._json(dict(json.loads((pp.parent / "bande.json").read_text(encoding="utf-8")), ok=True))
                else:
                    _gc("remplacer", pp, int(q.get("case", 0)), q.get("clip", ""), float(q.get("t", 0)),
                        *(["--exact"] if q.get("exact") == "1" else []))
                    self._json({"ok": True, "plan": plan_public(ev)})
            except Exception as e:  # noqa: BLE001
                self._json({"ok": False, "erreur": str(e)}, 500)
            finally:
                PLAN_LOCK.release()
        elif u.path == "/api/rushs":
            f = Path(q.get("event", "")) / "groovecut" / "index" / "index.json"
            if not f.exists():
                return self._json({"rushs": []})
            info = json.loads(f.read_text(encoding="utf-8"))
            rs = sorted(info["clips"].items(), key=lambda kv: (kv[1].get("creation_time") or "", kv[0]))
            self._json({"rushs": [{"clip": n, "rush": _nom_rush(n),
                                   "duree": round(c.get("duration") or 0), "heure": (c.get("creation_time") or "")[11:16],
                                   "ralenti": bool((c.get("extra") or {}).get("ralenti")), "camera": c.get("camera") or ""} for n, c in rs]})
        elif u.path == "/api/tri":
            ev = q.get("event", "")
            if q.get("lancer") == "1":
                if QUEUE["marche"] or STATE["etape"] in ("travail", "installation"):
                    return self._json({"ok": False, "erreur": "un traitement est déjà en cours"}, 409)
                if not ev or not Path(ev).is_dir():
                    return self._json({"ok": False, "erreur": "dossier introuvable"}, 400)
                threading.Thread(target=lambda: _sans_trace(run_tri, ev), daemon=True).start()
                return self._json({"ok": True})
            if "action" in q:
                try:
                    return self._json({"ok": True, "items": tri_marquer(ev, int(q.get("i", 0)), q["action"])})
                except (IndexError, ValueError) as e:
                    return self._json({"ok": False, "erreur": str(e)}, 400)
            self._json({"ok": True, "items": tri_liste(ev)})
        elif u.path == "/api/photos":
            ev = q.get("event", "")
            if not ev or not Path(ev).is_dir():
                return self._json({"ok": False, "erreur": "dossier introuvable"}, 400)
            if q.get("lancer") == "1":
                if QUEUE["marche"] or STATE["etape"] in ("travail", "installation"):
                    return self._json({"ok": False, "erreur": "un traitement est déjà en cours"}, 409)
                threading.Thread(target=lambda: _sans_trace(run_photos, ev), daemon=True).start()
                return self._json({"ok": True})
            if "action" in q and q["action"] in ("fav", "ban"):
                try:
                    photo_choisir(ev, int(q.get("i", 0)), q["action"])
                except (IndexError, ValueError, OSError) as e:
                    return self._json({"ok": False, "erreur": str(e)}, 400)
            self._json(dict(photos_liste(ev), ok=True))
        elif u.path == "/api/couleur":
            ev = q.get("event", "")
            if not plan_path(ev).exists():
                return self._json({"ok": False, "erreur": "prépare d'abord le montage"}, 400)
            if not PLAN_LOCK.acquire(blocking=False):
                return self._json({"ok": False, "erreur": "patiente, modification en cours"}, 409)
            try:
                c = {"look": q.get("look", "club"), "force": int(q.get("force", 2)),
                     **{k: q.get(k) == "1" for k in ("auto", "nettete", "bruit", "vignette", "lut")}}
                r = reglages()
                r["couleur"] = c
                SUP.mkdir(parents=True, exist_ok=True)
                REGLAGES.write_text(json.dumps(r, ensure_ascii=False), encoding="utf-8")
                _gc("couleur", plan_path(ev), couleur_args(c))
                self._json({"ok": True, "plan": plan_public(ev), "lut_dispo": LUT.exists()})
            except Exception as e:  # noqa: BLE001
                self._json({"ok": False, "erreur": str(e)}, 500)
            finally:
                PLAN_LOCK.release()
        elif u.path in ("/api/lut_importer", "/api/police_importer"):
            lut = u.path == "/api/lut_importer"
            prompt = ("Choisis le LUT .cube (ex. DJI D-Log M vers Rec.709)" if lut
                      else "Choisis ta police (fichier .otf ou .ttf, ex. CY Grotesk Grand Black)")
            path = osa(f'POSIX path of (choose file with prompt "{prompt}")')
            ok, nom = False, ""
            if path and Path(path).is_file():
                ext = Path(path).suffix.lower()
                if lut and ext == ".cube":
                    LUT.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, LUT)
                    ok, nom = True, Path(path).name
                elif not lut and ext in (".otf", ".ttf", ".ttc"):
                    FONTS_DIR.mkdir(parents=True, exist_ok=True)
                    for old in FONTS_DIR.iterdir():
                        old.unlink()
                    shutil.copy2(path, FONTS_DIR / Path(path).name)
                    ok, nom = True, Path(path).stem
            self._json({"ok": ok, "nom": nom})
        elif u.path == "/api/favori":
            ev = q.get("event", "")
            if not plan_path(ev).exists():
                return self._json({"ok": False, "erreur": "pas de storyboard"}, 400)
            try:
                on = favori_basculer(ev, int(q.get("case", 0)))
            except (IndexError, ValueError):
                return self._json({"ok": False, "erreur": "case inconnue"}, 400)
            self._json({"ok": True, "favori": on, "plan": plan_public(ev)})
        elif u.path == "/api/moments_reset":
            ev = q.get("event", "")
            if ev and Path(ev).is_dir():
                moments_ecrire(ev, "utilises.json", [])
            self._json({"ok": True, "plan": plan_public(ev) if ev else None})
        elif u.path == "/api/cartes":
            cs = cartes()
            r = reglages()
            ds = destinations(cs[0]["chemin"]) if cs else []
            defaut = r.get("import_dest", "")
            rg = [d["chemin"] for d in ds if d.get("rangement")]
            if not any(d["chemin"] == defaut for d in ds) or (defaut.startswith("/Volumes/") and defaut.count("/") == 2
                                                               and any(x.startswith(defaut + "/") for x in rg)):
                # pas de choix précédent, ou la racine d'un disque qui range ses events dans un dossier (VIDEO CAM)
                defaut = next((x for x in rg if x.startswith(defaut + "/")), rg[0] if rg else defaut)
            evs = []
            if cs:  # events existants de chaque destination (pour « ajouter à un event »)
                for e in find_events():
                    evs.append({"chemin": e["chemin"], "nom": (e["groupe"] + " › " if e["groupe"] else "") + e["nom"],
                                "date": e["date"], "rushs": e["rushs"], "cams": e.get("cams", [])})
            self._json({"cartes": cs, "destinations": ds, "defaut": defaut, "events": evs})
        elif u.path == "/api/importer":
            if STATE["etape"] in ("travail", "installation") or QUEUE["marche"]:
                return self._json({"ok": False, "erreur": "un traitement est en cours, réessaie à la fin"}, 409)
            carte, dest = q.get("carte", ""), q.get("dest", "")
            cible = q.get("cible", "")
            if cible:  # ajouter à un event existant (2e caméra, 2e jour)
                if not Path(cible).is_dir():
                    return self._json({"ok": False, "erreur": "event introuvable"}, 400)
                dest, nom = str(Path(cible).parent), Path(cible).name
            else:
                nom = re.sub(r"[/:\\]+", "-", q.get("nom", "").strip()).strip(". ")
            if not nom or not Path(carte, "DCIM").is_dir():
                return self._json({"ok": False, "erreur": "carte ou nom d'event manquant"}, 400)
            if not dest:
                return self._json({"ok": False, "erreur": "choisis où ranger les rushs"}, 400)
            cam = re.sub(r"[^\w \-]+", "", q.get("cam", "")).strip()[:20]
            threading.Thread(target=run_import, daemon=True, args=(carte, dest, nom, q.get("analyser") == "1",
                                                                   bool(cible), cam)).start()
            self._json({"ok": True})
        elif u.path == "/api/ejecter":
            c = q.get("carte", "")
            if c.startswith("/Volumes/") and Path(c, "DCIM").is_dir():
                r = subprocess.run(["diskutil", "eject", c], capture_output=True, text=True)
                return self._json({"ok": r.returncode == 0, "erreur": r.stderr.strip()})
            self._json({"ok": False, "erreur": "carte introuvable"})
        elif u.path == "/api/file":
            act = q.get("action", "")
            if act == "ajouter":
                ev = q.get("event", "")
                if not plan_path(ev).exists():
                    return self._json({"ok": False, "erreur": "prépare d'abord le montage"}, 400)
                file_ajouter(ev)
            elif act == "retirer":
                with QLOCK:
                    file_ecrire([i for i in file_lire() if not (i["id"] == q.get("id") and i["statut"] != "en cours")])
            elif act == "vider":
                with QLOCK:
                    file_ecrire([i for i in file_lire() if i["statut"] in ("attente", "en cours")])
            elif act == "lancer":
                if QUEUE["marche"]:
                    pass
                elif STATE["etape"] in ("travail", "installation"):
                    return self._json({"ok": False, "erreur": "un traitement est déjà en cours, réessaie à la fin"}, 409)
                else:
                    QUEUE["marche"] = True
                    threading.Thread(target=run_file, daemon=True).start()
            elif act == "pause":
                QUEUE["marche"] = False  # le Reel en cours se termine, la file s'arrête ensuite
            self._json({"ok": True, "marche": QUEUE["marche"], "items": file_lire()})
        elif u.path == "/api/valider":
            try:
                self._json({"ok": True, "entree": valider(q.get("reel", ""))})
            except (ValueError, OSError) as e:
                self._json({"ok": False, "erreur": str(e)}, 400)
        elif u.path == "/api/biblio":
            pol = police_actuelle()
            self._json({"dossier": str(LIB), "reels": biblio(), "logo": LOGO.exists(), "reglages": reglages(),
                        "police": pol.stem if pol else ""})
        elif u.path == "/api/biblio_maj":
            f = fiche(q.get("id", ""))
            if not f:
                return self._json({"ok": False, "erreur": "introuvable"}, 404)
            e = json.loads(f.read_text(encoding="utf-8"))
            k, v = q.get("k", ""), q.get("v", "")
            if k in ("insta", "tiktok"):
                e.setdefault("statut", {})[k] = v == "1"
            elif k in ("legende", "hashtags", "accroche"):
                e.setdefault("post", {})[k] = v
            else:
                return self._json({"ok": False, "erreur": "champ inconnu"}, 400)
            f.write_text(json.dumps(e, ensure_ascii=False, indent=1), encoding="utf-8")
            self._json({"ok": True, "entree": entree(f)})
        elif u.path == "/api/reglages":
            r = reglages()
            for k in ("ville", "compte", "dj", "fin_texte"):
                if k in q:
                    r[k] = q[k][:200]
            if any(k in q for k in ("ville", "compte", "dj", "fin_texte")):
                SUP.mkdir(parents=True, exist_ok=True)
                REGLAGES.write_text(json.dumps(r, ensure_ascii=False), encoding="utf-8")
            self._json(r)
        elif u.path == "/api/logo_importer":
            path = osa('POSIX path of (choose file with prompt "Choisis ton logo (PNG avec fond transparent, idéalement)")')
            ok = False
            if path and Path(path).is_file():
                SUP.mkdir(parents=True, exist_ok=True)
                if path.lower().endswith(".png"):
                    shutil.copy2(path, LOGO)
                else:
                    subprocess.run(["sips", "-s", "format", "png", path, "--out", str(LOGO)], capture_output=True)
                ok = LOGO.exists()
            self._json({"ok": ok})
        elif u.path == "/api/logo":
            if not LOGO.exists():
                return self._json({"erreur": "pas de logo"}, 404)
            body = LOGO.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        elif u.path == "/api/post":
            f = fiche(q.get("id", ""))
            if not f:
                return self._json({"erreur": "introuvable"}, 404)
            from groovecut.post import suggestions
            e, r = entree(f), reglages()
            self._json({"entree": e, "idees": suggestions(e["event"], r["ville"], dj=r["dj"], compte=r["compte"])})
        elif u.path == "/api/habiller":
            if STATE["etape"] in ("travail", "installation"):
                return self._json({"ok": False, "erreur": "un traitement est déjà en cours"}, 409)
            f = fiche(q.get("id", ""))
            if not f:
                return self._json({"ok": False, "erreur": "introuvable"}, 404)
            e = json.loads(f.read_text(encoding="utf-8"))
            fin = q.get("fin", "carton")
            pol = police_actuelle()
            e["habillage"] = {"logo": str(LOGO) if q.get("logo") == "1" and LOGO.exists() else "",
                              "accroche": q.get("accroche", "")[:120], "ligne": q.get("ligne", "")[:80],
                              "fin": fin == "carton", "fin_texte": q.get("fin_texte", "")[:80],
                              "fin_mode": fin, "signature": fin == "signature", "sig_mot": q.get("sig_mot", "")[:24],
                              "sig_style": "blanc" if q.get("sig_style") == "blanc" else "video",
                              "sig_police": str(pol) if pol else "",
                              "titres": e.get("titres", []) if q.get("titres", "1") == "1" else []}
            r = reglages()
            r.update(fin_mode=fin, sig_mot=e["habillage"]["sig_mot"] or r["sig_mot"], sig_style=e["habillage"]["sig_style"])
            REGLAGES.write_text(json.dumps(r, ensure_ascii=False), encoding="utf-8")
            f.write_text(json.dumps(e, ensure_ascii=False, indent=1), encoding="utf-8")
            threading.Thread(target=run_habiller, daemon=True, args=(f,)).start()
            self._json({"ok": True})
        elif u.path == "/api/strip":
            # bandeau de 4 images d'un extrait, fait à la demande et gardé (vue « Tous les extraits »)
            gc = Path(q.get("event", "")) / "groovecut"
            clip, st, d = q.get("clip", ""), float(q.get("start", 0)), max(0.5, float(q.get("dur", 1)))
            try:
                src = json.loads((gc / "index" / "index.json").read_text(encoding="utf-8"))["clips"][clip]["analysis_path"]
            except (OSError, ValueError, KeyError):
                return self._json({"erreur": "introuvable"}, 404)
            dst = gc / "plan" / "tous" / f"{re.sub(r'[^A-Za-z0-9_-]', '', clip)}_{int(st * 10)}_{int(d * 10)}.jpg"
            if not dst.exists():
                dst.parent.mkdir(parents=True, exist_ok=True)
                if src.lower().endswith(".lrf"):  # proxy léger : 4 images exactes, rapide
                    cmd = ["ffmpeg", "-v", "error", "-y", "-ss", f"{st:.2f}", "-t", f"{d:.2f}", "-i", src, "-map", "0:v:0",
                           "-vf", f"fps={4 / d:.4f},scale=128:-2,tile=4x1", "-frames:v", "1", "-q:v", "5", str(dst)]
                else:  # gros fichier sans proxy (HEVC 4K…) : 4 images clés seulement, sinon c'est très lent
                    cmd = ["ffmpeg", "-v", "error", "-y"]
                    for j in range(4):
                        cmd += ["-skip_frame", "nokey", "-ss", f"{st + d * j / 4:.2f}", "-i", src]
                    cmd += ["-filter_complex", ";".join(f"[{j}:v:0]scale=128:72,setsar=1[v{j}]" for j in range(4))
                            + ";[v0][v1][v2][v3]hstack=4", "-frames:v", "1", "-q:v", "5", str(dst)]
                try:
                    subprocess.run(cmd, env=_env(), check=False, timeout=40, capture_output=True)
                except subprocess.TimeoutExpired:
                    pass
            if not dst.exists():
                return self._json({"erreur": "image impossible"}, 500)
            body = dst.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "max-age=86400")
            self.end_headers()
            self.wfile.write(body)
        elif u.path == "/api/image":
            p = Path(q.get("p", ""))
            if p.suffix.lower() != ".jpg" or "groovecut" not in p.parts or not p.exists():
                return self._json({"erreur": "introuvable"}, 404)
            body = p.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "max-age=3600")
            self.end_headers()
            self.wfile.write(body)
        elif u.path == "/api/ouvrir":
            p = q.get("chemin", "")
            if p and Path(p).exists():
                subprocess.run(["open", p] if not q.get("reveler") else ["open", "-R", p], check=False)
            self._json({"ok": True})
        elif u.path == "/api/video":
            p = Path(q.get("p", ""))
            inlib = str(p.resolve()).startswith(str(LIB.resolve()) + os.sep)
            if p.suffix.lower() != ".mp4" or not ("groovecut" in p.parts or inlib) or not p.exists():
                return self._json({"erreur": "introuvable"}, 404)
            size = p.stat().st_size
            rng = self.headers.get("Range", "")
            start, end = 0, size - 1
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m:
                if m.group(1):
                    start = int(m.group(1))
                if m.group(2):
                    end = min(int(m.group(2)), size - 1)
            self.send_response(206 if m else 200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            if m:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            with open(p, "rb") as f:
                f.seek(start)
                left = end - start + 1
                try:
                    while left > 0:
                        chunk = f.read(min(1 << 16, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    pass
        elif u.path == "/api/quitter":
            self._json({"ok": True})
            threading.Thread(target=lambda: (time.sleep(0.3), os._exit(0)), daemon=True).start()
        else:
            self._json({"erreur": "inconnu"}, 404)


def main():
    global RUNNING_ID
    SUP.mkdir(parents=True, exist_ok=True)
    RUNNING_ID = code_id()
    items = file_lire()
    if any(i["statut"] == "en cours" for i in items):  # l'app a été quittée pendant un rendu
        for i in items:
            if i["statut"] == "en cours":
                i["statut"] = "attente"
        file_ecrire(items)
    threading.Thread(target=check_update, daemon=True).start()
    if not env_ok():
        def first():
            try:
                with LOCK:
                    STATE.update(etape="installation", progress=0.0)
                setup(0.0, 1.0)
                with LOCK:
                    STATE.update(etape="pret", progress=0.0, message="Installation terminée.")
                notify("Groove Cut", "Installation terminée, tu peux faire tes Reels.")
            except Exception as e:  # noqa: BLE001
                with LOCK:
                    STATE.update(etape="erreur", erreur=f"installation : {e}")
        threading.Thread(target=first, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    if not os.environ.get("GROOVECUT_NO_BROWSER"):
        threading.Timer(0.6, lambda: webbrowser.open(f"http://127.0.0.1:{PORT}/")).start()
    srv.serve_forever()


if __name__ == "__main__":
    main()

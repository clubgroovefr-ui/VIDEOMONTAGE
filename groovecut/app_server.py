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

VERSION = "0.7.0"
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

STATE = {"etape": "pret", "message": "", "progress": 0.0, "event": "", "resultat": None,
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
    STATE["progress"] = progress_base + progress_span * 0.8
    if subprocess.run([str(py), "-c", "import cv2"], capture_output=True).returncode != 0:
        log("Installation : détection de visages (OpenCV)…")
        r = subprocess.run([str(py), "-m", "pip", "install", "-q", "--only-binary", ":all:",
                            "opencv-python-headless<5"], check=False)
        if r.returncode != 0:
            log("Détection de visages indisponible : le cadrage suivra le mouvement.")
    STATE["progress"] = progress_base + progress_span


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
            STATE["maj"] = "mise à jour installée (relance l'app pour l'appliquer)"
        shutil.rmtree(tmp, ignore_errors=True)
    except Exception:
        STATE["maj"] = "pas de mise à jour automatique"


def count_rushs(folder: Path) -> int:
    n = 0
    try:
        for p in folder.rglob("*"):
            if p.suffix.lower() in VIDEO_EXT and "groovecut" not in p.parts and not p.name.startswith("._"):
                n += 1
                if n > 999:
                    break
    except (PermissionError, OSError):
        pass
    return n


def find_events() -> list:
    """Dossiers d'events sur les disques branchés : un dossier qui contient des rushs."""
    roots = [Path("/Volumes")] if Path("/Volumes").exists() else []
    extra = SUP / "dossiers.json"
    manual = json.loads(extra.read_text()) if extra.exists() else []
    events, seen = [], set()

    def add(p: Path):
        if str(p) in seen or not p.is_dir():
            return
        files = [f for f in p.iterdir() if f.is_file() and f.suffix.lower() in VIDEO_EXT and not f.name.startswith("._")]
        sub = [d for d in p.iterdir() if d.is_dir() and d.name.upper() in {"HQ", "PROXY"}]
        if files or sub:
            seen.add(str(p))
            out = p / "groovecut"
            events.append({"nom": p.name, "chemin": str(p), "disque": p.parts[2] if len(p.parts) > 2 else "",
                           "rushs": count_rushs(p),
                           "reels": len(list((out / "reels").glob("*.mp4"))) if (out / "reels").exists() else 0,
                           "extraits": (out / "extraits.html").exists()})

    for m in manual:
        try:
            add(Path(m))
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
                for d in sorted(disk.iterdir()):
                    if d.is_dir() and not d.name.startswith((".", "$")) and d.name != "groovecut":
                        add(d)
            except (PermissionError, OSError):
                continue
    return events


def list_sons() -> list:
    SONS.mkdir(parents=True, exist_ok=True)
    return [{"nom": f.stem, "chemin": str(f)} for f in sorted(SONS.iterdir(), key=lambda f: f.name.lower())
            if f.is_file() and f.suffix.lower() in AUDIO_EXT and not f.name.startswith(".")]


def run_job(event: str, duree: float, variantes: int, son: str) -> None:
    py = str(VENV / "bin" / "python")
    envv = dict(os.environ, PYTHONPATH=str(CODE), PATH=f"{BIN}:{os.environ.get('PATH', '')}",
                PYTHONUNBUFFERED="1")
    try:
        with LOCK:
            STATE.update(etape="travail", progress=0.0, event=event, resultat=None, erreur="", log=[])
        if not env_ok():
            setup(0.0, 0.15)
        base = 0.15 if STATE["progress"] >= 0.15 else 0.0
        # 1. Analyse + extraits
        log("Analyse des rushs…")
        p = subprocess.Popen([py, "-m", "groovecut", "extraits", event], stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, env=envv)
        for line in p.stdout:
            line = line.rstrip()
            m = re.search(r"\[(\d+)/(\d+)\]", line)
            if m:
                k, n = int(m.group(1)), int(m.group(2))
                STATE["progress"] = base + (0.55 - base) * (k - 1) / max(1, n)
                log(f"Analyse {k}/{n}")
            elif line:
                log(line.strip())
        if p.wait() != 0:
            raise RuntimeError("l'analyse a échoué : " + " / ".join(STATE["log"][-3:]))
        STATE["progress"] = 0.6
        # 2. Reels
        cmd = [py, "-m", "groovecut", "reels", event, "--duree", str(duree), "--variantes", str(variantes)]
        if son == "tous":
            import random
            files = [x["chemin"] for x in list_sons()]
            random.shuffle(files)
            if files:
                cmd += ["--son"] + files
        elif son:
            cmd += ["--son", son]
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=envv)
        done = 0
        for line in p.stdout:
            line = line.strip()
            if line.startswith("->"):
                done += 1
                STATE["progress"] = 0.6 + 0.4 * done / max(1, variantes)
            if line:
                log(line.replace("->", "Reel prêt :"))
        if p.wait() != 0:
            raise RuntimeError("la fabrication des Reels a échoué : " + " / ".join(STATE["log"][-3:]))
        out = Path(event) / "groovecut"
        with LOCK:
            STATE.update(etape="fini", progress=1.0, resultat={
                "reels": sorted(str(f) for f in (out / "reels").glob("*.mp4")),
                "dossier": str(out / "reels"), "extraits": str(out / "extraits.html"),
                "premiere": str(out / "premiere_selects.xml")})
        log("Terminé !")
        notify("Groove Cut", f"{len(STATE['resultat']['reels'])} Reels prêts pour {Path(event).name}")
    except Exception as e:  # noqa: BLE001
        with LOCK:
            STATE.update(etape="erreur", erreur=str(e))
        notify("Groove Cut", "Problème pendant le traitement, ouvre l'app pour voir le détail.")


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
            self._json({"ok": True, "version": VERSION})
        elif u.path == "/api/state":
            with LOCK:
                self._json(dict(STATE, version=VERSION, installe=env_ok()))
        elif u.path == "/api/events":
            self._json(find_events())
        elif u.path == "/api/choisir":
            path = osa('POSIX path of (choose folder with prompt "Choisis le dossier de l\'event")')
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
        elif u.path == "/api/lancer":
            if STATE["etape"] in ("travail", "installation"):
                msg = "un traitement est déjà en cours" if STATE["etape"] == "travail" else "installation en cours, patiente"
                return self._json({"ok": False, "erreur": msg}, 409)
            ev = q.get("event", "")
            if not ev or not Path(ev).is_dir():
                return self._json({"ok": False, "erreur": "dossier introuvable"}, 400)
            threading.Thread(target=run_job, daemon=True, args=(
                ev, float(q.get("duree", 20)), int(q.get("variantes", 3)), q.get("son", ""))).start()
            self._json({"ok": True})
        elif u.path == "/api/ouvrir":
            p = q.get("chemin", "")
            if p and Path(p).exists():
                subprocess.run(["open", p] if not q.get("reveler") else ["open", "-R", p], check=False)
            self._json({"ok": True})
        elif u.path == "/api/video":
            p = Path(q.get("p", ""))
            if p.suffix.lower() != ".mp4" or "reels" not in p.parts or not p.exists():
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
    SUP.mkdir(parents=True, exist_ok=True)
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

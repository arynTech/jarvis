"""Bajar un vídeo (YouTube y casi cualquier web de vídeo) con yt-dlp, de una vez.

Antes Jarvis lo hacía a mano con run_shell: se bajaba yt-dlp a su carpeta temporal, lo lanzaba y luego miraba si
había acabado (8 pasos con el modelo pro y casi 6 minutos para un vídeo de hora y media). Aquí es una herramienta:
- yt-dlp va instalado en el entorno de Jarvis (yt-dlp[default], con su solucionador de JavaScript) y usa node:
  sin un intérprete de JavaScript, YouTube da menos formatos.
- Baja 5 trozos a la vez (-N 5): unas 4 veces más rápido que de uno en uno. Con 8, YouTube corta con un 401;
  si corta igualmente, sigue donde iba de uno en uno.
- Elige H.264 + AAC (mp4 + m4a), que se juntan en un .mp4 sin recodificar y se abre en QuickTime.
- Si falla por otra cosa, actualiza yt-dlp (YouTube cambia a menudo) y lo intenta otra vez.
- Si no ha acabado en ESPERA segundos, sigue sola: Jarvis dice que se está descargando y queda libre para lo
  siguiente; al terminar avisa en voz alta y con una notificación (o por Telegram si se lo pidieron por ahí).
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

PARALLEL = 5          # trozos a la vez: con 8 YouTube devuelve 401
ESPERA = 15           # lo que espera la petición; si tarda más, sigue en segundo plano y avisa al acabar
MAX_TIME = 2 * 3600   # dos horas como mucho
VIDEO = "bv*[height<={h}][vcodec^=avc1]+ba[ext=m4a]/bv*[height<={h}]+ba/b[height<={h}]/bv*+ba/b"
AUDIO = "ba[ext=m4a]/ba"
_CUT = re.compile(r"HTTP Error (?:401|403|429)")  # YouTube corta las conexiones de más


class _Job:
    def __init__(self, url: str, dest: Path, telegram: bool) -> None:
        self.url, self.dest, self.telegram, self.start = url, dest, telegram, time.time()
        self.proc: subprocess.Popen | None = None
        self.cancelled = self.background = False
        self.result = ""
        self.lock = threading.Lock()
        self.done = threading.Event()

    def cancel(self) -> None:
        self.cancelled = True
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()


_jobs: list[_Job] = []  # descargas en marcha (para «cancela la descarga»)


def _yt_dlp(job: _Job, args: list[str]) -> tuple[int | None, str]:
    """(código, salida) de yt-dlp; código None si la han cancelado o se ha pasado de tiempo."""
    if job.cancelled:
        return None, ""
    if sys.platform == "win32":  # certificados de Windows, no los de certifi (con Avast fallaba el HTTPS)
        args = ["--compat-options", "no-certifi", *args]
    job.proc = p = subprocess.Popen([sys.executable, "-m", "yt_dlp", *args], stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, text=True,
                                    cwd=str(Path.home()))
    try:
        out, _ = p.communicate(timeout=MAX_TIME)
    except subprocess.TimeoutExpired:
        p.terminate()
        return None, p.communicate()[0]
    return (None if job.cancelled else p.returncode), out


def _update() -> bool:
    uv = shutil.which("uv") or str(Path.home() / ".local/bin/uv")
    try:
        return subprocess.run([uv, "pip", "install", "--python", sys.executable, "-U", "yt-dlp[default]"],
                              capture_output=True, timeout=180).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _download(job: _Job, args: list[str]) -> str:
    code, out = _yt_dlp(job, args + ["-N", str(PARALLEL), job.url])
    if code and _CUT.search(out):
        code, out = _yt_dlp(job, args + [job.url])  # de uno en uno, siguiendo donde iba (.part)
    elif code and _update():
        code, out = _yt_dlp(job, args + ["-N", str(PARALLEL), job.url])
    if code is None:
        for f in job.dest.iterdir():  # los trozos a medias (.part, .ytdl) de esta descarga
            if (".part" in f.name or f.suffix == ".ytdl") and f.stat().st_mtime >= job.start - 1:
                f.unlink(missing_ok=True)
        return "Cancelada." if job.cancelled else "Error: la descarga ha tardado más de dos horas; la he parado."
    # La ruta final que imprime yt-dlp: /… en el Mac, C:\… o \\servidor\… en Windows
    files = [Path(line.strip()) for line in out.splitlines()
             if line.strip() and Path(line.strip()).is_absolute() and Path(line.strip()).is_file()]
    if code or not files:
        errors = [line for line in out.splitlines() if line.startswith("ERROR")] or out.strip().splitlines()[-3:]
        return "Error: no he podido bajar el vídeo de " + job.url + ": " + " ".join(errors)[-600:]
    return f"Descargado en {files[-1]} ({files[-1].stat().st_size / 1e6:.0f} MB)."


def _announce(job: _Job) -> None:
    """La descarga que siguió en segundo plano ha acabado: se lo dice al usuario."""
    from . import tools
    from .avisos import _notify
    if job.cancelled:
        return
    if m := re.match(r"Descargado en (.+) \(", job.result):
        title = re.split(r"\s[–|-]\s|[:：|]", Path(m.group(1)).stem)[0].strip()[:70]
        said, written = f"Listo, ya se ha descargado el vídeo «{title}».", f"Descargado: {m.group(1)}"
    else:
        said = written = "No he podido terminar de bajar el vídeo. " + job.result.removeprefix("Error: ")[:200]
    _notify("Jarvis", written)
    if job.telegram:
        try:
            from .telegram_bot import send_message  # dentro del try: en Windows importa fcntl y fallaría
            send_message(f"⬇️ {written}")
        except Exception:  # noqa: BLE001
            pass
    elif tools.on_announce:
        tools.on_announce(said)


def _run(job: _Job, args: list[str]) -> None:
    try:
        result = _download(job, args)
    except Exception as e:  # noqa: BLE001
        result = f"Error: {e}"
    with job.lock:
        job.result = result
        job.done.set()
        late = job.background
    if job in _jobs:
        _jobs.remove(job)
    if late:
        _announce(job)


def cancelar() -> str:
    jobs = list(_jobs)
    for job in jobs:
        job.cancel()
    return f"Cancelada{'s' if len(jobs) > 1 else ''} {len(jobs)} descarga{'s' if len(jobs) > 1 else ''}." if jobs \
        else "No hay ninguna descarga en marcha."


def descargar(url: str = "", carpeta: str = "", solo_audio: bool = False, calidad: int = 1080) -> str:
    from . import tools
    url = url.strip()
    if not url:
        if tools.IS_WIN:
            return "Error: dime la dirección del vídeo."
        from . import chrome
        url = chrome.url_activa()
        if not url.startswith("http"):
            return "Error: no me has dado la dirección y en Chrome no hay ninguna web delante."
    from .config import user_folder
    dest = Path(carpeta.strip()).expanduser() if carpeta.strip() else user_folder("Downloads")
    if not dest.is_absolute():
        dest = Path.home() / dest
    dest.mkdir(parents=True, exist_ok=True)
    args = ["--no-playlist", "--no-progress", "--no-mtime", "-P", str(dest), "-o", "%(title).150B.%(ext)s",
            "-f", AUDIO if solo_audio else VIDEO.format(h=int(calidad or 1080)), "--merge-output-format", "mp4",
            "--print", "after_move:filepath"]
    if node := shutil.which("node"):
        args += ["--js-runtimes", f"node:{node}"]
    # Por Telegram, el aviso llega por ahí. Los agentes del equipo también ponen confirm_override: sin Telegram
    # configurado (perfil familia, Windows) el aviso va a la ventana como siempre.
    from .config import CONFIG
    job = _Job(url, dest, telegram=tools.confirm_override.get() is not None and bool(CONFIG.telegram_token))
    _jobs.append(job)
    threading.Thread(target=_run, args=(job, args), daemon=True, name="descarga").start()
    deadline = time.time() + ESPERA
    while not job.done.wait(0.5):
        if tools.stop_requested():  # «para» mientras aún espera: se cancela
            job.cancel()
            return tools.STOPPED
        if time.time() > deadline:
            with job.lock:
                if not job.done.is_set():
                    job.background = True
                    return (f"Se está descargando en segundo plano a {dest}; cuando acabe se le avisará solo. "
                            "Dile en una frase que se está descargando y que le avisas cuando termine. No lo "
                            "compruebes ni esperes: ya puede pedirte otra cosa.")
    return job.result

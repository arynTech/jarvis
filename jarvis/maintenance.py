"""Limpieza: que Jarvis no acumule datos sin límite en disco (y menos capturas de tu pantalla).

Los chats se guardan; lo que ve de tu pantalla, como mucho 12 horas: las capturas sueltas se borran y,
dentro de los chats, cada imagen se cambia por una nota (el texto de la conversación se queda).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any

from .config import CONFIG, DATA_DIR, WORK_DIR

SCREEN_MAX_AGE = 12 * 3600               # nada de tu pantalla pasa de 12 horas en el Mac
SESSIONS_MAX_AGE = 14 * 24 * 3600        # historiales de Claude Code de Jarvis (el texto de los chats)
WORK_MAX_AGE = 7 * 24 * 3600             # copias y archivos temporales de su carpeta de trabajo
BUSY_FOR = 10 * 60                       # un chat escrito hace menos de esto puede estar abierto: no se toca
EVERY = 30 * 60                          # cada cuánto se repasa con Jarvis abierto
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".tif", ".tiff"}
GONE = {"type": "text", "text": "[Captura de pantalla borrada: solo se guardan 12 horas]"}

# Claude Code guarda cada sesión en ~/.claude/projects/<carpeta de trabajo con / y . cambiados por ->
SESSIONS = Path.home() / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(DATA_DIR))


def _prune(folder: Path, max_age: float, pattern: str = "*", images: bool = False,
           keep: set[str] | None = None) -> int:
    now, n = time.time(), 0
    for f in folder.glob(pattern):
        try:
            if keep and f.stem in keep:
                continue
            if (f.is_file() and (not images or f.suffix.lower() in IMAGE_EXT)
                    and now - f.stat().st_mtime > max_age):
                f.unlink()
                n += 1
        except OSError:
            pass
    return n


def _rmdir_empty(folder: Path) -> None:
    for d in sorted((p for p in folder.glob("**/*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
        try:
            d.rmdir()  # solo si ha quedado vacía
        except OSError:
            pass


def prune_screenshots() -> int:
    return _prune(CONFIG.screenshots_dir, SCREEN_MAX_AGE)


def _blank_images(o: Any) -> bool:
    """Cambia por una nota cada imagen en base64 de este trozo del chat. True si ha cambiado algo."""
    changed = False
    items = o.items() if isinstance(o, dict) else enumerate(o) if isinstance(o, list) else ()
    for k, v in items:
        if (isinstance(v, dict) and v.get("type") == "image" and isinstance(v.get("source"), dict)
                and v["source"].get("type") == "base64"):
            o[k] = dict(GONE)
            changed = True
        elif isinstance(v, (dict, list)):
            changed |= _blank_images(v)
    return changed


def _strip_chat(path: Path, cutoff: float) -> bool:
    """Quita del chat las capturas de antes de `cutoff`; el resto de líneas quedan tal cual."""
    st = path.stat()
    if time.time() - st.st_mtime < BUSY_FOR:
        return False
    raw = path.read_bytes()
    if b'"base64"' not in raw:
        return False
    out, changed = [], False
    for line in raw.splitlines(keepends=True):
        if b'"base64"' in line:
            try:
                d = json.loads(line)
                ts = d.get("timestamp") if isinstance(d, dict) else None
                when = dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp() if ts else st.st_mtime
            except ValueError:
                d, when = None, None
            if d is not None and when < cutoff and _blank_images(d):
                line = json.dumps(d, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
                changed = True
        out.append(line)
    if not changed:
        return False
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".limpieza-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.writelines(out)
        os.utime(tmp, (st.st_atime, st.st_mtime))  # misma fecha: no cambia el orden de los chats ni su caducidad
        if path.stat().st_mtime != st.st_mtime:
            return False  # Claude Code ha escrito mientras tanto: a la próxima
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)
    return True


def _clean_chats() -> None:
    if not SESSIONS.is_dir():
        return
    # Los chats viejos solo se borran si antes se han guardado en los recuerdos y se sabe cuáles son de un proyecto.
    # Antes, si algo de eso fallaba, se borraban igual: sin guardar, y también los de los proyectos.
    borrar = True
    try:  # antes de borrar nada: lo hablado pasa a los recuerdos, que no caducan (recuerdos.py)
        from .recuerdos import indexar
        indexar()
    except Exception as e:  # noqa: BLE001
        borrar = False
        print(f"Limpieza: no he podido guardar los chats en los recuerdos ({e}); hoy no borro ninguno.", flush=True)
    try:  # los chats de un proyecto se quedan, como en los Projects de Claude (sus capturas no: abajo, a las 12 h)
        from .proyectos import chats_guardados
        keep = chats_guardados()
    except Exception as e:  # noqa: BLE001
        keep, borrar = set(), False
        print(f"Limpieza: no he podido leer los proyectos ({e}); hoy no borro ningún chat.", flush=True)
    if borrar:
        _prune(SESSIONS, SESSIONS_MAX_AGE, "*.jsonl", keep=keep)
    _prune(SESSIONS, SCREEN_MAX_AGE, "*/tool-results/*", images=True)  # copias sueltas de las capturas
    _prune(SESSIONS, SESSIONS_MAX_AGE, "*/tool-results/*")
    _rmdir_empty(SESSIONS)
    cutoff = time.time() - SCREEN_MAX_AGE
    for chat in SESSIONS.glob("*.jsonl"):
        try:
            _strip_chat(chat, cutoff)
        except OSError:
            pass


def cleanup() -> None:
    prune_screenshots()
    _prune(WORK_DIR, SCREEN_MAX_AGE, "**/*", images=True)
    _prune(WORK_DIR, WORK_MAX_AGE, "**/*")
    _rmdir_empty(WORK_DIR)
    _clean_chats()


def cleanup_loop() -> None:
    """Con Jarvis abierto repasa cada media hora: así nada de la pantalla pasa mucho de las 12 horas."""
    while True:
        try:
            cleanup()
        except Exception:  # noqa: BLE001  la limpieza nunca debe tumbar a Jarvis
            pass
        time.sleep(EVERY)

"""Bajar la música mientras Jarvis te escucha o te habla (como Siri) y dejarla como estaba al terminar.

Actúa sobre el volumen propio de Apple Music y Spotify (no el del sistema), solo si están abiertos y
sonando: nunca abre una app. Los cambios son fundidos cortos, no saltos.

Cada motivo («escucha», «turno», «voz») pide mantener la música baja; cuando no queda ninguno, se
espera un momento (por si vuelve a hablar enseguida) y se sube de nuevo al volumen que tenía.
"""
from __future__ import annotations

import subprocess
import threading
import time

from rich.console import Console

console = Console()
PLAYERS = {"Music": "com.apple.Music", "Spotify": "com.spotify.client"}
DUCK_TO = 0.3        # 30 % del volumen que tenías
RELEASE_DELAY = 0.8  # segundos sin motivos antes de volver a subirla


def _running(bundle_id: str) -> bool:
    from AppKit import NSWorkspace
    return any(a.bundleIdentifier() == bundle_id for a in NSWorkspace.sharedWorkspace().runningApplications())


def _osa(script: str) -> str:
    try:
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=5)
        return r.stdout.strip() if r.returncode == 0 else ""
    except subprocess.TimeoutExpired:
        return ""


def _fade(app: str, start: int, end: int, steps: int = 4) -> None:
    values = [round(start + (end - start) * (i + 1) / steps) for i in range(steps)]
    body = "\n".join(f" set sound volume to {v}\n delay 0.06" for v in values)
    _osa(f'tell application "{app}"\n{body}\nend tell')


DUCKER: "Ducker | None" = None  # el de la app (lo usa music.control para respetar el volumen que pidas)


def set_volume(app: str, value: int) -> bool:
    """Si la música está bajada porque Jarvis habla, el volumen pedido se aplica al terminar."""
    d = DUCKER
    if d is not None and app in d.saved:
        d.saved[app] = value
        _osa(f'tell application "{app}" to set sound volume to {max(3, round(value * DUCK_TO))}')
        return True
    return False


class Ducker:
    def __init__(self) -> None:
        self.reasons: set[str] = set()
        self.saved: dict[str, int] = {}   # app → volumen que tenía antes de bajarla
        self.release_at = 0.0
        self.cv = threading.Condition()
        threading.Thread(target=self._worker, daemon=True, name="ducker").start()

    def hold(self, reason: str) -> None:
        with self.cv:
            self.reasons.add(reason)
            self.cv.notify()

    def release(self, reason: str) -> None:
        with self.cv:
            self.reasons.discard(reason)
            self.release_at = time.time() + RELEASE_DELAY
            self.cv.notify()

    # Se trabaja en un hilo aparte: bajar/subir usa AppleScript (~0,1–0,3 s) y no debe retrasar la voz.
    def _worker(self) -> None:
        while True:
            with self.cv:
                self.cv.wait(timeout=0.3)
                want_low = bool(self.reasons)
                release_due = time.time() >= self.release_at
            try:
                if want_low and not self.saved:
                    self._duck()
                elif not want_low and self.saved and release_due:
                    self._restore()
            except Exception as e:  # noqa: BLE001
                console.print(f"[yellow]No pude ajustar el volumen de la música: {e}[/]")

    def _duck(self) -> None:
        for app, bundle in PLAYERS.items():
            if not _running(bundle):
                continue
            out = _osa(f'tell application "{app}"\n if player state is playing then return sound volume\n return ""\nend tell')
            if out.isdigit() and int(out) > 0:
                vol = int(out)
                self.saved[app] = vol
                _fade(app, vol, max(3, round(vol * DUCK_TO)))
        if not self.saved:
            self.saved = {"": 0}  # nada sonaba: lo marcamos para no volver a comprobar hasta la próxima vez

    def _restore(self) -> None:
        saved, self.saved = self.saved, {}
        for app, vol in saved.items():
            if not app or not _running(PLAYERS[app]):
                continue
            now = _osa(f'tell application "{app}" to return sound volume')
            start = int(now) if now.isdigit() else max(3, round(vol * DUCK_TO))
            _fade(app, start, vol)

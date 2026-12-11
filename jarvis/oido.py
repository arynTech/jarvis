"""Oído rápido: el reconocimiento de voz de Apple (oido/JarvisOido.app) en streaming, para órdenes cortas.

Whisper entiende mejor las frases largas y los nombres raros, pero empieza cuando te callas y tarda ~2,7 s. Este
oído va escribiendo mientras hablas, como Siri: al callarte el texto ya está, y las órdenes sencillas («abre
WhatsApp») se hacen al momento. Si no está disponible (sin permiso, otro sistema…), Jarvis sigue solo con Whisper.
"""
from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
import threading
import time
from typing import Callable

import numpy as np

from .config import PROJECT_DIR, WORK_DIR

APP = PROJECT_DIR / "oido" / "JarvisOido.app"


class Ear:
    def __init__(self, context: Callable[[], list[str]], locale: str = "es-ES", hint: str = "") -> None:
        self.context = context  # palabras que debe reconocer bien (Jarvis, tus apps…), se piden en cada frase
        self.locale = locale
        self.hint = hint  # tipo de frase que espera Apple: "" (normal), search, dictation o confirmation
        self.ready = False
        self.error = ""
        self._out = None  # FIFO por la que mandamos órdenes y audio
        self._wlock = threading.Lock()
        self._id = 0
        self._partial = ""
        self._final: str | None = None
        self._done = threading.Event()
        self.last_ms = 0.0  # lo que tardó en dar el texto final tras callarte
        self.conf = 0.0  # seguridad de la palabra más dudosa del texto final (0–1)
        self.alts: list[str] = []  # otras transcripciones posibles del texto final
        self.failure = ""  # error de Apple en la frase actual (p. ej. su servicio local, error 1101)
        self.retried = ""  # si la frase actual se ha tenido que repetir, el error de Apple que lo causó
        self._audio: list[bytes] = []  # el audio de la frase actual, por si hay que repetírsela

    def available(self) -> bool:
        return sys.platform == "darwin" and APP.exists()

    def start(self) -> None:
        """Abre el ayudante en segundo plano; mientras no esté listo, Jarvis usa solo Whisper."""
        if self.available():
            threading.Thread(target=self._connect, daemon=True).start()

    def _connect(self) -> None:
        pid = os.getpid()
        to_us, to_it = WORK_DIR / f"oido-{pid}-salida", WORK_DIR / f"oido-{pid}-entrada"
        for p in (to_us, to_it):
            p.unlink(missing_ok=True)
            os.mkfifo(p, 0o600)
        try:
            subprocess.run(["open", "-g", "-j", "-n", str(APP), "--args", "--out", str(to_us), "--in", str(to_it),
                            "--locale", self.locale], check=True, capture_output=True, timeout=15)
            reader = open(to_us, "rb")  # noqa: SIM115  (se queda abierta mientras viva Jarvis)
            self._out = open(to_it, "wb", buffering=0)  # noqa: SIM115
        except Exception as e:  # noqa: BLE001
            self.error = f"no arranca: {e}"
            return
        for line in reader:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            self._on_event(ev)
        self.ready = False  # se ha cerrado el ayudante
        self.error = self.error or "se ha cerrado"

    def _on_event(self, ev: dict) -> None:
        t = ev.get("t")
        if t == "ready":
            self.ready = True
            return
        if ev.get("id") != self._id:  # restos de una frase anterior
            if t == "error" and "id" not in ev:
                self.error = ev.get("msg", "")
            return
        if t == "partial":
            self._partial = ev.get("text", "")
        elif t == "final":
            self._partial = self._final = ev.get("text", "")
            self.conf, self.alts = float(ev.get("conf", 0.0)), list(ev.get("alts", []))
            self._done.set()
        elif t == "error":  # «no se ha detectado voz», o su servicio local que falla (error 1101)
            self.failure = ev.get("msg", "") or "error"
            self._final = ""
            self._done.set()

    def _send(self, kind: bytes, data: bytes = b"") -> bool:
        with self._wlock:
            try:
                self._out.write(kind + struct.pack("<I", len(data)) + data)  # type: ignore[union-attr]
                return True
            except Exception:  # noqa: BLE001
                self.ready = False
                return False

    def begin(self) -> bool:
        """Empieza una frase nueva. False si el oído no está listo (entonces solo Whisper)."""
        if not self.ready:
            return False
        self.retried = ""
        return self._restart()

    def _restart(self) -> bool:
        self._id += 1
        self._partial, self._final, self.conf, self.alts, self.failure = "", None, 0.0, [], ""
        self._audio = []
        self._done.clear()
        try:
            context = self.context()[:100]  # Apple recomienda no pasar de 100
        except Exception:  # noqa: BLE001
            context = []
        return self._send(b"B", json.dumps({"id": self._id, "context": context, "hint": self.hint}).encode())

    def feed(self, chunk: np.ndarray) -> None:
        if self.ready:
            data = np.ascontiguousarray(chunk, dtype=np.float32).tobytes()
            self._audio.append(data)
            self._send(b"A", data)

    def partial(self) -> str:
        """Lo que lleva entendido de la frase actual (cambia mientras hablas)."""
        return self._partial

    def _finish(self, timeout: float) -> str | None:
        if not self._send(b"E"):
            return None
        t0 = time.monotonic()
        if not self._done.wait(timeout):
            return None
        self.last_ms = (time.monotonic() - t0) * 1000
        return self._final

    def end(self, timeout: float = 1.0) -> str | None:
        """Fin de la frase: el texto final, "" si no ha oído voz, o None si no ha contestado a tiempo.
        Si el servicio de voz de Apple falla a media frase (a veces da el error 1101 y se pierde la frase), se la
        repite una vez con todo el audio de golpe: la procesa en una fracción de segundo, mucho antes que Whisper."""
        text = self._finish(timeout)
        if text == "" and self.failure and self._audio:
            audio, failure = self._audio, self.failure
            t0 = time.monotonic()
            if self._restart():
                for data in audio:
                    self._audio.append(data)
                    self._send(b"A", data)
                text = self._finish(timeout)
                self.last_ms = (time.monotonic() - t0) * 1000
            self.retried = failure
        return text

"""Escriba: transcripción en streaming con ElevenLabs (Scribe v2 Realtime) mientras hablas.

Whisper empieza cuando sueltas el atajo y tarda ~2,7 s aunque digas una palabra (siempre procesa 30 s de audio). El
escriba recibe tu voz por un WebSocket mientras hablas y, al soltar, solo falta el último trozo: el texto llega en
~0,2 s. Se paga con los créditos de tu suscripción de ElevenLabs (~330 por minuto de voz). Si falla (sin internet,
sin créditos, sin permiso), Jarvis transcribe con Whisper como siempre.
"""
from __future__ import annotations

import base64
import json
import queue
import threading
import time
from typing import Callable

import numpy as np

URL = "wss://api.elevenlabs.io/v1/speech-to-text/realtime"
RATE = 16000
# Errores que no se arreglan reintentando en la siguiente frase: se deja de usar un rato (Whisper mientras tanto)
_PARA_UN_RATO = {"auth_error": 3600.0, "quota_exceeded": 3600.0, "unaccepted_terms": 3600.0,
                 "rate_limited": 60.0, "resource_exhausted": 60.0}


def _pcm(chunk: np.ndarray) -> bytes:
    return (np.clip(chunk, -1.0, 1.0) * 32767).astype("<i2").tobytes()


class _Sesion:
    """Una frase: abre el WebSocket, manda el audio según llega y espera el texto confirmado al final."""

    def __init__(self, key: str, language: str, contexto: str, on_error: Callable[[str], None],
                 on_texto: Callable[[str], None] | None = None) -> None:
        self.key = key
        self.language = language
        self.contexto = contexto
        self.on_error = on_error
        self.on_texto = on_texto  # lo que lleva entendido mientras hablas (para enseñarlo en la ventana)
        self.q: queue.Queue = queue.Queue()
        self.textos: list[str] = []
        self.parcial = ""
        self._avisado = ""
        self.final = threading.Event()
        self.error = ""
        self.connect_ms = 0.0
        self._commit = False
        self._ws = None
        self._cerrada = False
        threading.Thread(target=self._enviar, daemon=True, name="escriba").start()

    def _enviar(self) -> None:
        from websockets.sync.client import connect

        from .config import tls_verify
        tls = tls_verify()  # en Windows, los certificados del sistema (con Avast, los de certifi fallan)
        t0 = time.monotonic()
        try:
            ws = connect(f"{URL}?model_id=scribe_v2_realtime&audio_format=pcm_{RATE}&commit_strategy=manual"
                         f"&language_code={self.language}",
                         additional_headers={"xi-api-key": self.key}, open_timeout=4, close_timeout=1,
                         **({} if tls is True else {"ssl": tls}))
        except Exception as e:  # noqa: BLE001
            self._fallo(f"no conecta: {e}")
            return
        self.connect_ms = (time.monotonic() - t0) * 1000
        self._ws = ws
        if self._cerrada:
            self._cerrar()
            return
        threading.Thread(target=self._recibir, daemon=True, name="escriba-rx").start()
        primero = True
        try:
            while True:
                item = self.q.get()
                if item is None:
                    break
                pcm, commit = item
                while not commit:  # junta lo que se haya acumulado (al conectar llega de golpe)
                    try:
                        nxt = self.q.get_nowait()
                    except queue.Empty:
                        break
                    if nxt is None:
                        self.q.put(None)
                        break
                    pcm, commit = pcm + nxt[0], nxt[1]
                msg = {"message_type": "input_audio_chunk", "audio_base_64": base64.b64encode(pcm).decode(),
                       "commit": commit, "sample_rate": RATE}
                if primero and self.contexto:
                    msg["previous_text"] = self.contexto  # como la pista de Whisper: «Jarvis», tus artistas…
                primero = False
                if commit:
                    self._commit = True
                ws.send(json.dumps(msg))
                if commit:
                    break
        except Exception as e:  # noqa: BLE001
            self._fallo(f"envío: {e}")

    def _recibir(self) -> None:
        try:
            for raw in self._ws:  # type: ignore[union-attr]
                m = json.loads(raw)
                tipo = m.get("message_type", "")
                if tipo == "partial_transcript":
                    self.parcial = (m.get("text") or "").strip()
                    self._avisa()
                elif tipo == "committed_transcript":
                    self.textos.append((m.get("text") or "").strip())
                    self.parcial = ""
                    if self._commit:
                        self.final.set()
                        break
                    self._avisa()
                elif "error" in m:
                    self._fallo(f"{tipo}: {m.get('error')}", tipo)
                    break
        except Exception as e:  # noqa: BLE001
            if not self.final.is_set() and not self._cerrada:
                self._fallo(f"recepción: {e}")
        finally:
            self._cerrar()

    def _avisa(self) -> None:
        """Cuenta lo entendido hasta ahora (solo mientras sigues hablando: lo final llega como tu mensaje)."""
        if not self.on_texto or self._commit or self._cerrada:
            return
        texto = " ".join(t for t in (*self.textos, self.parcial) if t)
        if texto and texto != self._avisado:
            self._avisado = texto
            try:
                self.on_texto(texto)
            except Exception:  # noqa: BLE001
                pass

    def _fallo(self, error: str, tipo: str = "") -> None:
        if not self.error:
            self.error = error
            self.on_error(tipo)
        self.final.set()
        self._cerrar()

    def _cerrar(self) -> None:
        self._cerrada = True
        ws, self._ws = self._ws, None
        if ws is not None:
            try:
                ws.close()
            except Exception:  # noqa: BLE001
                pass

    def feed(self, chunk: np.ndarray) -> None:
        self.q.put((_pcm(chunk), False))

    def terminar(self) -> None:
        """Lo dicho se acabó: manda una pizca de silencio con la orden de confirmar el texto (no bloquea)."""
        self.q.put((_pcm(np.zeros(RATE // 10, dtype=np.float32)), True))

    def texto(self, timeout: float) -> str | None:
        """El texto confirmado, o None si falla o no llega a tiempo (entonces, Whisper)."""
        ok = self.final.wait(timeout)
        if not ok and not self.error:
            self.error = f"sin respuesta en {timeout:.1f} s"
        self.cancelar()
        if self.error or not ok:
            return None
        return " ".join(t for t in self.textos if t).strip()

    def cancelar(self) -> None:
        self._cerrada = True
        self.q.put(None)
        if self._ws is not None:
            self._cerrar()


class Escriba:
    def __init__(self, key: Callable[[], str], language: str = "es", contexto: Callable[[], str] | None = None) -> None:
        self.key = key
        self.language = language
        self.contexto = contexto
        self.parado_hasta = 0.0
        self.motivo = ""

    def disponible(self) -> bool:
        return time.time() >= self.parado_hasta and bool(self.key())

    def _error(self, tipo: str) -> None:
        if tipo in _PARA_UN_RATO:
            self.parado_hasta = time.time() + _PARA_UN_RATO[tipo]
            self.motivo = tipo

    def empezar(self, on_texto: Callable[[str], None] | None = None) -> _Sesion | None:
        if not self.disponible():
            return None
        try:
            ctx = self.contexto() if self.contexto else ""
        except Exception:  # noqa: BLE001
            ctx = ""
        return _Sesion(self.key(), self.language, ctx, self._error, on_texto)

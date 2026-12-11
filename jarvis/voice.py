"""Entrada por micrófono (Whisper local) y salida de voz (say de macOS)."""
from __future__ import annotations

import atexit
import ctypes
import functools
import os
import queue
import re
import signal
import struct
import subprocess
import threading
import time
from collections import deque
from pathlib import Path

import numpy as np
import platform
import sys
import sounddevice as sd

IS_WIN = sys.platform == "win32"
from rich.console import Console

from . import idiomas
from .config import CONFIG, DATA_DIR, keychain, tls_verify

console = Console()
SAMPLE_RATE = 16000
VIRTUAL = re.compile(r"bridge|blackhole|loopback|soundflower|aggregate|agregado|teamviewer|zoom|múltiple|multi-output", re.I)
HEADSET = re.compile(r"airpods|headset|auricular|cascos|beats|bose|sony|jabra|external|externo|usb|bluetooth", re.I)
BLUETOOTH = re.compile(r"airpods|beats|bluetooth|hands-free|buds", re.I)  # si CoreAudio no lo dice (Windows)
WIRED = {"usb ", "thun", "1394", "pci ", "eavb"}  # conexiones de CoreAudio de un micro externo con cable


_audio_lock = threading.RLock()
_active_streams = 0  # streams abiertos, de micro y de voz: con alguno abierto no se puede reiniciar PortAudio
_recording = 0       # de ellos, los de micro
_last_refresh = 0.0


def _open_stream(cls, **kwargs):
    """Abre y arranca un stream de micro (sd.InputStream) o de voz (sd.OutputStream) llevando la cuenta."""
    global _active_streams, _recording
    with _audio_lock:
        stream = cls(**kwargs)
        try:
            stream.start()
        except Exception:
            stream.close()
            raise
        _active_streams += 1
        if isinstance(stream, sd.InputStream):
            _recording += 1
    return stream


def _close_stream(stream, abort: bool = False) -> None:
    """Para y cierra un stream de _open_stream. abort=True descarta lo que quede por sonar en vez de esperarlo."""
    global _active_streams, _recording
    with _audio_lock:
        try:
            try:
                (stream.abort if abort else stream.stop)()
            finally:
                stream.close()
        except Exception:  # noqa: BLE001
            pass
        finally:
            _active_streams -= 1
            if isinstance(stream, sd.InputStream):
                _recording -= 1


AUDIO_LOG = DATA_DIR / "audio.log"


def _alog(msg: str) -> None:
    """Apunta en ~/.jarvis/audio.log, con milisegundos, cuándo se abren y cierran el micro y la voz: así se
    puede cruzar con el registro de macOS (`/usr/bin/log show`) si vuelve a haber cortes de audio."""
    try:
        if AUDIO_LOG.exists() and AUDIO_LOG.stat().st_size > 512_000:
            AUDIO_LOG.replace(AUDIO_LOG.with_name("audio.log.1"))
        now = time.time()
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)) + f".{int(now % 1 * 1000):03d}"
        with AUDIO_LOG.open("a", encoding="utf-8") as f:
            f.write(f"{stamp} {msg}\n")
    except OSError:
        pass


class _MicListo:
    """Solo Windows: el micro abierto todo el rato, guardando el último medio segundo.

    En Windows abrir el micro tarda ~0,45 s (MME, DirectSound y WASAPI igual) y la esfera ya decía «escuchando»:
    lo que dijeras al pulsar se perdía («abre Google Chrome» llegaba como «Google Chrome» y no se abría nada). Así,
    al pulsar, la grabación empieza con lo de justo antes y no se pierde ni una sílaba. Hasta que pulsas, el audio
    no sale de aquí ni se guarda: solo se queda ese medio segundo en memoria.

    Cada REFRESCO s, sin nadie escuchando ni hablando, se cierra un momento para que PortAudio vea micros y altavoces
    nuevos (con un stream abierto no se puede reiniciar: _refresh_devices).
    """

    PRE = 5            # bloques de 0,1 s de antes de pulsar que se dan a la grabación
    REFRESCO = 30.0    # s entre cierres para ver dispositivos nuevos
    VIVO = 0.6         # s: si el último bloque es más viejo, el micro ya no manda (desconectado) y no se usa

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.stream = None
        self.device: int | None = None
        self.name = ""
        self.pre: deque[np.ndarray] = deque(maxlen=self.PRE)
        self.q: queue.Queue | None = None  # la grabación que se lleva el audio ahora
        self.ultimo = 0.0
        self.abierto = 0.0
        threading.Thread(target=self._vigila, daemon=True, name="micro-listo").start()

    def _cb(self, indata, _frames, _time, _status) -> None:
        chunk = indata[:, 0].copy()
        self.ultimo = time.monotonic()
        with self.lock:
            q = self.q
            if q is None:
                self.pre.append(chunk)
        if q is not None:
            q.put(chunk)

    def _abrir(self) -> None:
        device, name = pick_input_device()
        try:
            stream = _open_stream(sd.InputStream, samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                                  device=device, blocksize=int(SAMPLE_RATE * 0.1), callback=self._cb)
        except Exception as e:  # noqa: BLE001
            _alog(f"micro listo: no se abre {name} ({e})")
            self.abierto = time.monotonic()  # se reintenta al siguiente REFRESCO, no cada segundo
            return
        with self.lock:
            self.stream, self.device, self.name = stream, device, name
            self.pre.clear()
            self.abierto = self.ultimo = time.monotonic()
        _alog(f"micro listo: {name}")

    def _cerrar(self) -> None:
        with self.lock:
            stream, self.stream = self.stream, None
            self.pre.clear()
        if stream is not None:
            _close_stream(stream)

    def _vigila(self) -> None:
        while True:
            time.sleep(1.0)
            with self.lock:
                ocupado = self.q is not None
                viejo = time.monotonic() - self.abierto >= self.REFRESCO \
                    or (self.stream is not None and time.monotonic() - self.ultimo > 2.0)
            if ocupado or not viejo:
                continue
            with _audio_lock:  # sin voz sonando: si no, el refresco no se haría y cerrar no serviría de nada
                if _active_streams - (1 if self.stream is not None else 0) > 0:
                    continue
                self._cerrar()
                _refresh_devices(force=True)
                self._abrir()

    def tomar(self, device: int | None, name: str, q: queue.Queue) -> bool:
        """Si el micro listo es ese y manda audio, pasa a `q` el último medio segundo y lo que vaya llegando hasta
        soltar(). False: no vale (otro micro, sin abrir, desconectado, ya en uso): que se abra como siempre."""
        with self.lock:
            if (self.stream is None or self.q is not None or self.device != device or self.name != name
                    or time.monotonic() - self.ultimo > self.VIVO):
                return False
            for chunk in self.pre:
                q.put(chunk)
            self.pre.clear()
            self.q = q
        return True

    def soltar(self) -> None:
        with self.lock:
            self.q = None
            self.pre.clear()


_mic_listo: _MicListo | None = None


def _micro_listo() -> _MicListo | None:
    """El micro siempre listo de Windows (lo arranca el primer Listener), o None en el Mac o si está apagado."""
    global _mic_listo
    if not IS_WIN or not CONFIG.mic_listo:
        return None
    with _audio_lock:
        if _mic_listo is None:
            _mic_listo = _MicListo()
    return _mic_listo


def _abrir_micro(device: int | None, name: str, q: queue.Queue, cb):
    """Empieza a grabar en `q`: con el micro listo (Windows) si vale, o abriendo un stream (devuelve el stream;
    None si va por el micro listo). Cerrar siempre con _cerrar_micro."""
    listo = _micro_listo()
    if listo is not None and listo.tomar(device, name, q):
        return None
    return _open_stream(sd.InputStream, samplerate=SAMPLE_RATE, channels=1, dtype="float32", device=device,
                        blocksize=int(SAMPLE_RATE * 0.1), callback=cb)


def _cerrar_micro(stream) -> None:
    if stream is None:
        if _mic_listo is not None:
            _mic_listo.soltar()
    else:
        _close_stream(stream)


class _PropAddr(ctypes.Structure):
    _fields_ = [("selector", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("element", ctypes.c_uint32)]


def _fourcc(code: str) -> int:
    return struct.unpack(">I", code.encode())[0]


def _coreaudio_transports() -> dict[str, str]:
    """Nombre de cada dispositivo de audio → cómo está conectado según CoreAudio: 'blue'/'blea' Bluetooth,
    'usb ' USB, 'bltn' integrado, 'virt' virtual, 'grup' agregado… (los nombres son los mismos que da PortAudio)."""
    ca = ctypes.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    addr_p, u32_p = ctypes.POINTER(_PropAddr), ctypes.POINTER(ctypes.c_uint32)
    ca.AudioObjectGetPropertyDataSize.argtypes = [ctypes.c_uint32, addr_p, ctypes.c_uint32, ctypes.c_void_p, u32_p]
    ca.AudioObjectGetPropertyData.argtypes = [ctypes.c_uint32, addr_p, ctypes.c_uint32, ctypes.c_void_p, u32_p,
                                              ctypes.c_void_p]
    cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
    cf.CFStringGetCString.restype = ctypes.c_bool
    cf.CFRelease.argtypes = [ctypes.c_void_p]

    def get(obj: int, selector: str, out, size: int) -> bool:
        sz = ctypes.c_uint32(size)
        addr = _PropAddr(_fourcc(selector), _fourcc("glob"), 0)
        return ca.AudioObjectGetPropertyData(obj, ctypes.byref(addr), 0, None, ctypes.byref(sz), out) == 0

    size = ctypes.c_uint32(0)
    devices_addr = _PropAddr(_fourcc("dev#"), _fourcc("glob"), 0)
    if ca.AudioObjectGetPropertyDataSize(1, ctypes.byref(devices_addr), 0, None, ctypes.byref(size)):
        return {}
    ids = (ctypes.c_uint32 * (size.value // 4))()
    if not get(1, "dev#", ids, ctypes.sizeof(ids)):  # 1 = el objeto «sistema»
        return {}
    found = {}
    for dev in ids:
        name_ref, kind = ctypes.c_void_p(), ctypes.c_uint32(0)
        if not get(dev, "lnam", ctypes.byref(name_ref), ctypes.sizeof(name_ref)) or not name_ref.value:
            continue
        buf = ctypes.create_string_buffer(512)
        ok = cf.CFStringGetCString(name_ref, buf, len(buf), 0x08000100)  # UTF-8
        cf.CFRelease(name_ref)
        if ok and get(dev, "tran", ctypes.byref(kind), 4):
            found[buf.value.decode("utf-8", "replace")] = struct.pack(">I", kind.value).decode("latin-1")
    return found


_transports: tuple[float, dict[str, str]] = (0.0, {})


def _transport(name: str) -> str:
    """Tipo de conexión del dispositivo (ver _coreaudio_transports), o "" si no se sabe (fuera de macOS)."""
    global _transports
    if sys.platform != "darwin":
        return ""
    at, found = _transports
    if time.monotonic() - at > 2 or name not in found:
        try:
            found = _coreaudio_transports()
        except Exception:  # noqa: BLE001
            found = {}
        _transports = (time.monotonic(), found)
    return found.get(name, "")


def is_bluetooth(name: str) -> bool:
    kind = _transport(name)
    return kind in ("blue", "blea") if kind else bool(BLUETOOTH.search(name))


def _wired_mic(name: str) -> bool:
    """¿Micro externo con cable (USB, webcam…)? Ni Bluetooth, ni virtual, ni la entrada integrada."""
    return _transport(name) in WIRED and not VIRTUAL.search(name)


_HW_MODEL = None


def _hw_model() -> str:
    global _HW_MODEL
    if _HW_MODEL is None:
        if sys.platform != "darwin":
            _HW_MODEL = "book"  # en Windows/Linux asumimos que la entrada integrada es un micrófono
            return _HW_MODEL
        try:
            _HW_MODEL = subprocess.run(["sysctl", "-n", "hw.model"], capture_output=True, text=True, timeout=3).stdout.strip()
        except Exception:  # noqa: BLE001
            _HW_MODEL = ""
    return _HW_MODEL


def _refresh_devices(force: bool = False) -> None:
    """Reinicia PortAudio para ver auriculares conectados después de arrancar (como mucho cada 15 s, salvo con
    force: tras perder un dispositivo, para no seguir con la lista de antes del corte).

    Nunca mientras haya una grabación en curso: reiniciar con un stream abierto cierra Python.
    """
    global _last_refresh
    with _audio_lock:
        if _active_streams > 0 or (not force and time.time() - _last_refresh < 15):
            return
        try:
            sd._terminate()
            sd._initialize()
            _last_refresh = time.time()
        except Exception:  # noqa: BLE001
            pass


# ------------------------------------------------------------------ salida de voz
def pick_output_index() -> int | None:
    """Índice sounddevice del dispositivo de salida real, o None para usar el del sistema.

    Refresca PortAudio antes (si no hay grabación en curso): si no, «el del sistema» sería el que
    había al arrancar la app, p. ej. un dispositivo virtual de antes de conectar los auriculares.
    """
    _refresh_devices()
    name = pick_output_device()
    return _output_index(name) if name is not None else None


def _output_index(name: str) -> int | None:
    """Índice sounddevice de la salida llamada `name`, o None si ahora mismo no está."""
    try:
        with _audio_lock:
            for i, d in enumerate(sd.query_devices()):
                if d["name"] == name and d["max_output_channels"] > 0:
                    return i
    except Exception:  # noqa: BLE001
        pass
    return None


def pick_output_device() -> str | None:
    """Nombre del dispositivo de salida para `say -a`, o None para usar el del sistema."""
    pref = os.environ.get("JARVIS_SPEAKER", "auto").strip()
    try:
        with _audio_lock:
            devices = sd.query_devices()
        outs = [d["name"] for d in devices if d["max_output_channels"] > 0]
        default_out = devices[sd.default.device[1]]["name"] if sd.default.device[1] >= 0 else ""
    except Exception:  # noqa: BLE001
        return None
    if pref and pref != "auto":
        for n in outs:
            if pref.lower() in n.lower():
                return n
    if default_out and not VIRTUAL.search(default_out):
        return None  # el del sistema es real: dejamos que say lo use
    for n in outs:  # el del sistema es virtual (p. ej. Pro Tools): buscamos uno real
        if HEADSET.search(n) and not VIRTUAL.search(n):
            return n
    for n in outs:
        if "built-in output" in n.lower():
            return n
    return None


@functools.lru_cache(maxsize=1)
def _elevenlabs_key() -> str:
    """La clave de ElevenLabs (opcional): la guardada con la ventana de configuración (Llavero del Mac o
    credenciales de Windows, servicio jarvis-elevenlabs-api-key) o, si no hay, ELEVENLABS_API_KEY. Solo se lee al
    usarla; nunca se escribe en ningún archivo."""
    return keychain("jarvis-elevenlabs-api-key") or os.environ.get("ELEVENLABS_API_KEY", "").strip()


def motor_tts() -> str:
    """Con qué voz habla. «auto» (lo normal): la gratuita (edge) salvo que haya una clave de ElevenLabs."""
    t = (CONFIG.tts or "auto").strip().lower()
    if t == "auto":
        return "elevenlabs" if _elevenlabs_key() else "edge"
    return t if t in ("edge", "elevenlabs", "openai", "kokoro", "piper", "qwen", "say") else "edge"


def _elevenlabs_available() -> bool:
    return motor_tts() == "elevenlabs" and bool(_elevenlabs_key())


def _openai_tts_available() -> bool:
    return motor_tts() == "openai"


# La voz gratuita de cada idioma (JARVIS_EDGE_VOICE la cambia). Lista completa: `python -m edge_tts --list-voices`
EDGE_VOICES = {"es": "es-ES-AlvaroNeural", "en": "en-US-AndrewMultilingualNeural", "fr": "fr-FR-YvesNeural",
               "de": "de-DE-ChristophNeural", "it": "it-IT-GiuseppeMultilingualNeural",
               "pt": "pt-BR-AntonioNeural", "ca": "ca-ES-EnricNeural", "gl": "gl-ES-RoiNeural"}


def edge_voice() -> str:
    return CONFIG.edge_voice or EDGE_VOICES.get(CONFIG.language, EDGE_VOICES["es"])


class EdgeTTS:
    """La voz gratuita por defecto: las voces neuronales en línea de Microsoft Edge (paquete edge-tts). Sin cuenta
    ni clave. Necesita internet; si falla (sin conexión, o el servicio cambia), Jarvis sigue con la voz del sistema
    y no lo vuelve a intentar durante un rato. Devuelve audio float32 mono a 24 kHz."""

    RATE = 24000
    PAUSA = 60.0  # s sin intentarlo tras un fallo: sin internet, cada frase no espera a que venza la conexión

    def __init__(self) -> None:
        self.error = ""
        self._caida = 0.0
        try:
            import av  # noqa: F401  (lo trae faster-whisper: descodifica el MP3)
            import edge_tts  # noqa: F401
            self.ok = True
        except Exception as e:  # noqa: BLE001
            self.ok = False
            self.error = f"{type(e).__name__}: {e}"
            console.print(f"[yellow]La voz gratuita (edge-tts) no está instalada ({self.error}); "
                          "uso la voz del sistema.[/]")

    @property
    def disponible(self) -> bool:
        return self.ok and time.monotonic() >= self._caida

    async def _mp3(self, text: str, voice: str) -> bytes:
        import edge_tts
        pct = round((CONFIG.tts_speed - 1) * 100)
        com = edge_tts.Communicate(text, voice, rate=f"{pct:+d}%", connect_timeout=5, receive_timeout=20)
        data = bytearray()
        async for chunk in com.stream():
            if chunk["type"] == "audio":
                data += chunk["data"]
        return bytes(data)

    @classmethod
    def _pcm(cls, mp3: bytes) -> np.ndarray:
        import io
        import av
        out: list[np.ndarray] = []
        with av.open(io.BytesIO(mp3), format="mp3") as container:
            resampler = av.AudioResampler(format="flt", layout="mono", rate=cls.RATE)
            for frame in container.decode(audio=0):
                for f in resampler.resample(frame):
                    out.append(f.to_ndarray().reshape(-1))
            for f in resampler.resample(None):
                out.append(f.to_ndarray().reshape(-1))
        return np.concatenate(out).astype(np.float32) if out else np.zeros(0, np.float32)

    def synthesize(self, text: str, voice: str | None = None) -> np.ndarray | None:
        if not self.disponible:
            return None
        text = idiomas.strip_tags(text).strip()
        if not text:
            return None
        import asyncio
        try:
            audio = self._pcm(asyncio.run(self._mp3(text, voice or edge_voice())))
            return audio if len(audio) else None
        except Exception as e:  # noqa: BLE001
            self._caida = time.monotonic() + self.PAUSA
            self.error = f"{type(e).__name__}: {str(e)[:160]}"
            console.print(f"[yellow]La voz gratuita no responde ({self.error}); uso la voz del sistema.[/]")
            return None


VOICES_DIR = Path.home() / ".jarvis" / "voces"


class LocalTTS:
    """Voz neuronal local y gratuita (Kokoro o Piper). Devuelve audio float32 mono a 24 kHz.

    Los modelos viven en ~/.jarvis/voces. Si faltan, Jarvis sigue con la voz del sistema.
    """

    RATE = 24000

    def __init__(self, engine: str) -> None:
        self.engine = engine
        self.lock = threading.Lock()  # el fonemizador (espeak) no es seguro entre hilos
        self.model = None
        self.error = ""
        self._piper_espeak = None
        try:
            if engine == "kokoro":
                from kokoro_onnx import Kokoro
                self.model = Kokoro(str(VOICES_DIR / "kokoro-v1.0.int8.onnx"), str(VOICES_DIR / "voices-v1.0.bin"))
            else:
                from piper import PiperVoice
                self.model = PiperVoice.load(str(VOICES_DIR / f"{CONFIG.piper_voice}.onnx"))
        except Exception as e:  # noqa: BLE001
            self.error = f"{type(e).__name__}: {e}"
            console.print(f"[yellow]Voz {engine} no disponible ({self.error}); uso la voz del sistema. "
                          "Ejecuta ./install.sh para descargarla.[/]")

    def _kokoro_phonemes(self, parts: list[tuple[str | None, str]], default: str) -> str:
        """Cada trozo con la pronunciación de su idioma y todo junto en una sola frase (misma voz y entonación)."""
        out = ""
        for lang, s in parts:
            ph = self.model.tokenizer.phonemize(s, idiomas.ESPEAK.get(lang or "", default)) if s.strip() else ""
            if not lang and re.fullmatch(r"\W*\w{1,3}\W*", s.strip()):  # «, de »: suelto saldría acentuado
                ph = ph.replace("ˈ", "").replace("ˌ", "")
            if ph:
                out += ph if not out or ph[0] in ",.;:!?…)" else " " + ph
        return out

    def _piper_text(self, parts: list[tuple[str | None, str]]) -> str:
        """Piper acepta fonemas en crudo entre [[ ]]: los trozos en otro idioma van ya pronunciados."""
        from piper.voice import _ESPEAK_PHONEMIZER_LOCK
        from piper.phonemize_espeak import EspeakPhonemizer
        own = self.model.config.espeak_voice
        out = []
        for lang, s in parts:
            code = idiomas.ESPEAK.get(lang or "")
            if not code or code.split("-")[0] == own.split("-")[0] or not s.strip():
                out.append(s)
                continue
            with _ESPEAK_PHONEMIZER_LOCK:
                if self._piper_espeak is None:
                    self._piper_espeak = EspeakPhonemizer(self.model.espeak_data_dir)
                sentences = self._piper_espeak.phonemize(code, s.strip())
            ph = " ".join("".join(p).strip() for p in sentences)
            lead, trail = s[:len(s) - len(s.lstrip())], s[len(s.rstrip()):]
            out.append(f"{lead}[[ {ph} ]]{trail}" if ph else s)
        return "".join(out)

    def synthesize(self, text: str) -> np.ndarray | None:
        if self.model is None:
            return None
        parts = idiomas.segments(text)
        mixed = any(lang for lang, _ in parts)
        try:
            with self.lock:
                if self.engine == "kokoro":
                    default = "es" if CONFIG.language == "es" else "en-us"
                    if mixed:
                        audio, rate = self.model.create(self._kokoro_phonemes(parts, default), voice=CONFIG.kokoro_voice,
                                                        speed=CONFIG.tts_speed, is_phonemes=True)
                    else:
                        audio, rate = self.model.create(text, voice=CONFIG.kokoro_voice, speed=CONFIG.tts_speed,
                                                        lang=default)
                else:
                    try:
                        text = self._piper_text(parts) if mixed else text
                    except Exception:  # noqa: BLE001  (si falla, lo dice todo con la voz en español)
                        text = idiomas.strip_tags(text)
                    chunks = list(self.model.synthesize(text))
                    if not chunks:
                        return None
                    audio = np.concatenate([c.audio_float_array for c in chunks])
                    rate = chunks[0].sample_rate
            audio = np.asarray(audio, dtype=np.float32)
            if rate != self.RATE:  # Piper va a 22 050 Hz: remuestreo lineal al formato del reproductor
                n = int(len(audio) * self.RATE / rate)
                audio = np.interp(np.linspace(0, len(audio) - 1, n), np.arange(len(audio)), audio).astype(np.float32)
            return audio if len(audio) else None
        except Exception as e:  # noqa: BLE001
            console.print(f"[yellow]Fallo de la voz {self.engine} ({type(e).__name__}); uso la del sistema.[/]")
            return None


class Tempo:
    """Acelera audio que llega a trozos sin cambiar el tono (WSOLA: solapa ventanas de 40 ms
    eligiendo el punto que mejor encaja con la anterior)."""

    def __init__(self, speed: float, n: int = 960) -> None:
        self.n, self.hs, self.ha, self.tol = n, n // 2, n // 2 * speed, n // 4
        self.win = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(n) / n)).astype(np.float32)
        self.buf = np.zeros(0, np.float32)
        self.pos = 0.0      # posición nominal de la siguiente ventana en buf
        self.prev = None    # dónde empezó la ventana anterior en buf
        self.tail = np.zeros(self.hs, np.float32)

    def feed(self, x: np.ndarray) -> np.ndarray:
        self.buf = np.concatenate([self.buf, x])
        out = []
        while True:
            p = int(self.pos)
            if self.prev is None:
                start = p
            else:
                lo, hi = max(0, p - self.tol), p + self.tol
                nat = self.prev + self.hs  # continuación natural de la ventana anterior
                if hi + self.n > len(self.buf) or nat + self.n > len(self.buf):
                    break
                corr = np.correlate(self.buf[lo:hi + self.n], self.buf[nat:nat + self.n], "valid")
                start = lo + int(np.argmax(corr))
            if start + self.n > len(self.buf):
                break
            frame = self.buf[start:start + self.n] * self.win
            out.append(self.tail + frame[:self.hs])
            self.tail = frame[self.hs:]
            self.prev, self.pos = start, self.pos + self.ha
            drop = max(0, min(self.prev, int(self.pos) - self.tol))
            if drop:
                self.buf, self.prev, self.pos = self.buf[drop:], self.prev - drop, self.pos - drop
        return np.concatenate(out) if out else np.zeros(0, np.float32)

    def flush(self) -> np.ndarray:
        return self.tail


class PcmStream:
    """Audio que va llegando a trozos mientras se genera (float32 mono a 24 kHz)."""

    def __init__(self) -> None:
        self.q: queue.Queue[np.ndarray | None] = queue.Queue()
        self.failed = False
        self.samples = 0        # muestras recibidas hasta ahora
        self.complete = False   # ya ha llegado todo: se sabe cuánto dura (el subtítulo sigue a la voz con eso)

    def put(self, piece: np.ndarray | None) -> None:
        if piece is None:
            self.complete = True
        else:
            self.samples += len(piece)
        self.q.put(piece)

    def __iter__(self):
        while (piece := self.q.get()) is not None:
            yield piece


QWEN_LANGS = {"es": "Spanish", "en": "English", "fr": "French", "de": "German", "it": "Italian", "pt": "Portuguese"}


class QwenTTS:
    """Voz Qwen3-TTS (Ryan y las demás voces de CustomVoice) con el motor en C de ~/.jarvis/voces/qwen3-tts.

    Arranca su servidor una vez (solo escucha en 127.0.0.1, el modelo queda cargado) y pide el audio
    en streaming: empieza a sonar en ~0,3 s. Si falta el motor o el modelo, Jarvis usa la voz del sistema.
    """

    PORT = 47861
    LOG = Path.home() / ".jarvis" / "qwen-tts.log"

    def __init__(self) -> None:
        from concurrent.futures import ThreadPoolExecutor
        self.url = f"http://127.0.0.1:{self.PORT}"
        self.binary = VOICES_DIR / "qwen3-tts" / "qwen_tts"
        m = CONFIG.qwen_model
        self.model_dir = Path(m).expanduser() if "/" in m else VOICES_DIR / f"qwen3-tts-{m}"
        self.proc: subprocess.Popen | None = None
        self.pool = ThreadPoolExecutor(max_workers=1)  # el servidor genera de uno en uno: así van en orden
        self._last_warn = 0.0
        self.available = self.binary.exists() and (self.model_dir / "model.safetensors").exists()
        if not self.available:
            console.print(f"[yellow]Voz Qwen no disponible (falta {self.binary} o {self.model_dir}); uso la voz del sistema. "
                          "Ejecuta ./install.sh con JARVIS_TTS=qwen en .env para instalarla.[/]")
            return
        atexit.register(self.close)
        self.pool.submit(self._warm_up)  # carga el modelo mientras arranca el resto de Jarvis

    def _warn(self, msg: str) -> None:
        if time.time() - self._last_warn > 60:
            self._last_warn = time.time()
            console.print(f"[yellow]{msg}[/]")

    def _healthy(self) -> bool:
        import httpx
        try:
            return httpx.get(f"{self.url}/v1/health", timeout=0.5).status_code == 200
        except Exception:  # noqa: BLE001
            return False

    def _cmd(self) -> list[str]:
        threads = max(2, min(16, (os.cpu_count() or 8) // 2))  # en el i9, 16 hilos es lo más rápido
        return [str(self.binary), "-d", str(self.model_dir), "--quant-mixed-cpu", "-j", str(threads),
                "--serve", str(self.PORT)]

    def _servers(self) -> list[tuple[int, str]]:
        """Servidores de voz en marcha (pid, orden), también el que deja vivo una sesión anterior al matar Jarvis."""
        out = subprocess.run(["pgrep", "-lf", str(self.binary)], capture_output=True, text=True).stdout
        found = []
        for line in out.splitlines():
            pid, _, cmd = line.partition(" ")
            if cmd.startswith(str(self.binary)):
                found.append((int(pid), cmd.strip()))
        return found

    def _stop_stale(self) -> None:
        """Cierra el servidor de una sesión anterior si se arrancó con otra configuración (p. ej. tras
        cambiar JARVIS_QWEN_MODEL). Si es igual, se reutiliza y Jarvis habla sin esperar a cargarlo."""
        wanted = " ".join(self._cmd())
        for pid, cmd in self._servers():
            if cmd != wanted:
                try:
                    os.kill(pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
        end = time.time() + 5
        while any(cmd != wanted for _, cmd in self._servers()) and time.time() < end:
            time.sleep(0.1)

    def _ensure_server(self) -> None:
        """Deja el servidor escuchando: reutiliza el que esté en marcha o lo arranca."""
        if self._healthy():
            return
        # Mientras genera no contesta a /v1/health: se mira si el proceso existe para no arrancar otro
        # en el mismo puerto (el motor usa SO_REUSEPORT y se repartirían las peticiones)
        spawned = not self._servers()
        if spawned:
            with open(self.LOG, "wb") as log:
                self.proc = subprocess.Popen(self._cmd(), stdout=log, stderr=subprocess.STDOUT)
        end = time.time() + 90
        while time.time() < end:
            if self._healthy():
                return
            if (self.proc.poll() is not None) if spawned else not self._servers():
                raise RuntimeError(f"el motor se ha cerrado (mira {self.LOG})")
            time.sleep(0.25)
        raise RuntimeError("el motor no responde")

    def _warm_up(self) -> None:
        try:
            self._stop_stale()
            self._ensure_server()
        except Exception as e:  # noqa: BLE001
            self._warn(f"Voz Qwen no disponible ({e}); uso la del sistema.")

    def stream(self, text: str, alive) -> PcmStream:
        """Empieza a generar `text` (detrás de lo ya pedido) y devuelve el audio según va llegando.

        `alive()` pasa a False si se interrumpe la respuesta: entonces se corta la conexión y el
        servidor deja de generar.
        """
        out = PcmStream()
        self.pool.submit(self._fetch, text, out, alive)
        return out

    def _fetch(self, text: str, out: PcmStream, alive) -> None:
        import httpx
        try:
            if not alive():
                return
            self._ensure_server()
            text = idiomas.strip_tags(text)
            body = {"text": text, "speaker": CONFIG.qwen_speaker, "language": QWEN_LANGS.get(CONFIG.language, "Auto")}
            # A veces el modelo no da la frase por acabada y sigue balbuceando: se corta si dura mucho
            # más de lo normal (Ryan tarda ~0,1 s por carácter). En bytes: PCM de 16 bits a 24 kHz
            limit = int((2 + 0.15 * len(text)) * 24000) * 2
            got = 0
            tempo = Tempo(CONFIG.tts_speed) if abs(CONFIG.tts_speed - 1) > 0.01 else None
            with httpx.stream("POST", f"{self.url}/v1/tts/stream", json=body,
                              timeout=httpx.Timeout(60, connect=3)) as r:
                r.raise_for_status()
                rest = b""
                for data in r.iter_bytes():
                    if not alive() or got >= limit:
                        return
                    got += len(data)
                    data = rest + data
                    cut = len(data) - len(data) % 2  # PCM de 16 bits: nunca partir una muestra
                    rest = data[cut:]
                    if cut:
                        pcm = np.frombuffer(data[:cut], dtype=np.int16).astype(np.float32) / 32768.0
                        out.put(tempo.feed(pcm) if tempo else pcm)
                if tempo:
                    out.put(tempo.flush())
        except Exception as e:  # noqa: BLE001
            out.failed = True
            self._warn(f"Voz Qwen no disponible ({type(e).__name__}: {e}); uso la del sistema.")
        finally:
            out.put(None)

    def close(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()


class Speaker:
    """Cola de frases → voz, en dos etapas para que no haya pausas:

    1. Un hilo sintetiza por adelantado (Qwen, Kokoro o Piper locales, ElevenLabs, OpenAI o `say`), agrupando
       las frases que ya estén esperando en una sola petición.
    2. Otro hilo reproduce los audios uno detrás de otro sin esperar a la síntesis siguiente.
    """

    MAX_CHUNK_CHARS = 350

    def __init__(self) -> None:
        self.q: queue.Queue[tuple[int, str | None]] = queue.Queue()  # texto pendiente (None = fin de respuesta)
        self.play_q: queue.Queue[tuple[int, list[str], Path | None]] = queue.Queue()  # listo para sonar
        self.proc: subprocess.Popen | None = None
        self.speaking = threading.Event()
        self.on_state = None  # callable(bool): True al empezar a hablar, False al terminar
        self.on_level = None  # callable(float): volumen de lo que se está diciendo (para las ondas)
        self.on_progress = None  # callable(texto, s sonados, duración s o None): por dónde va (para el subtítulo)
        self._prog = None
        self._cur_text = ""
        self._openai = None
        motor = motor_tts()
        self.local = LocalTTS(motor) if motor in ("kokoro", "piper") else None
        self.edge = EdgeTTS() if motor == "edge" else None
        self.qwen = QwenTTS() if motor == "qwen" else None
        if self.qwen and not self.qwen.available:
            self.qwen = None
        if self.qwen:  # suena mientras genera: la primera frase sale ya y los trozos largos dan mejor entonación
            self.MIN_CHUNK_CHARS, self.MAX_CHUNK_CHARS = 40, 300
        elif self.local or self.edge:  # empiezan antes con trozos cortos (sintetizan más rápido de lo que hablan)
            self.MIN_CHUNK_CHARS, self.MAX_CHUNK_CHARS = 40, 220
        elif _elevenlabs_available():  # en streaming: primer trozo corto para que empiece a hablar enseguida
            self.MIN_CHUNK_CHARS, self.MAX_CHUNK_CHARS = 40, 300
        elif _openai_tts_available():  # en streaming: primer trozo corto para que empiece a hablar enseguida
            self.MIN_CHUNK_CHARS, self.MAX_CHUNK_CHARS = 40, 300
            threading.Thread(target=self._openai_client, daemon=True).start()  # que la 1.ª frase no espere al import
        if motor == "elevenlabs" and not _elevenlabs_available():
            console.print("[yellow]JARVIS_TTS=elevenlabs pero no encuentro la clave (ni ELEVENLABS_API_KEY ni la guardada "
                          "en la configuración); uso la voz gratuita.[/]")
            self.edge = EdgeTTS()
        self.gen = 0            # generación: stop() la incrementa y descarta lo anterior
        self._synth_busy = False
        self._pending = 0       # trozos sintetizándose o esperando a sonar
        self._pending_lock = threading.Lock()
        # Salida de voz: se abre con el primer trozo y sigue abierta hasta el final de la respuesta (reabrirla en
        # cada trozo arranca el Bluetooth otra vez y se come el principio). Solo la toca el hilo de reproducción.
        self._out = None
        self._out_gen = 0
        self._out_name = ""     # dispositivo de la última voz abierta: si se cae, se espera a que vuelva ese
        self._out_last = 0.0    # cuándo se escribió audio por última vez
        self._level = 0.0
        self._level_ready = threading.Event()
        threading.Thread(target=self._synth_worker, daemon=True).start()
        threading.Thread(target=self._play_worker, daemon=True).start()
        threading.Thread(target=self._level_worker, daemon=True).start()

    # ---- estado
    def _set_speaking(self, value: bool) -> None:
        if value:
            self.speaking.set()
        else:
            self.speaking.clear()
        if self.on_state:
            try:
                self.on_state(value)
            except Exception:  # noqa: BLE001
                pass

    # ---- síntesis
    TTS_RATE = 24000  # el formato pcm de OpenAI es mono, 16 bits, 24 kHz

    def _openai_client(self):
        if self._openai is None:
            import openai
            from . import backend
            self._openai = openai.OpenAI(api_key=backend.clave("openai") or None)
        return self._openai

    def _stream_openai(self, text: str, out: PcmStream, alive) -> None:
        """Pide el audio (pcm 16 bits mono a 24 kHz) en streaming y lo va dejando en `out`: empieza a sonar
        en ~1 s en vez de esperar a la frase entera. Si se interrumpe la respuesta, corta la descarga."""
        try:
            if not alive():
                return
            kwargs = dict(model=CONFIG.tts_model, voice=CONFIG.tts_voice, input=idiomas.strip_tags(text),
                          response_format="pcm", speed=CONFIG.tts_speed)
            if CONFIG.tts_model.startswith("gpt-4o") and CONFIG.tts_style:
                kwargs["instructions"] = CONFIG.tts_style
            with self._openai_client().audio.speech.with_streaming_response.create(**kwargs) as resp:
                rest = b""
                for data in resp.iter_bytes(4800):
                    if not alive():
                        return
                    data = rest + data
                    cut = len(data) - len(data) % 2  # PCM de 16 bits: nunca partir una muestra
                    rest = data[cut:]
                    if cut:
                        out.put(np.frombuffer(data[:cut], dtype=np.int16).astype(np.float32) / 32768.0)
        except Exception as e:  # noqa: BLE001
            out.failed = True
            console.print(f"[yellow]Voz de OpenAI no disponible ({type(e).__name__}); uso la voz del sistema.[/]")
        finally:
            out.put(None)

    @property
    def uses_pcm(self) -> bool:
        """¿La voz sale como audio que reproducimos nosotros? (entonces las ondas siguen la voz real)"""
        return self.qwen is not None or (self.local is not None and self.local.model is not None) \
            or (self.edge is not None and self.edge.disponible) or _elevenlabs_available() or _openai_tts_available()

    def _stream_elevenlabs(self, text: str, out: PcmStream, alive) -> None:
        """ElevenLabs (de pago por caracteres) en streaming: PCM 16 bits mono a 24 kHz que va dejando en `out`
        según llega, así empieza a sonar sin esperar a la frase entera. Si falla, lo dice la voz del sistema."""
        import httpx
        try:
            if not alive():
                return
            with httpx.stream(
                "POST", f"https://api.elevenlabs.io/v1/text-to-speech/{CONFIG.elevenlabs_voice}/stream",
                params={"output_format": "pcm_24000"},  # el formato del reproductor
                headers={"xi-api-key": _elevenlabs_key()},
                json={"text": idiomas.strip_tags(text), "model_id": CONFIG.elevenlabs_model,  # detecta el idioma sola
                      "voice_settings": {"stability": 0.45, "similarity_boost": 0.8,
                                         "speed": min(1.2, max(0.7, CONFIG.tts_speed))}},  # ElevenLabs: 0,7–1,2
                timeout=30, verify=tls_verify(),  # Windows: certificados del sistema (antivirus que revisa el HTTPS)
            ) as r:
                if r.status_code >= 400:
                    r.read()
                    raise RuntimeError(f"HTTP {r.status_code} {r.text[:160]}")
                rest = b""
                for data in r.iter_bytes(4800):
                    if not alive():
                        return
                    data = rest + data
                    cut = len(data) - len(data) % 2  # PCM de 16 bits: nunca partir una muestra
                    rest = data[cut:]
                    if cut:
                        out.put(np.frombuffer(data[:cut], dtype=np.int16).astype(np.float32) / 32768.0)
        except Exception as e:  # noqa: BLE001
            out.failed = True
            console.print(f"[yellow]Voz de ElevenLabs no disponible ({type(e).__name__}: {str(e)[:160]}); uso la del sistema.[/]")
        finally:
            out.put(None)

    def _wait_for_a2dp(self, device: int | None, max_wait: float = 3.0) -> None:
        """Tras usar el micrófono, unos auriculares Bluetooth quedan unos segundos en modo
        «llamada» (8 kHz, un canal). Si hablamos en ese modo el audio puede no oírse, así que
        esperamos brevemente a que vuelvan al modo normal."""
        end = time.time() + max_wait
        while time.time() < end and _recording == 0:
            try:
                _refresh_devices()
                with _audio_lock:
                    devs = sd.query_devices()
                    idx = device if device is not None else sd.default.device[1]
                    d = devs[idx]
                if d["default_samplerate"] >= 16000 or d["max_output_channels"] >= 2:
                    return
            except Exception:  # noqa: BLE001
                return
            time.sleep(0.3)

    IDLE_CLOSE = 2.0  # s sin audio a mitad de respuesta (p. ej. mientras usa una herramienta) antes de cerrar la voz
    STALL = 2.0       # s sin que la salida acepte audio: se ha caído (el Bluetooth se ha atascado o se reinicia)
    RECOVER_WAIT = 15.0  # s esperando a que vuelva ese dispositivo (los AirPods tardan ~9 s tras reiniciar el Bluetooth)

    def _open_out(self, device: int | None, gen: int) -> None:
        # latency="high": ~45 ms de colchón en vez de ~10. Con 10 ms, cualquier parón del hilo de Python
        # (red, Whisper, la ventana) dejaba al sistema sin audio: chasquidos y «Audio IO Overload».
        self._out = _open_stream(sd.OutputStream, samplerate=self.TTS_RATE, channels=1, dtype="float32",
                                 device=device, latency="high")
        self._out_gen = gen
        try:
            name = sd.query_devices(device if device is not None else sd.default.device[1])["name"]
        except Exception:  # noqa: BLE001
            name = "?"
        self._out_name = name
        if is_bluetooth(name):  # el enlace Bluetooth tarda ~0,1 s en arrancar: que se coma silencio y no la 1.ª sílaba
            self._write_out(np.zeros(self.TTS_RATE // 10, np.float32), gen)
        _alog(f"voz abierta: {name}")

    def _write_out(self, piece: np.ndarray, gen: int) -> bool:
        """Escribe en la voz abierta lo que quepa en cada momento, en vez de la escritura de PortAudio que espera
        sin límite a que haya hueco: si la salida deja de aceptar audio durante STALL s (el Bluetooth se ha
        atascado o se está reiniciando) devuelve False en vez de dejar a Jarvis colgado. Si paran la respuesta,
        vuelve enseguida (con True: eso lo trata quien llama)."""
        last = time.monotonic()
        while len(piece) and gen == self.gen:
            try:
                n = min(self._out.write_available, len(piece))
                if n > 0:
                    self._out.write(piece[:n].reshape(-1, 1))
                    piece, last = piece[n:], time.monotonic()
                    continue
                if not self._out.active:
                    return False
            except sd.PortAudioError:
                return False
            if time.monotonic() - last > self.STALL:
                return False
            time.sleep(0.005)  # el búfer es de ~43 ms: así nunca baja de ~35 ms de audio por sonar
        return True

    def _recover_out(self, piece: np.ndarray, gen: int) -> bool:
        """La voz se ha quedado parada o no se puede abrir (el vigilante del Bluetooth lo está reiniciando, los
        cascos se han desconectado). La cierra sin esperar a lo que quedaba en el búfer y la reabre en el mismo
        dispositivo en cuanto reaparece o, si en RECOVER_WAIT s no ha vuelto, en el del sistema; y repite `piece`.
        False si la han parado o no hay dónde sonar: entonces se salta lo que quedaba de este trozo."""
        lost = self._out_name
        _alog(f"voz atascada en {lost or '?'}: la reabro cuando vuelva")
        deadline = time.monotonic() + self.RECOVER_WAIT
        while gen == self.gen:
            self._close_out(abort=True)
            time.sleep(1)
            _refresh_devices(force=True)  # la lista de PortAudio es de antes del corte
            late = time.monotonic() >= deadline
            device = _output_index(lost) if lost else None
            if device is None and lost and not late:
                continue
            try:
                self._open_out(device if device is not None else pick_output_index(), gen)
                if self._write_out(piece, gen):
                    return True
            except (sd.PortAudioError, ValueError):  # aún se está reconectando
                pass
            if late:
                break
        self._close_out(abort=True)
        if gen == self.gen:
            _alog("voz sin salida: me salto el resto del trozo")
            console.print("[yellow]La salida de audio no responde; me salto lo que quedaba por decir.[/]")
        return False

    def _close_out(self, abort: bool = False) -> None:
        """Cierra la salida de voz: esperando a que acabe de sonar lo que hay en el búfer, o al momento (abort)."""
        if self._out is not None:
            stream, self._out = self._out, None
            _close_stream(stream, abort=abort)
            _alog("voz cerrada" + (" (interrumpida)" if abort else ""))

    def _show_level(self, piece: np.ndarray) -> None:
        if self.on_level:
            self._level = float(np.sqrt(np.mean(piece ** 2)))
            self._level_ready.set()

    def _level_worker(self) -> None:
        """Pasa el volumen a las ondas desde otro hilo: pintarlas espera a la ventana y no debe frenar el audio."""
        while True:
            self._level_ready.wait()
            self._level_ready.clear()
            try:
                if self.on_level:
                    self.on_level(self._level)
                if self.on_progress and (prog := self._prog):
                    self._prog = None
                    self.on_progress(*prog)
            except Exception:  # noqa: BLE001
                pass

    def _show_progress(self, played: int, audio: np.ndarray | PcmStream) -> None:
        if not self.on_progress:
            return
        total = len(audio) if isinstance(audio, np.ndarray) else (audio.samples if audio.complete else 0)
        lag = (getattr(self._out, "latency", 0) or 0) * self.TTS_RATE  # lo escrito que aún está en el búfer
        self._prog = (self._cur_text, max(0.0, (played - lag) / self.TTS_RATE), total / self.TTS_RATE or None)
        self._level_ready.set()

    def _play_pcm(self, audio: np.ndarray | PcmStream) -> int:
        """Reproduce por el dispositivo de salida real (el audio entero o según va llegando); se puede
        interrumpir con stop(). Devuelve cuántas muestras han sonado. La salida sigue abierta para el
        trozo siguiente: la cierra _play_worker al terminar la respuesta."""
        gen = self.gen
        if self._out is not None and self._out_gen != gen:
            self._close_out(abort=True)
        device = None
        if self._out is None:  # el dispositivo se elige ya; se abre con el primer audio (con streaming aún no hay)
            device = pick_output_index()
            self._wait_for_a2dp(device)
            device = pick_output_index()
        block = 2400  # 0,1 s
        played = 0
        try:
            for part in ([audio] if isinstance(audio, np.ndarray) else audio):
                for i in range(0, len(part), block):
                    if gen != self.gen:
                        self._close_out(abort=True)  # que se calle ya: lo que quede en el búfer se descarta
                        return played
                    piece = part[i:i + block]
                    try:
                        if self._out is None:
                            self._open_out(device, gen)
                        ok = self._write_out(piece, gen)
                    except (sd.PortAudioError, ValueError):  # no abre: el dispositivo acaba de desaparecer
                        ok = False
                    if not ok and not self._recover_out(piece, gen):
                        return played
                    self._out_last = time.monotonic()
                    self._show_level(piece)
                    played += len(piece)
                    self._show_progress(played, audio)
        except Exception:
            self._close_out(abort=True)
            raise
        return played

    MIN_CHUNK_CHARS = 120   # primer trozo: en cuanto haya esto (o llegue el fin de respuesta)
    GATHER_TIMEOUT = 8.0    # seguridad: si nadie llama a flush(), hablamos igualmente

    @staticmethod
    def _split(text: str, limit: int) -> list[str]:
        """Parte un texto largo en trozos ≤ limit cortando por fin de frase."""
        pieces, cur = [], ""
        for sent in re.split(r"(?<=[.!?…])\s+", text):
            if cur and len(cur) + len(sent) + 1 > limit:
                pieces.append(cur)
                cur = sent
            else:
                cur = f"{cur} {sent}".strip()
        if cur:
            pieces.append(cur)
        return pieces

    def _synth_worker(self) -> None:
        from concurrent.futures import ThreadPoolExecutor
        pool = ThreadPoolExecutor(max_workers=4)  # todos los trozos de una respuesta se sintetizan a la vez
        while True:
            gen, text = self.q.get()
            if gen != self.gen or text is None:
                continue
            self._synth_busy = True
            parts = [text]
            total = len(text)
            deadline = time.time() + self.GATHER_TIMEOUT
            # Acumulamos hasta tener un primer trozo decente o hasta que llegue el fin de respuesta (None)
            while total < self.MIN_CHUNK_CHARS:
                try:
                    g2, more = self.q.get(timeout=max(0.05, deadline - time.time()))
                except queue.Empty:
                    break
                if g2 != self.gen:
                    continue
                if more is None:  # fin de respuesta
                    break
                parts.append(more)
                total += len(more)
            self._dispatch(gen, pool, " ".join(parts))
            # El resto de la respuesta: esperamos al fin (None) y lo mandamos todo junto
            if total >= self.MIN_CHUNK_CHARS:
                rest, deadline = [], time.time() + self.GATHER_TIMEOUT
                while True:
                    try:
                        g2, more = self.q.get(timeout=max(0.05, deadline - time.time()))
                    except queue.Empty:
                        break
                    if g2 != self.gen:
                        continue
                    if more is None:
                        break
                    rest.append(more)
                if rest:
                    self._dispatch(gen, pool, " ".join(rest))
            self._synth_busy = False

    def _dispatch(self, gen: int, pool, text: str) -> None:
        text = idiomas.tag_quoted(_clean_for_speech(text))
        for chunk in idiomas.balance(self._split(text, self.MAX_CHUNK_CHARS)):
            if not chunk:
                continue
            if self.qwen is not None:  # no es un Future: el audio llega a trozos mientras se genera
                fut = self.qwen.stream(chunk, lambda g=gen: g == self.gen)
            elif self.local is not None and self.local.model is not None:
                fut = pool.submit(self.local.synthesize, chunk)
            elif self.edge is not None and self.edge.disponible:
                fut = pool.submit(self.edge.synthesize, chunk)
            elif _elevenlabs_available():  # también suena según llega
                fut = PcmStream()
                pool.submit(self._stream_elevenlabs, chunk, fut, lambda g=gen: g == self.gen)
            elif _openai_tts_available():  # también suena según llega
                fut = PcmStream()
                pool.submit(self._stream_openai, chunk, fut, lambda g=gen: g == self.gen)
            else:
                fut = None
            with self._pending_lock:
                self._pending += 1
            self.play_q.put((gen, [chunk], fut))

    # ---- reproducción
    def _play_worker(self) -> None:
        while True:
            try:
                gen, texts, fut = self.play_q.get(timeout=0.1 if self._out is not None else None)
            except queue.Empty:  # voz abierta esperando al siguiente trozo: se cierra si la han parado o tarda
                if self._out_gen != self.gen or time.monotonic() - self._out_last > self.IDLE_CLOSE:
                    self._close_out(abort=self._out_gen != self.gen)
                continue
            if isinstance(fut, PcmStream):
                audio = fut  # suena según llega, sin esperar a que termine
            else:
                try:
                    audio = fut.result() if fut is not None else None  # espera a que termine la síntesis
                except Exception:  # noqa: BLE001
                    audio = None
            if gen != self.gen:
                with self._pending_lock:
                    self._pending -= 1
                continue
            self._set_speaking(True)
            self._cur_text = idiomas.strip_tags(" ".join(texts))
            if audio is not None:
                try:
                    if not self._play_pcm(audio) and isinstance(audio, PcmStream) and audio.failed:
                        audio = None  # Qwen falló antes de dar audio: lo dice la voz del sistema
                except Exception as e:  # noqa: BLE001
                    console.print(f"[yellow]No se pudo reproducir la voz ({e}); uso la voz del sistema.[/]")
                    audio = None
            if audio is None:
                self._close_out()  # la voz del sistema sale por su cuenta
                if IS_WIN:
                    txt = idiomas.strip_tags(" ".join(texts)).replace("'", "''")
                    cmd = ["powershell", "-NoProfile", "-Command",
                           "Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                           f"$s.Rate = 1; $s.Speak('{txt}')"]
                else:
                    cmd = ["say", "-v", CONFIG.voice, "-r", str(CONFIG.voice_rate)]
                    out = pick_output_device()
                    if out:
                        cmd += ["-a", out]
                    cmd.append(idiomas.strip_tags(" ".join(texts)))
                self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.proc.wait()
                self.proc = None
            with self._pending_lock:
                self._pending -= 1
            if not self._queued():
                self._close_out(abort=gen != self.gen)  # deja sonar el final del búfer: la voz acaba cuando acaba de verdad
                self._set_speaking(False)

    # ---- API
    def say(self, text: str, flush: bool = True) -> None:
        """Encola texto. Con flush=True (por defecto) se considera una respuesta completa."""
        if CONFIG.speak and text.strip():
            self.q.put((self.gen, text))
            if flush:
                self.q.put((self.gen, None))

    def flush(self) -> None:
        """Marca el fin de la respuesta en streaming: se sintetiza todo lo pendiente ya."""
        self.q.put((self.gen, None))

    def _queued(self) -> bool:
        return self._synth_busy or self._pending > 0 or not self.q.empty() or not self.play_q.empty()

    def busy(self) -> bool:
        """True mientras esté hablando o quede algo por sintetizar o reproducir."""
        return self.speaking.is_set() or self._queued()

    def stop(self) -> None:
        """Interrumpe lo que se esté diciendo y descarta lo pendiente."""
        self.gen += 1
        for q in (self.q, self.play_q):
            while not q.empty():
                try:
                    q.get_nowait()  # los audios huérfanos se descartan al comprobar la generación
                except queue.Empty:
                    break
                if q is self.play_q:  # ese trozo ya no llegará al reproductor: se descuenta aquí
                    with self._pending_lock:
                        self._pending = max(0, self._pending - 1)
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
        self._set_speaking(False)

    def wait(self, timeout: float = 120) -> None:
        end = time.time() + timeout
        time.sleep(0.05)
        while self.busy() and time.time() < end:
            time.sleep(0.05)


def _clean_for_speech(text: str) -> str:
    text = re.sub(r"```.*?```", " (código omitido) ", text, flags=re.S)
    # Trozo a trozo, para que al quitar el «>» de markdown no se rompan las etiquetas de idioma (<en>…</en>)
    text = idiomas.join([(lang, _clean_piece(s)) for lang, s in idiomas.segments(text)])
    return re.sub(r"[ \t]{2,}", " ", re.sub(r"«\s*»", "", text)).strip()


def _clean_piece(text: str) -> str:
    text = re.sub(r"[*_`#>|]", "", text)
    text = re.sub(r"\[(.*?)\]\(.*?\)", r"\1", text)  # enlaces markdown
    text = re.sub(r"https?://\S+", "un enlace", text)
    text = re.sub(r"\s*\(\s*[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]+\s*\)", "", text)  # «(📖)»
    return re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]", "", text)  # la voz no lee emojis


class SentenceStreamer:
    """Acumula texto en streaming y lo manda al Speaker frase a frase."""

    def __init__(self, speaker: Speaker) -> None:
        self.speaker = speaker
        self.buf = ""

    def feed(self, piece: str) -> None:
        self.buf += piece
        start = 0
        for m in re.finditer(r"([.!?…:;]+)(\s+|$)", self.buf):
            if m.end() == len(self.buf) and not self.buf.endswith(("\n", " ")):
                break
            if idiomas.is_open(self.buf[start:m.end()]):
                continue  # «<en>Help! I need somebody</en>»: no se corta dentro de un trozo en otro idioma
            self.speaker.say(self.buf[start:m.end()], flush=False)
            start = m.end()
        self.buf = self.buf[start:]

    def flush(self) -> None:
        if self.buf.strip():
            self.speaker.say(self.buf, flush=False)
        self.buf = ""
        self.speaker.flush()


# ------------------------------------------------------------------ palabra de activación
def wake_pattern() -> re.Pattern[str]:
    """Regex que detecta la palabra de activación aunque Whisper la transcriba con variantes.

    Para «jarvis» acepta Jarvis, Yarvis, Jarbis, Charvis, Garvis, Jarvi… precedido opcionalmente
    de «oye», «hey», «ey», «hola», «ok».
    """
    word = CONFIG.wake_word.strip().lower()
    if word == "jarvis":
        core = r"(?:j|y|ch|g|x|sh|ll)\s?ar[vbw]+[ieé][sz]*"
    else:
        core = re.escape(word)
    prefix = r"(?:\b(?:oye|oie|hey|ey|eh|hola|ok|okey|vale)\b[,\s]*)?"
    return re.compile(rf"{prefix}\b{core}\b[,.!?:;]*\s*", re.I)


def _normalize(text: str) -> str:
    import unicodedata
    t = unicodedata.normalize("NFD", text.lower())
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9ñ ]+", " ", t)


def wake_match(text: str) -> tuple[bool, str]:
    ok, rest = _wake_match_once(text)
    for _ in range(3):  # «¡Jarvis! ¡Jarvis!» → sin resto
        if not ok or not rest:
            break
        again, rest2 = _wake_match_once(rest)
        if not again:
            break
        rest = rest2
    return ok, rest


def _wake_match_once(text: str) -> tuple[bool, str]:
    """Devuelve (activado, resto_de_la_frase).

    Primero prueba el patrón exacto; si falla, compara fonéticamente cada palabra (y cada par de
    palabras) con «jarvis» y «oye jarvis», para aceptar transcripciones como «Poyeris», «Yeris»
    o «Charvis» que Whisper produce con audio de baja calidad (p. ej. AirPods en modo llamada).
    """
    from difflib import SequenceMatcher

    m = wake_pattern().search(text)
    if m:
        return True, wake_pattern().sub("", text, count=1).strip()
    word = CONFIG.wake_word.strip().lower()
    target, target2 = _normalize(word).replace(" ", ""), "oye" + _normalize(word).replace(" ", "")
    tokens = _normalize(text).split()
    orig = text.split()
    for i, tok in enumerate(tokens):
        cands = [(tok, i), (tok + (tokens[i + 1] if i + 1 < len(tokens) else ""), i + 1)]
        for cand, last in cands:
            if len(cand) < 4:
                continue
            r1 = SequenceMatcher(None, cand, target).ratio()
            r2 = SequenceMatcher(None, cand, target2).ratio()
            if r1 >= 0.7 or r2 >= 0.7:
                rest = " ".join(orig[last + 1:]) if last + 1 <= len(orig) else ""
                return True, rest.strip(" ,.!?¡¿:;")
    return False, text


COMMAND_START = re.compile(
    r"^\W*(?:oye\W+|hola\W+|por favor\W+|a ver\W+)?"
    r"(?:quiero que|necesito que|puedes|podrías|me puedes|me podrías|hazme el favor|"
    r"abre|abrir|cierra|entra en|ve a|vete a|busca|búscame|buscame|encuentra|pon|ponme|quita|reproduce|"
    r"dime|dame|cuéntame|cuentame|explícame|explicame|enséñame|enseñame|muéstrame|muestrame|"
    r"recuérdame|recuerdame|apunta|anota|escribe|redacta|crea|haz|ejecuta|lanza|manda|mándame|mandame|envía|envia|"
    r"lee|léeme|leeme|traduce|resume|calcula|programa|activa|desactiva|sube|baja|silencia|"
    r"qué hora|que hora|qué día|que dia|qué tiempo|que tiempo|cuánto|cuanto|cuál|cual|cómo se|como se|dónde|donde)\b",
    re.I,
)


def looks_like_command(text: str) -> bool:
    """Frase que claramente va dirigida al asistente aunque no lleve su nombre."""
    t = text.strip()
    return len(t.split()) >= 3 and bool(COMMAND_START.search(t))


def wake_sound() -> None:
    """Sonido breve para indicar que Jarvis ha oído su nombre."""
    try:
        if IS_WIN:
            import winsound
            threading.Thread(target=lambda: winsound.Beep(1200, 120), daemon=True).start()
        else:
            subprocess.Popen(["afplay", "/System/Library/Sounds/Tink.aiff"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:  # noqa: BLE001
        pass


# ------------------------------------------------------------------ micrófono
def pick_input_device() -> tuple[int | None, str]:
    """Elige el micrófono y devuelve (índice, nombre).

    Orden: JARVIS_MIC si está definido → el de entrada del sistema si es real →
    auriculares conectados → micrófono integrado.

    Si sale uno Bluetooth (AirPods…) y hay un micro externo con cable (USB, webcam), se usa ese: abrir el
    micro de unos cascos Bluetooth los pasa a modo llamada (8 kHz, mono) y todo el audio del Mac suena peor.
    """
    _refresh_devices()
    with _audio_lock:
        devices = sd.query_devices()
    inputs = [(i, d["name"]) for i, d in enumerate(devices) if d["max_input_channels"] > 0]
    if not inputs:
        return None, "ninguno"
    if CONFIG.mic != "auto":
        for i, n in inputs:
            if CONFIG.mic.lower() in n.lower():
                return i, n
        console.print(f"[yellow]No encuentro el micrófono '{CONFIG.mic}', uso automático.[/]")
    d_in = sd.default.device[0]
    if d_in >= 0 and not VIRTUAL.search(devices[d_in]["name"]) and devices[d_in]["max_input_channels"] > 0:
        choice = (d_in, devices[d_in]["name"])
    else:
        choice = next(((i, n) for i, n in inputs if HEADSET.search(n) and not VIRTUAL.search(n)), None) \
            or next(((i, n) for i, n in inputs if not VIRTUAL.search(n)), inputs[0])
    # En un Mac de sobremesa (Mac Pro, mini, Studio) la «Entrada integrada» es la toma de línea, no un micrófono:
    # si macOS la tiene como entrada y hay un micro USB (TONOR, webcam…), ese es el que se usa para hablar.
    if _transport(choice[1]) == "bltn" and "book" not in _hw_model().lower():
        return next(((i, n) for i, n in inputs if _wired_mic(n)), choice)
    if is_bluetooth(choice[1]):
        return next(((i, n) for i, n in inputs if _wired_mic(n)), choice)
    return choice


class Listener:
    """Graba una frase del micrófono con detección de silencio y la transcribe con Whisper."""

    CUE_WAIT = 1.5  # s: con micro Bluetooth, el aviso suena cuando llega audio de verdad (o, como mucho, a este tiempo)
    PREROLL = 3     # bloques de 0,1 s de antes de detectar tu voz que se guardan, para no comerse la primera sílaba
    LOST_AFTER = 3.0  # s sin bloques de un micro que sí los mandaba: se ha ido (Bluetooth reiniciándose, desconectado)
    QUICK_SILENCE = 0.4  # s de silencio que bastan si lo que llevas dicho ya es una orden cerrada («abre WhatsApp»)
    # Seguridad mínima del oído rápido de Apple (en su palabra más dudosa) para fiarse sin Whisper. Abrir la app
    # equivocada no hace daño (se cierra y ya); cerrar una por error puede cortarte lo que hacías: ahí más exigente
    QUICK_CONF = 0.3
    QUICK_CONF_OPEN = 0.1

    def __init__(self) -> None:
        from faster_whisper import WhisperModel

        console.print(f"[dim]Cargando Whisper '{CONFIG.whisper_model}' (la primera vez se descarga)…[/]")
        self.model = WhisperModel(CONFIG.whisper_model, device="cpu", compute_type="int8",
                                  cpu_threads=CONFIG.whisper_threads)
        self.on_level = None  # callable(float) con el nivel RMS del micro
        self.cancel = threading.Event()
        self.device_name = ""
        # Por qué no se pudo abrir el micro en la última escucha ("" = se abrió). Sin esto, el atajo no hacía nada y
        # solo quedaba rastro en el registro (Windows con la clavija del micro «desconectada»).
        self.mic_error = ""
        self.dead_names: dict[str, float] = {}  # micro → momento en que dio silencio absoluto
        self.on_dead = None  # callable(nombre) cuando un micro no da señal y no hay alternativa
        self._bt_warned: set[str] = set()
        # Oído rápido de Apple (oido.Ear): escribe mientras hablas; las órdenes cerradas no esperan a Whisper
        self.ear = None
        self.quick = None  # callable(texto) -> la orden cerrada que es (o None): la que resuelve el oído rápido él solo
        self.quick_text: str | None = None  # lo que entendió el oído rápido en la última escucha, si bastaba
        self.sure = None  # callable(texto) -> bool: ¿es abrir una app nombrándola tal cual? (basta con poca seguridad)
        self.on_transcribing = None  # callable() justo antes de que Whisper empiece (tarda ~2,7 s)
        # Escriba de ElevenLabs: transcribe en streaming mientras hablas (solo al tocar o mantener el atajo, no en
        # manos libres, que oye todo lo que se dice cerca). Si falla, Whisper.
        self.escriba = None
        if CONFIG.stt == "elevenlabs" or (CONFIG.stt == "auto" and _elevenlabs_key()):
            from .escriba import Escriba
            self.escriba = Escriba(_elevenlabs_key, CONFIG.language, self._prompt)
        self.on_partial = None  # callable(texto): lo que el escriba lleva entendido mientras hablas
        self.nube = False  # ¿esta escucha va al escriba?
        self._sesion = None  # la sesión del escriba de la última frase grabada
        self._use(pick_input_device()[1])
        _micro_listo()  # Windows: el micro queda abierto ya, para no comerse el principio de la primera orden

    def _use(self, name: str) -> None:
        """Anota el micro elegido; si es Bluetooth avisa una vez de lo que supone para el resto del audio."""
        if name == self.device_name:
            return
        self.device_name = name
        console.print(f"[dim]Micrófono: {name}[/]")
        if is_bluetooth(name) and name not in self._bt_warned:
            self._bt_warned.add(name)
            console.print(f"[dim]  «{name}» es Bluetooth: mientras te escucho pasa a modo llamada y el resto del "
                          "audio del Mac se oye peor un momento. Con un micro USB conectado lo uso a él y se evita.[/]")

    def _fallback_device(self, current: int | None) -> tuple[int | None, str]:
        """Otro micrófono real distinto del actual (micro de MacBook, webcam, USB…).

        En un Mac de sobremesa «Built-in Input» es la toma de línea, no un micrófono: no sirve
        como respaldo, así que en ese caso seguimos con el micro actual y lo reintentamos.
        """
        with _audio_lock:
            devices = sd.query_devices()
        is_line_in = "macbook" not in platform.node().lower() and "book" not in _hw_model().lower()
        real = [(i, d["name"]) for i, d in enumerate(devices)
                if d["max_input_channels"] > 0 and i != current and not VIRTUAL.search(d["name"])
                and d["name"] not in self.dead_names]
        for i, n in real:
            if is_line_in and ("built-in" in n.lower() or _transport(n) == "bltn"):  # «Entrada integrada» en español
                continue
            if "line" in n.lower():
                continue
            return i, n
        return current, self.device_name

    def record_utterance(self, wait_for_speech: float | None = None, cue: bool = False) -> np.ndarray | None:
        """Espera a que haya voz, graba hasta `silence_seconds` de silencio y devuelve el audio.

        Si el micrófono elegido (p. ej. unos AirPods) devuelve silencio absoluto durante 1 s,
        cambia automáticamente al micrófono integrado. Con `cue`, suena el aviso de que te escucha.
        """
        device, name = pick_input_device()  # se resuelve en cada escucha (auriculares en caliente)
        if name in self.dead_names:
            if time.time() - self.dead_names[name] > 30:  # lo reintentamos cada 30 s
                del self.dead_names[name]
            else:
                device, name = self._fallback_device(device)
        self.cancel.clear()
        self.quick_text = None
        for intento in range(2):
            self._use(name)
            result = self._record_from(device, wait_for_speech, cue=cue and intento == 0)
            if isinstance(result, str) and result == "lost":
                # No es un micro mudo: ha desaparecido. Se deja al sistema recolocarse y se vuelve a elegir
                # micro con la lista de dispositivos al día (la de PortAudio es de antes del corte).
                if not self._pause(2.0):
                    return None
                _refresh_devices(force=True)
                device, name = pick_input_device()
                continue
            if not (isinstance(result, str) and result == "dead"):
                return result
            self.dead_names[name] = time.time()
            dead = name
            device, name = self._fallback_device(device)
            if name == dead:
                if time.time() - getattr(self, "_last_dead_log", 0) > 30:
                    self._last_dead_log = time.time()
                    console.print(f"[yellow]El micrófono «{dead}» no envía audio; lo reintento cada pocos segundos.[/]")
                self.dead_names.pop(dead, None)  # no lo descartamos: es el único micro real
                if self.on_dead:
                    try:
                        self.on_dead(dead)
                    except Exception:  # noqa: BLE001
                        pass
                self._pause(5.0)  # con el micro cerrado (o hasta cancelar)
                return None
            console.print(f"[yellow]El micrófono «{dead}» no da señal; pruebo con «{name}».[/]")
        return None

    def _pause(self, seconds: float) -> bool:
        """Espera `seconds` con el micro cerrado. False si mientras tanto han cancelado la escucha."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if self.cancel.is_set():
                return False
            time.sleep(0.1)
        return True

    def _cue_first(self, cue: bool) -> bool:
        """Aviso de que te escucha. Con un micro normal suena ya, antes de abrirlo, como siempre. Con uno
        Bluetooth se deja para cuando llegue audio de verdad (devuelve True): al abrirlo, los cascos tardan
        ~1 s en pasar a modo llamada, el aviso se cortaba en el cambio y lo que dijeras antes se perdía."""
        if cue and is_bluetooth(self.device_name):
            return True
        if cue:
            wake_sound()
        return False

    def _record_from(self, device: int | None, wait_for_speech: float | None, cue: bool = False):
        """Graba desde `device`. Devuelve audio, None (sin voz / cancelado), "dead" (sin señal) o "lost" (mandaba
        audio y ha dejado de hacerlo: lo que hubieras dicho se descarta, mejor que ejecutar media orden)."""
        frames: list[np.ndarray] = []
        pre: deque[np.ndarray] = deque(maxlen=self.PREROLL)
        started = False
        streaming = False  # ¿el oído rápido de Apple está oyendo esta frase?
        sesion = None  # el escriba de ElevenLabs, si esta escucha lo usa
        terminada = False
        live = False  # ¿ha llegado ya audio de verdad? (los AirPods mandan ceros ~1 s al abrir el micro)
        silent_for = 0.0
        waited = 0.0
        dead_blocks = 0
        block = 0.1
        thr = CONFIG.silence_threshold
        noise: list[float] = []
        q: queue.Queue[np.ndarray] = queue.Queue()
        late_cue = self._cue_first(cue)

        def cb(indata, _frames, _time, _status) -> None:
            q.put(indata[:, 0].copy())

        stream = _abrir_micro(device, self.device_name, q, cb)  # en Windows, el micro listo (con lo de antes)
        opened = last_chunk = time.monotonic()
        delivered = False
        _alog(f"micro abierto: {self.device_name}" + (" (Bluetooth)" if is_bluetooth(self.device_name) else ""))
        try:
            while True:
                try:
                    chunk = q.get(timeout=0.25)
                    last_chunk = time.monotonic()
                    delivered = True
                except queue.Empty:
                    if self.cancel.is_set():
                        return None
                    if delivered and time.monotonic() - last_chunk >= self.LOST_AFTER:
                        _alog(f"micro perdido: {self.device_name}")
                        return "lost"
                    if time.monotonic() - last_chunk >= 6.0:  # si el micro no entrega nada en 6 s → sin señal
                        return "dead"
                    chunk = None
                if chunk is not None and not live and float(np.abs(chunk).max()) > 0.0:
                    live = True
                    _alog(f"micro con señal a los {(time.monotonic() - opened) * 1000:.0f} ms")
                if late_cue and (live or time.monotonic() - opened >= self.CUE_WAIT):
                    late_cue = False
                    wake_sound()
                if chunk is None:
                    continue
                level = float(np.sqrt(np.mean(chunk ** 2)))
                if self.on_level:
                    try:
                        self.on_level(level)
                    except Exception:  # noqa: BLE001
                        pass
                if self.cancel.is_set():
                    return None
                if not started:
                    dead_blocks = dead_blocks + 1 if float(np.abs(chunk).max()) == 0.0 else 0
                    if dead_blocks >= 60:  # 6 s de ceros exactos (los AirPods tardan en activar el micro)
                        return "dead"
                    if not live:  # aún no llega audio: ni es ruido de fondo ni cuenta como espera
                        continue
                    if len(noise) < 5:  # medio segundo de ruido de fondo → umbral adaptativo
                        noise.append(level)
                        if len(noise) == 5:
                            thr = max(CONFIG.silence_threshold, float(np.median(noise)) * 3.5)
                    if level > thr:
                        started = True
                        frames.extend(pre)  # el arranque suave de la palabra, que aún no pasaba del umbral
                        frames.append(chunk)
                        streaming = self._begin_ear()
                        for c in frames if streaming else ():
                            self.ear.feed(c)  # type: ignore[union-attr]
                        sesion = self._escriba_empieza() if self.nube else None
                        for c in frames if sesion else ():
                            sesion.feed(c)  # type: ignore[union-attr]
                    else:
                        pre.append(chunk)
                        waited += block
                        if wait_for_speech is not None and waited >= wait_for_speech:
                            return None
                    continue
                frames.append(chunk)
                if streaming:
                    self.ear.feed(chunk)  # type: ignore[union-attr]
                if sesion:
                    sesion.feed(chunk)
                silent_for = silent_for + block if level < thr else 0.0
                if silent_for >= CONFIG.silence_seconds or len(frames) * block >= CONFIG.max_utterance_seconds:
                    break
                if streaming and silent_for >= self.QUICK_SILENCE and self._is_quick(self.ear.partial()):  # type: ignore[union-attr]
                    break  # lo dicho ya es una orden completa: como Siri, no espera al silencio largo
            terminada = True
        finally:
            _cerrar_micro(stream)
            _alog(f"micro cerrado ({time.monotonic() - opened:.1f} s)")
            if sesion and not terminada:
                sesion.cancelar()
        audio = np.concatenate(frames)
        audio = audio if len(audio) > SAMPLE_RATE * 0.4 else None
        if sesion:
            if audio is None:
                sesion.cancelar()
            else:
                sesion.terminar()  # que vaya confirmando el texto mientras miramos el oído rápido
                self._sesion = sesion
        if streaming:
            self.quick_text = self._finish_ear()
        return audio

    def _order(self, text: str):
        """La orden cerrada que es este texto (lo que devuelva `quick`), o None si no lo es."""
        try:
            return self.quick(text) if text and self.quick else None
        except Exception:  # noqa: BLE001
            return None

    def _is_quick(self, text: str) -> bool:
        return bool(self._order(text))

    def _begin_ear(self) -> bool:
        """Empieza una frase en el oído rápido. False (y lo apunta) si no está listo: entonces solo Whisper."""
        if not self.ear:
            return False
        if self.ear.begin():
            return True
        _alog(f"oído rápido no listo{': ' + self.ear.error if self.ear.error else ''}")
        return False

    def _finish_ear(self) -> str | None:
        """Cierra la frase en el oído rápido. Su texto si es una orden que resuelve él solo (entonces no hace falta
        Whisper); None si no. Siempre espera al texto final (~50 ms): lo parcial va algo por detrás de tu voz, y al
        soltar el atajo nada más acabar aún decía «Abre» sin «WhatsApp»."""
        ear = self.ear
        final = ear.end(timeout=0.6)  # type: ignore[union-attr]
        if ear.retried:  # type: ignore[union-attr]
            _alog(f"oído rápido: Apple falló («{ear.retried}»); repetida de golpe → «{final}»")  # type: ignore[union-attr]
        order = self._order(final or "")
        if not order and final and self.sure:
            # Lo más probable para Apple no es una orden, pero quizá sí otra de sus posibilidades («Habrá algo» /
            # «Abre Apple Music»): vale si abre una app nombrándola tal cual y ninguna otra es una orden distinta
            alt = next((a for a in ear.alts if self.sure(a)), None)  # type: ignore[union-attr]
            if alt and all(self._order(a) in (None, self._order(alt)) for a in ear.alts):  # type: ignore[union-attr]
                _alog(f"oído rápido: «{final}» no es una orden, pero su alternativa «{alt}» sí")
                final, order = alt, self._order(alt)
        if not order:  # no es una orden cerrada, o no ha contestado a tiempo: Whisper
            failed = f"Apple: {ear.failure}" if ear.failure else "no ha oído voz"  # type: ignore[union-attr]
            alts = f" (otras: {', '.join(ear.alts)})" if ear.alts else ""  # type: ignore[union-attr]
            _alog(f"oído rápido: «{final}» no es una orden cerrada{alts} → Whisper" if final
                  else f"oído rápido: sin texto ({failed if final == '' else 'no contesta a tiempo'}) → Whisper")
            return None
        # Con voces de prueba, sus órdenes equivocadas tenían muy poca seguridad («abre CapCut» → «Abre Google», 0,00)
        # o una alternativa que era otra orden («Abrir WhatsApp» / «Cierra WhatsApp»)
        doubt = next((a for a in ear.alts if self._order(a) not in (None, order)), None)  # type: ignore[union-attr]
        need = self.QUICK_CONF_OPEN if order[0] == "abrir" else self.QUICK_CONF
        # Apple duda de las palabras en inglés o de marca aunque las acierte («Abre Apple Music», seguridad 0,04):
        # si nombra una app tal cual, basta para abrirla
        named = bool(self.sure and self.sure(final))
        if doubt or (ear.conf < need and not named):  # type: ignore[union-attr]
            why = f"también pudo ser «{doubt}»" if doubt else f"seguridad {ear.conf:.2f}"  # type: ignore[union-attr]
            _alog(f"oído rápido dudoso: «{final}» ({why}) → Whisper")
            console.print(f"[dim]⚡ Oído de Apple dudoso ({why}): {final} → Whisper[/]")
            return None
        _alog(f"oído rápido: «{final}» ({ear.last_ms:.0f} ms, seguridad {ear.conf:.2f}"  # type: ignore[union-attr]
              + (", nombra la app tal cual)" if named else ")"))
        console.print(f"[dim]⚡ Oído de Apple ({ear.last_ms:.0f} ms"  # type: ignore[union-attr]
                      + (", repetida tras un fallo" if ear.retried else "") + f"): {final}[/]")  # type: ignore[union-attr]
        return final

    @staticmethod
    def _prompt() -> str:
        """Pista corta para Whisper: una frase en español con «Jarvis» y tus 3 artistas más escuchados.
        Una lista larga de nombres le hacía inventárselos cuando el audio llega flojo («Emma Butler, Keita…»)
        o pasarse al inglés; una frase normal lo deja en español y acierta igual los nombres."""
        artists = ["Billie Eilish", "Estopa", "Queen"]
        if sys.platform == "darwin":
            try:
                from .music import _HISTORY
                mine = [a for a in _HISTORY.read_text().splitlines() if a.strip()][:3]
                artists = mine + artists[len(mine):]
            except Exception:  # noqa: BLE001
                pass
        ask = "¿qué tiempo hace hoy?"
        return (f"{CONFIG.wake_word.strip().title()}, {ask} "
                f"Pon música de {artists[0]}, {artists[1]} o {artists[2]}.")

    def _thinking(self) -> None:
        if self.on_transcribing:  # la isla deja de parecer que escucha: está pensando
            try:
                self.on_transcribing()
            except Exception:  # noqa: BLE001
                pass

    def _whisper(self, audio: np.ndarray) -> str:
        segments, _ = self.model.transcribe(
            audio, language=CONFIG.language, beam_size=2, vad_filter=True,
            condition_on_previous_text=False,
            initial_prompt=self._prompt(),  # «Jarvis» y tus artistas, para que los entienda bien
        )
        return " ".join(s.text.strip() for s in segments).strip()

    def transcribe(self, audio: np.ndarray) -> str:
        self._thinking()
        t0 = time.monotonic()
        text = self._whisper(audio)
        _alog(f"Whisper: «{text}» ({(time.monotonic() - t0) * 1000:.0f} ms)")
        return text

    # Lo que se espera al escriba tras soltar (suele tardar ~0,2 s); si no llega, Whisper
    ESCRIBA_ESPERA = 1.5
    # De momento, Whisper también transcribe en segundo plano lo que dio el escriba y lo apunta en audio.log, para
    # comparar los dos con tu voz de verdad (no retrasa nada: la respuesta ya va con el texto del escriba)
    ESCRIBA_COMPARAR = True

    def _escriba_empieza(self):
        if not self.escriba:
            return None
        sesion = self.escriba.empezar(self.on_partial)
        if sesion is None and self.escriba.motivo:
            _alog(f"escriba parado un rato ({self.escriba.motivo}) → Whisper")
        return sesion

    def _escriba_texto(self, audio: np.ndarray) -> str | None:
        """El texto del escriba de la frase recién grabada, o None si no lo hay (entonces, Whisper)."""
        sesion, self._sesion = self._sesion, None
        if sesion is None:
            return None
        self._thinking()
        t0 = time.monotonic()
        text = sesion.texto(self.ESCRIBA_ESPERA)
        ms = (time.monotonic() - t0) * 1000
        if not text:
            _alog(f"escriba: {sesion.error or 'sin texto'} ({ms:.0f} ms) → Whisper")
            return None
        _alog(f"escriba: «{text}» ({ms:.0f} ms tras soltar; conexión {sesion.connect_ms:.0f} ms)")
        if self.ESCRIBA_COMPARAR:
            def comparar() -> None:
                try:
                    t1 = time.monotonic()
                    _alog(f"Whisper (para comparar): «{self._whisper(audio)}» ({(time.monotonic() - t1) * 1000:.0f} ms)")
                except Exception:  # noqa: BLE001
                    pass
            threading.Thread(target=comparar, daemon=True).start()
        return text

    def _escriba_descarta(self) -> None:
        sesion, self._sesion = self._sesion, None
        if sesion:
            sesion.cancelar()

    def listen(self, wait_for_speech: float | None = None, cue: bool = False, nube: bool = False) -> str:
        """Escucha una frase. Con `nube` (al tocar el atajo) la transcribe el escriba de ElevenLabs mientras hablas."""
        self._sesion = None
        self.nube = nube and self.escriba is not None
        self.mic_error = ""
        try:
            audio = self.record_utterance(wait_for_speech, cue)
        except Exception as e:  # noqa: BLE001
            self._escriba_descarta()
            console.print(f"[red]Error de micrófono: {e}[/]")
            self.mic_error = str(e) or "error"
            # Suele ser un micro que acaba de desaparecer (Bluetooth reiniciándose): sin la pausa, el modo manos
            # libres reintentaría sin parar, y con la lista de dispositivos de antes del corte.
            self._pause(1.0)
            _refresh_devices(force=True)
            return ""
        finally:
            self.nube = False
        if audio is None:
            self._escriba_descarta()
            return ""
        if self.quick_text:  # orden cerrada que ya entendió el oído rápido: sin Whisper
            self._escriba_descarta()
            return self.quick_text
        return self._escriba_texto(audio) or self.transcribe(audio)

    def listen_while(self, release: threading.Event, cue: bool = False) -> str:
        """Pulsar para hablar: graba todo mientras mantienes el atajo (aunque hagas pausas) y
        transcribe al soltar. Sin detección de silencio: el final lo marca el usuario."""
        self.mic_error = ""
        device, name = pick_input_device()
        self._use(name)
        frames: list[np.ndarray] = []
        q: queue.Queue[np.ndarray] = queue.Queue()
        late_cue = self._cue_first(cue)
        try:
            # En Windows, el micro listo: empieza con lo de justo antes de pulsar (abrirlo tarda ~0,45 s)
            stream = _abrir_micro(device, name, q, lambda d, *_: q.put(d[:, 0].copy()))
        except Exception as e:  # noqa: BLE001
            console.print(f"[red]Error de micrófono: {e}[/]")
            self.mic_error = str(e) or "error"
            _refresh_devices(force=True)  # la próxima vez, con la lista de dispositivos al día
            return ""
        opened = time.monotonic()
        live = False
        streaming = self._begin_ear()  # el oído rápido escribe mientras lo mantienes
        self._sesion = None
        sesion = self._escriba_empieza()  # y el escriba también (conecta ya: al llegar tu voz está listo)
        _alog(f"micro abierto: {name}" + (" (Bluetooth)" if is_bluetooth(name) else ""))
        try:
            while not release.is_set() and not self.cancel.is_set():
                if len(frames) * 0.1 >= CONFIG.max_utterance_seconds * 3:  # tope de seguridad (~2 min)
                    break
                try:
                    chunk = q.get(timeout=0.2)
                except queue.Empty:
                    chunk = None
                if chunk is not None and not live and float(np.abs(chunk).max()) > 0.0:
                    live = True
                    _alog(f"micro con señal a los {(time.monotonic() - opened) * 1000:.0f} ms")
                if late_cue and (live or time.monotonic() - opened >= self.CUE_WAIT):
                    late_cue = False
                    wake_sound()
                if chunk is None or not live:  # los ceros de antes de que llegue audio no se guardan
                    continue
                frames.append(chunk)
                if streaming:
                    self.ear.feed(chunk)  # type: ignore[union-attr]
                if sesion:
                    sesion.feed(chunk)
                if self.on_level:
                    try:
                        self.on_level(float(np.sqrt(np.mean(chunk ** 2))))
                    except Exception:  # noqa: BLE001
                        pass
            while not q.empty():  # lo último que dijiste justo antes de soltar
                frames.append(q.get_nowait())
                if streaming:
                    self.ear.feed(frames[-1])  # type: ignore[union-attr]
                if sesion:
                    sesion.feed(frames[-1])
        except BaseException:
            if sesion:
                sesion.cancelar()
            raise
        finally:
            _cerrar_micro(stream)
            _alog(f"micro cerrado ({time.monotonic() - opened:.1f} s)")
        audio = np.concatenate(frames) if frames else None
        if self.cancel.is_set() or audio is None or len(audio) <= SAMPLE_RATE * 0.4:
            if sesion:
                sesion.cancelar()
            if self.cancel.is_set() or audio is None:
                return ""
            sesion = None
        if sesion:
            sesion.terminar()  # que vaya confirmando el texto mientras miramos el oído rápido
            self._sesion = sesion
        if streaming and (text := self._finish_ear()):
            self._escriba_descarta()
            return text
        if len(audio) <= SAMPLE_RATE * 0.4:
            return ""
        return self._escriba_texto(audio) or self.transcribe(audio)

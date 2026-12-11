"""Vigilante (modo escucha): mientras está activo, oye la habitación por el micro del Mac y te avisa por Telegram.

- Lo enciendes y apagas por Telegram: /escucha on, /escucha off (o «activa el modo escucha»).
- El audio llega de Micro Remoto (micro-remoto/, en esta misma carpeta), que se arranca solo si no está en
  marcha. Así el micro lo abre un único programa y el aviso trae el enlace para escucharlo en directo.
- Detecta presencia comparando cada trozo de 0,1 s con el ruido de fondo, que va aprendiendo solo.
- Lo que se dice se transcribe en este Mac con Whisper (el audio no sale del Mac). Al acabar cada episodio,
  Claude resume la transcripción (solo el texto).
- Cuando en un episodio se oyen voces, guarda los tramos con voz en ~/.jarvis/vigilante/grabaciones (un .m4a con
  su transcripción en .txt, durante JARVIS_VIGILANTE_DIAS días) y te los manda por Telegram para revisarlos luego.
  /escucha grabaciones los lista y /escucha grabacion N te reenvía uno. /escucha grabar off deja de guardarlos.
"""
from __future__ import annotations

import collections
import datetime as dt
import json
import os
import queue
import re
import shutil
import subprocess
import threading
import time
import unicodedata
from typing import Any, Callable

import httpx
import numpy as np
from rich.console import Console

from .config import CONFIG, DATA_DIR, PROJECT_DIR

console = Console()

MICRO_DIR = PROJECT_DIR / "micro-remoto"
MICRO_URL = "http://localhost:8765"
STATE_FILE = DATA_DIR / "vigilante.json"
GRAB_DIR = DATA_DIR / "vigilante" / "grabaciones"
MICRO_LOG = DATA_DIR / "micro-remoto.log"
TOOLS_PATH = "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"

RATE = 16000
FRAME = 1600                 # 0,1 s
PREROLL_FRAMES = 20          # al empezar un episodio se transcribe también lo de 2 s antes
SEG_SILENCE_S = 1.2          # un trozo se manda a transcribir tras 1,2 s de calma…
SEG_MAX_S = 25.0             # …o al llegar a 25 s
EPISODE_END_S = 90.0         # 90 s sin actividad = fin del episodio (y resumen)
TRANSCRIPT_EVERY_S = 45.0    # durante un episodio, lo transcrito llega en tandas cada 45 s como mucho
NO_AUDIO_ALERT_S = 60.0      # sin audio del micro durante 1 min (¿lo han pausado o desconectado?) → aviso
MIN_DB = -58.0               # por debajo de esto nunca cuenta como actividad
CLIP_MIN_PALABRAS = 4        # se guarda el audio si en el episodio se entienden al menos 4 palabras
CLIP_MAX_S = 300.0           # con mucha conversación, el audio llega en partes de 5 min de voz
CLIP_HUECO_S = 0.4           # silencio entre tramos de voz en el clip
# dB por encima del ruido de fondo y cuántos trozos de 0,1 s activos en 1,5 s hacen falta para avisar
SENSIBILIDAD = {"alta": (6.0, 2), "media": (9.0, 3), "baja": (13.0, 5)}

# Frases que Whisper se inventa con ruido o silencio
_HALLUCINATION = re.compile(
    r"subt[ií]tul|amara\.org|gracias por ver|suscr[ií]bete|dale a like|www\.|\.com\b|^\W*$", re.I)


def _ulaw_table() -> np.ndarray:
    i = np.arange(256)
    u = ~i & 0xFF
    t = (((u & 0x0F) << 3) + 0x84) << ((u >> 4) & 0x07)
    return (np.where(u & 0x80, 0x84 - t, t - 0x84) / 32768.0).astype(np.float32)


ULAW = _ulaw_table()


def _norm(text: str) -> str:
    """minúsculas y sin tildes, para buscar palabras clave"""
    text = unicodedata.normalize("NFD", text.lower())
    return "".join(c for c in text if unicodedata.category(c) != "Mn")


def _hora(t: float) -> str:
    return dt.datetime.fromtimestamp(t).strftime("%H:%M:%S")


def _duracion(s: float) -> str:
    s = int(round(s))
    return f"{s} s" if s < 60 else f"{s // 60} min {s % 60:02d} s" if s < 3600 else f"{s // 3600} h {s % 3600 // 60} min"


# ---------------------------------------------------------------- Micro Remoto

_arranque = threading.Lock()


def micro_estado(timeout: float = 3.0) -> dict[str, Any] | None:
    try:
        r = httpx.get(f"{MICRO_URL}/api/state", timeout=timeout)
        return r.json() if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None


def asegurar_micro_remoto() -> dict[str, Any] | None:
    """Arranca Micro Remoto si no está en marcha. Va aparte de Jarvis: sigue funcionando aunque Jarvis se cierre."""
    if st := micro_estado():
        return st
    node = shutil.which("node", path=TOOLS_PATH)
    if not node or not (MICRO_DIR / "server.js").exists():
        return None
    with _arranque:
        if st := micro_estado():
            return st
        with open(MICRO_LOG, "a") as log:
            subprocess.Popen([node, str(MICRO_DIR / "server.js")], cwd=MICRO_DIR, stdin=subprocess.DEVNULL,
                             stdout=log, stderr=log, start_new_session=True, env={**os.environ, "PATH": TOOLS_PATH})
        for _ in range(240):  # la primera vez compila el capturador de audio (hasta ~2 min)
            time.sleep(0.5)
            if st := micro_estado():
                console.print("[dim]Micro Remoto arrancado.[/]")
                return st
    return None


def _enlaces(st: dict[str, Any]) -> tuple[str, str]:
    """(url del audio para el vigilante, enlace para escucharlo desde el móvil)"""
    links = st.get("links") or []
    if not links:
        raise RuntimeError("Micro Remoto no da ningún enlace")
    m = re.search(r"/l/([^/]+)/", links[0]["url"])
    if not m:
        raise RuntimeError("enlace de Micro Remoto inesperado")
    movil = next((l["url"] for l in links if l.get("kind") == "tailscale"), links[0]["url"])
    return f"{MICRO_URL}/l/{m.group(1)}/ulaw", movil


# ---------------------------------------------------------------- detección

class Detector:
    """Decide si hay actividad: cada trozo de 0,1 s se compara con el ruido de fondo de los últimos 2 minutos."""

    def __init__(self, sensibilidad: str) -> None:
        self.margen, self.minimo = SENSIBILIDAD.get(sensibilidad, SENSIBILIDAD["media"])
        self.niveles: collections.deque[float] = collections.deque(maxlen=1200)
        self.recientes: collections.deque[bool] = collections.deque(maxlen=15)
        self.fondo: float | None = None
        self._n = 0

    def push(self, frame: np.ndarray) -> tuple[bool, bool]:
        """(este trozo está por encima del fondo, hay actividad sostenida para avisar)"""
        db = 20 * np.log10(float(np.sqrt(np.mean(frame * frame))) + 1e-9)
        self.niveles.append(db)
        self._n += 1
        if self._n >= 30 and (self.fondo is None or self._n % 10 == 0):  # 3 s para calibrar; luego cada segundo
            self.fondo = float(np.percentile(self.niveles, 20))
        if self.fondo is None:
            return False, False
        activo = db > max(self.fondo + self.margen, MIN_DB)
        self.recientes.append(activo)
        return activo, sum(self.recientes) >= self.minimo


# ---------------------------------------------------------------- vigilante

class Vigilante:
    def __init__(self) -> None:
        self.estado = self._cargar()
        self.enviar: Callable[[str], Any] = lambda text: console.print(f"[magenta]vigilante →[/] {text}")
        # (ruta, pie, título) → manda un audio. None = solo se guardan en el Mac.
        self.enviar_audio: Callable[[str, str, str], Any] | None = None
        self.hablando: Callable[[], bool] = lambda: False  # Jarvis hablando por los altavoces (se ignora)
        self.resumir: Callable[[str], str] = self._resumir_con_claude
        self._stop = threading.Event()
        self._hilo: threading.Thread | None = None
        self._lock = threading.RLock()
        self._salida: queue.Queue[Any] = queue.Queue()  # textos o envíos de audio (funciones)
        self._cola: queue.Queue[Any] = queue.Queue()  # trozos de audio para transcribir
        self._whisper: Any = None
        self._movil = ""  # enlace de Micro Remoto para escuchar desde el móvil
        self._trabajador: threading.Thread | None = None
        self._enviador: threading.Thread | None = None
        self._reset_audio()

    # ------------------------------------------------------------ estado guardado
    def _cargar(self) -> dict[str, Any]:
        defecto = {"activo": False, "sensibilidad": "media", "grabar": True,
                   "palabras": [CONFIG.user_name] if CONFIG.user_name else []}
        try:
            data = json.loads(STATE_FILE.read_text())
            return {**defecto, **{k: data[k] for k in defecto if k in data}}
        except (OSError, ValueError):
            return defecto

    def _guardar(self) -> None:
        STATE_FILE.write_text(json.dumps(self.estado, ensure_ascii=False))

    @property
    def activo(self) -> bool:
        return self._hilo is not None and self._hilo.is_alive()

    # ------------------------------------------------------------ comandos (Telegram)
    @staticmethod
    def interpretar(texto: str) -> str | None:
        """/escucha … o «activa/desactiva el modo escucha» → la orden («on», «off», «palabras …», «» = estado).
        None si el mensaje no va con el vigilante. Es instantáneo: se puede llamar desde el bucle de Telegram."""
        raw = texto.strip()
        t = _norm(raw)
        if re.fullmatch(r"/escucha(@\w+)?(\s.*)?", t, flags=re.S):
            return re.sub(r"^/escucha(@\w+)?\s*", "", raw, flags=re.I)  # sin normalizar: «cajón» con tilde
        if re.search(r"\bmodo (de )?escucha\b|\bvigilante\b", t) and len(t) < 80:
            if re.search(r"\b(activad|encendid|apagad|desactivad)[oa]s?\b", t):  # «¿está activado?» = pregunta
                return ""
            if re.search(r"\b(desactiva\w*|apaga\w*|quita\w*|deten\w*|desconecta\w*|off|para (el|la|ya))\b", t):
                return "off"
            if re.search(r"\b(activa\w*|enciende\w*|pon|ponlo|conecta\w*|arranca\w*|on)\b", t):
                return "on"
            if re.search(r"\b(como|estado|esta)\b", t):
                return ""
        return None

    def atajo(self, texto: str) -> str | None:
        orden = self.interpretar(texto)
        return None if orden is None else self.comando(orden)

    def comando(self, args: str) -> str:
        args = args.strip()
        orden, _, resto = args.partition(" ")
        orden = _norm(orden)
        if orden in ("on", "activar", "activa", "encender", "enciende", "si"):
            return self.encender()
        if orden in ("off", "desactivar", "desactiva", "apagar", "apaga", "no"):
            return self.apagar()
        if orden == "palabras":
            return self.fijar_palabras(resto)
        if orden == "sensibilidad":
            return self.fijar_sensibilidad(resto)
        if orden == "grabar":
            return self.fijar_grabar(resto)
        if orden in ("grabaciones", "clips"):
            return self.listar_grabaciones()
        if orden in ("grabacion", "clip", "audio"):
            return self.reenviar_grabacion(resto)
        return self.resumen_estado()

    def resumen_estado(self) -> str:
        palabras = ", ".join(self.estado["palabras"]) or "ninguna"
        cab = "🛡 Modo escucha ACTIVADO." if self.activo else "Modo escucha apagado."
        grabar = "sí" if self.estado.get("grabar", True) else "no"
        return (f"{cab}\nSensibilidad: {self.estado['sensibilidad']} · Palabras clave: {palabras} · "
                f"Guarda el audio con voces: {grabar}\n\n"
                "/escucha on · /escucha off\n"
                "/escucha palabras nombre, cajón, … (o «ninguna»)\n"
                "/escucha sensibilidad alta | media | baja\n"
                "/escucha grabaciones · /escucha grabacion 1 · /escucha grabar on | off")

    # ------------------------------------------------------------ grabaciones
    def fijar_grabar(self, texto: str) -> str:
        valor = _norm(texto.strip())
        if valor in ("on", "si", "activar", "activa"):
            self.estado["grabar"] = True
        elif valor in ("off", "no", "desactivar", "desactiva"):
            self.estado["grabar"] = False
        else:
            return "Dime /escucha grabar on o /escucha grabar off."
        with self._lock:
            self._guardar()
        return ("Guardaré el audio de los momentos con voces." if self.estado["grabar"]
                else "Ya no guardaré audio (sigo avisándote y transcribiendo).")

    @staticmethod
    def grabaciones() -> list[Any]:
        """Las grabaciones guardadas, de la más nueva a la más vieja."""
        return sorted(GRAB_DIR.glob("*/*.m4a"), key=lambda p: p.stat().st_mtime, reverse=True)

    def listar_grabaciones(self) -> str:
        files = self.grabaciones()
        if not files:
            return "No hay grabaciones guardadas."
        lineas = []
        for i, f in enumerate(files[:15], 1):
            txt = f.with_suffix(".txt")
            primera = ""
            try:
                primera = next((l.split("] ", 1)[-1] for l in txt.read_text().splitlines() if l.startswith("[")), "")
            except OSError:
                pass
            fecha = dt.datetime.strptime(f"{f.parent.name} {f.stem[:8]}", "%Y-%m-%d %H-%M-%S")
            lineas.append(f"{i}. {fecha:%d/%m %H:%M} · «{primera[:60]}»")
        mas = f"\n(y {len(files) - 15} más en el Mac)" if len(files) > 15 else ""
        return "🎙 Grabaciones (la 1 es la más reciente):\n" + "\n".join(lineas) + mas + \
            "\n\nPara oír una: /escucha grabacion 1"

    def reenviar_grabacion(self, texto: str) -> str:
        files = self.grabaciones()
        m = re.search(r"\d+", texto)
        n = int(m.group()) if m else 1
        if not files or not 1 <= n <= len(files):
            return "No tengo esa grabación. /escucha grabaciones las lista."
        if self.enviar_audio is None:
            return f"La grabación está en el Mac: {files[n - 1]}"
        f = files[n - 1]
        self._emitir(lambda: self.enviar_audio(str(f), self._pie(f), f.stem))  # type: ignore[misc]
        return f"Te mando la grabación {n}…"

    @staticmethod
    def _pie(f: Any) -> str:
        try:
            return f.with_suffix(".txt").read_text()[:1000]
        except OSError:
            return ""

    def _guardar_clip(self, ep: dict[str, Any], parte: int = 0) -> None:
        """Los tramos con voz del episodio → un .m4a (limpio y con el volumen igualado) y su transcripción."""
        with self._lock:
            tramos, ep["audio"] = ep.get("audio", []), []
            lineas = list(ep["lineas_clip"])
            ep["lineas_clip"] = []
        if not tramos or not self.estado.get("grabar", True):
            return
        palabras = sum(len(l.split("] ", 1)[-1].split()) for l in lineas)
        if palabras < CLIP_MIN_PALABRAS:
            return
        hueco = np.zeros(int(CLIP_HUECO_S * RATE), dtype=np.float32)
        audio = np.concatenate([x for _, a in tramos for x in (a, hueco)]).astype(np.float32)
        inicio = tramos[0][0]
        carpeta = GRAB_DIR / dt.datetime.fromtimestamp(inicio).strftime("%Y-%m-%d")
        carpeta.mkdir(parents=True, exist_ok=True)
        nombre = dt.datetime.fromtimestamp(inicio).strftime("%H-%M-%S") + (f"-parte{parte}" if parte else "")
        destino = carpeta / f"{nombre}.m4a"
        ffmpeg = shutil.which("ffmpeg", path=TOOLS_PATH) or "ffmpeg"
        r = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "f32le", "-ar", str(RATE),
                            "-ac", "1", "-i", "pipe:0", "-af",
                            "highpass=f=150,lowpass=f=5000,afftdn=nr=18:nf=-50:tn=1,dynaudnorm=f=200:g=11:p=0.9",
                            "-c:a", "aac", "-b:a", "48k", "-movflags", "+faststart", str(destino)],
                           input=audio.tobytes(), capture_output=True, timeout=300)
        if r.returncode != 0:
            console.print(f"[red]vigilante: no pude guardar el audio: {r.stderr.decode(errors='ignore')[-300:]}[/]")
            return
        segundos = len(audio) / RATE
        cab = (f"🎙 Grabación {dt.datetime.fromtimestamp(inicio):%d/%m %H:%M}"
               + (f" (parte {parte})" if parte else "") + f" · {_duracion(segundos)} de voz")
        destino.with_suffix(".txt").write_text(cab + "\n" + "\n".join(lineas) + "\n")
        console.print(f"[dim]vigilante: grabación guardada en {destino}[/]")
        if self.enviar_audio is not None:
            pie = self._pie(destino)
            self._emitir(lambda: self.enviar_audio(str(destino), pie, nombre))  # type: ignore[misc]
        self._limpiar_viejas()

    @staticmethod
    def _limpiar_viejas() -> None:
        limite = time.time() - CONFIG.vigilante_dias * 86400
        for carpeta in GRAB_DIR.glob("*"):
            if not carpeta.is_dir():
                continue
            for f in carpeta.iterdir():
                if f.stat().st_mtime < limite:
                    f.unlink(missing_ok=True)
            if not any(carpeta.iterdir()):
                carpeta.rmdir()

    def fijar_palabras(self, texto: str) -> str:
        texto = texto.strip()
        if texto:
            nuevas = [] if _norm(texto) in ("ninguna", "nada", "borrar") else \
                [p.strip() for p in re.split(r"[,;]", texto) if p.strip()]
            with self._lock:
                self.estado["palabras"] = nuevas[:30]
                self._guardar()
        return "Palabras clave: " + (", ".join(self.estado["palabras"]) or "ninguna") + "."

    def fijar_sensibilidad(self, texto: str) -> str:
        nivel = _norm(texto.strip())
        if nivel not in SENSIBILIDAD:
            return "Dime alta, media o baja. Alta avisa de ruidos más suaves (y de más falsas alarmas)."
        with self._lock:
            self.estado["sensibilidad"] = nivel
            self._guardar()
            if self.activo:
                self.detector = Detector(nivel)
        return f"Sensibilidad {nivel}."

    # ------------------------------------------------------------ encender / apagar
    def encender(self, reanudado: bool = False) -> str:
        with self._lock:
            if self.activo:
                return "Ya estaba en modo escucha. " + self._link_txt()
            self.estado["activo"] = True
            self._guardar()
            self._stop.clear()
            self._reset_audio()
            self._arrancar_hilos()
            self._hilo = threading.Thread(target=self._bucle, daemon=True, name="vigilante")
            self._hilo.start()
        cab = "🛡 Jarvis se ha reiniciado: sigo en modo escucha." if reanudado else "🛡 Modo escucha activado."
        return (f"{cab} Te aviso si se oye algo en la habitación. Los primeros segundos aprendo el ruido de fondo.\n"
                + self._link_txt())

    def apagar(self) -> str:
        with self._lock:
            self.estado["activo"] = False
            self._guardar()
            if not self.activo:
                return "El modo escucha ya estaba apagado."
            self._stop.set()
            self._cerrar_episodio()
        return "Modo escucha apagado."

    def restaurar(self) -> None:
        """Al arrancar Jarvis: si estaba activo, sigue vigilando."""
        if self.estado.get("activo") and not self.activo:
            self._emitir(self.encender(reanudado=True))

    def _link_txt(self, consultar: bool = True) -> str:
        if not self._movil and consultar and (st := micro_estado()):
            try:
                self._movil = _enlaces(st)[1]
            except RuntimeError:
                pass
        return f"🎧 Escuchar en directo: {self._movil}" if self._movil else ""

    # ------------------------------------------------------------ hilos
    def _arrancar_hilos(self) -> None:
        if self._enviador is None or not self._enviador.is_alive():
            self._enviador = threading.Thread(target=self._enviar_bucle, daemon=True, name="vigilante-envio")
            self._enviador.start()
        if self._trabajador is None or not self._trabajador.is_alive():
            self._trabajador = threading.Thread(target=self._transcribir_bucle, daemon=True, name="vigilante-whisper")
            self._trabajador.start()

    def _emitir(self, mensaje: str | Callable[[], Any]) -> None:
        """Un texto para mandarte, o una función que manda algo (un audio)."""
        self._arrancar_hilos()
        self._salida.put(mensaje)

    def _enviar_bucle(self) -> None:
        """Los avisos salen por su propio hilo: Telegram lento no debe atascar el audio."""
        while True:
            mensaje = self._salida.get()
            for intento in range(3):
                try:
                    mensaje() if callable(mensaje) else self.enviar(mensaje)
                    break
                except Exception as e:  # noqa: BLE001
                    console.print(f"[yellow]vigilante: no pude mandar el aviso ({e})[/]")
                    time.sleep(5 * (intento + 1))

    def _bucle(self) -> None:
        """Lee el audio de Micro Remoto (reconectando si hace falta) y se lo pasa a la detección."""
        errores_vistos = False  # el primer error se anota en la consola; los repetidos, no
        while not self._stop.is_set():
            st = asegurar_micro_remoto()
            try:
                if not st:
                    raise RuntimeError("no puedo arrancar Micro Remoto")
                audio_url, self._movil = _enlaces(st)
                with httpx.stream("GET", audio_url, timeout=httpx.Timeout(10, read=15)) as r:
                    if r.status_code != 200:
                        raise RuntimeError(f"Micro Remoto respondió {r.status_code}")
                    self._t0 = time.time() - self._t_audio  # las horas de los avisos, con la hora real
                    for chunk in r.iter_bytes():
                        if self._stop.is_set():
                            break
                        if chunk:
                            if self._sin_audio_avisado:
                                self._sin_audio_avisado = False
                                self._emitir(f"✅ {_hora(time.time())} · Vuelvo a oír el micro.")
                            self._ultimo_audio = time.time()
                            self.feed(chunk)
            except Exception as e:  # noqa: BLE001  (red, Micro Remoto caído, micro en pausa…)
                if not self._stop.is_set() and not errores_vistos:
                    console.print(f"[yellow]vigilante: {e}[/]")
            if self._stop.is_set():
                break
            if time.time() - self._ultimo_audio > NO_AUDIO_ALERT_S and not self._sin_audio_avisado:
                self._sin_audio_avisado = True
                self._emitir(f"⚠️ {_hora(time.time())} · Hace más de un minuto que no me llega audio del micro "
                             "(¿lo han pausado, desconectado o se ha cerrado Micro Remoto?). Sigo intentándolo.")
            errores_vistos = True
            self._stop.wait(3)

    # ------------------------------------------------------------ audio → episodios
    def _reset_audio(self) -> None:
        self.detector = Detector(self.estado["sensibilidad"])
        self._resto = np.zeros(0, dtype=np.float32)
        self._preroll: collections.deque[np.ndarray] = collections.deque(maxlen=PREROLL_FRAMES)
        self._t_audio = 0.0          # segundos de audio procesados (el reloj de la detección)
        self._t0 = time.time()       # hora real del primer audio
        self._ultimo_audio = time.time()
        self._sin_audio_avisado = False
        self._eco_hasta = 0.0
        self.episodio: dict[str, Any] | None = None
        self._seg: list[np.ndarray] = []
        self._seg_activos = 0
        self._seg_ultimo_activo = 0.0

    def _ahora(self) -> float:
        """Hora real de lo que se está procesando (permite probarlo con audio grabado a toda velocidad)."""
        return self._t0 + self._t_audio

    def feed(self, chunk: bytes) -> None:
        audio = ULAW[np.frombuffer(chunk, dtype=np.uint8)]
        if self._resto.size:
            audio = np.concatenate([self._resto, audio])
        n = audio.size // FRAME
        for i in range(n):
            self._frame(audio[i * FRAME:(i + 1) * FRAME])
        self._resto = audio[n * FRAME:]

    def _frame(self, frame: np.ndarray) -> None:
        self._t_audio += FRAME / RATE
        t = self._t_audio
        if self.hablando():  # Jarvis hablando por los altavoces: eso no es nadie entrando
            self._eco_hasta = t + 1.5
        activo, aviso = self.detector.push(frame)
        if t < self._eco_hasta:
            activo = aviso = False
        with self._lock:
            if aviso and self.episodio is None:
                self._empezar_episodio()
            if self.episodio is None:
                self._preroll.append(frame)
                return
            if activo:
                self.episodio["ultima_actividad"] = t
                self._seg_activos += 1
                self._seg_ultimo_activo = t
            self._seg.append(frame)
            dur = len(self._seg) * FRAME / RATE
            if self._seg_activos >= 3 and (t - self._seg_ultimo_activo > SEG_SILENCE_S or dur >= SEG_MAX_S):
                self._mandar_trozo()
            elif self._seg_activos < 3 and t - self._seg_ultimo_activo > SEG_SILENCE_S:
                self._seg = self._seg[-5:]  # solo calma: guarda 0,5 s por si empiezan a hablar
                self._seg_activos = 0
            if t - self.episodio["ultima_actividad"] > EPISODE_END_S:
                self._cerrar_episodio()
            elif self.episodio["pendientes"] and t - self.episodio["ultimo_envio"] > TRANSCRIPT_EVERY_S:
                self.episodio["ultimo_envio"] = t
                self._cola.put(("tanda", self.episodio))

    def _empezar_episodio(self) -> None:
        t = self._t_audio
        self.episodio = {"inicio": self._ahora(), "t_inicio": t, "ultima_actividad": t, "ultimo_envio": t,
                         "lineas": [], "pendientes": [], "palabras": set(), "trozos": 0, "primera_voz": True,
                         "audio": [], "lineas_clip": [], "voz_s": 0.0, "partes": 0}
        self._seg = list(self._preroll)
        self._preroll.clear()
        self._seg_activos = 3
        self._seg_ultimo_activo = t
        self._emitir(f"🔴 {_hora(self._ahora())} · Se oye algo en la habitación (ruido o movimiento).\n"
                     + self._link_txt(consultar=False))

    def _mandar_trozo(self) -> None:
        if self._seg and self.episodio is not None:
            inicio = self._ahora() - len(self._seg) * FRAME / RATE
            self._cola.put(("trozo", self.episodio, inicio, np.concatenate(self._seg)))
            self.episodio["trozos"] += 1
        self._seg, self._seg_activos = [], 0

    def _cerrar_episodio(self) -> None:
        if self.episodio is None:
            return
        if self._seg_activos >= 3:
            self._mandar_trozo()
        ep, self.episodio = self.episodio, None
        ep["fin"] = self._t0 + ep["ultima_actividad"]
        self._seg, self._seg_activos = [], 0
        self._cola.put(("fin", ep))  # después de transcribir lo que quede en la cola

    # ------------------------------------------------------------ transcripción y avisos
    def _modelo(self) -> Any:
        if self._whisper is None:
            from faster_whisper import WhisperModel
            self._whisper = WhisperModel(CONFIG.vigilante_whisper, device="cpu", compute_type="int8",
                                         cpu_threads=CONFIG.whisper_threads)
        return self._whisper

    def transcribir(self, audio: np.ndarray) -> list[tuple[float, str]]:
        segs, _ = self._modelo().transcribe(audio, language=CONFIG.language, beam_size=3, vad_filter=True,
                                            condition_on_previous_text=False)
        out = []
        for s in segs:
            text = s.text.strip()
            if not text or s.no_speech_prob > 0.7 or s.avg_logprob < -1.2 or _HALLUCINATION.search(text):
                continue
            out.append((s.start, text))
        return out

    def _transcribir_bucle(self) -> None:
        try:
            self._modelo()  # se carga al activar, para que el primer aviso no espere
        except Exception as e:  # noqa: BLE001
            self._emitir(f"⚠️ No puedo cargar Whisper para transcribir ({e}). Solo te avisaré de ruidos.")
        while True:
            item = self._cola.get()
            try:
                kind, ep = item[0], item[1]
                if kind == "trozo":
                    self._procesar_trozo(ep, item[2], item[3])
                elif kind == "tanda":
                    self._enviar_tanda(ep)
                elif kind == "fin":
                    self._fin_episodio(ep)
            except Exception as e:  # noqa: BLE001
                console.print(f"[red]vigilante: {e}[/]")

    def _procesar_trozo(self, ep: dict[str, Any], inicio: float, audio: np.ndarray) -> None:
        try:
            frases = self.transcribir(audio)
        except Exception as e:  # noqa: BLE001
            console.print(f"[yellow]vigilante: Whisper falló ({e})[/]")
            return
        palabras = [(p, _norm(p)) for p in self.estado["palabras"]]
        for offset, text in frases:
            linea = f"[{_hora(inicio + offset)}] {text}"
            with self._lock:
                ep["lineas"].append(linea)
                ep["pendientes"].append(linea)
                ep["lineas_clip"].append(linea)
            low = _norm(text)
            for original, norm in palabras:
                if norm and re.search(rf"\b{re.escape(norm)}\b", low) and norm not in ep["palabras"]:
                    ep["palabras"].add(norm)
                    self._emitir(f"⚠️ {_hora(inicio + offset)} · Han dicho «{original}»: «{text}»")
        if frases:
            with self._lock:
                ep["audio"].append((inicio, audio))  # para la grabación: solo los tramos con voz
                ep["voz_s"] += len(audio) / RATE
                larga = sum(len(a) for _, a in ep["audio"]) / RATE >= CLIP_MAX_S
            if larga:  # conversación larga: va saliendo en partes
                ep["partes"] += 1
                self._guardar_clip(ep, parte=ep["partes"])
        if frases and ep["primera_voz"]:  # la primera vez que se oyen voces, al momento
            ep["primera_voz"] = False
            self._enviar_tanda(ep, cabecera="🗣 Se oyen voces:")

    def _enviar_tanda(self, ep: dict[str, Any], cabecera: str = "🗣 Lo que se oye:") -> None:
        with self._lock:
            lineas, ep["pendientes"] = ep["pendientes"], []
            ep["ultimo_envio"] = self._t_audio
        if lineas:
            self._emitir(cabecera + "\n" + "\n".join(lineas))

    def _fin_episodio(self, ep: dict[str, Any]) -> None:
        self._enviar_tanda(ep)
        dur = _duracion(ep["fin"] - ep["inicio"])
        rango = f"{_hora(ep['inicio'])[:5]}–{_hora(ep['fin'])[:5]}"
        if not ep["lineas"]:
            self._emitir(f"✅ Vuelve la calma ({rango}, {dur}). Solo ruidos, sin voces que entender.")
            return
        try:
            resumen = self.resumir("\n".join(ep["lineas"])).strip()
        except Exception as e:  # noqa: BLE001
            resumen = f"(no he podido resumirlo: {e})"
        self._emitir(f"📝 Resumen ({rango}, {dur}):\n{resumen}")
        try:
            self._guardar_clip(ep, parte=ep["partes"] + 1 if ep["partes"] else 0)
        except Exception as e:  # noqa: BLE001
            console.print(f"[red]vigilante: no pude guardar el audio ({e})[/]")

    @staticmethod
    def _resumir_con_claude(transcripcion: str) -> str:
        system = ("Eres el vigilante de la habitación del usuario mientras está fuera de casa. Recibes la "
                  "transcripción automática (puede tener errores) de lo que captó el micrófono de su habitación. "
                  "Responde en español, en 1 a 3 frases y sin markdown: cuántas personas parece haber, qué hacen o "
                  "buscan, y si hay algo preocupante (que hayan entrado en su habitación, que toquen sus cosas, que "
                  "hablen de él). No inventes nada que no esté en la transcripción.")
        from . import backend
        if backend.provider() != "claude-code":  # con el cerebro que haya elegido esa persona
            return backend.texto(system, transcripcion, timeout=180)
        return _claude_solo(system, transcripcion, model="sonnet", timeout=180)


def _claude_solo(system: str, prompt: str, model: str = "sonnet", timeout: float = 180) -> str:
    """Una respuesta de Claude sin herramientas (con Claude Code), con tiempo máximo."""
    import asyncio

    async def ask() -> str:
        from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ClaudeSDKClient, ResultMessage, TextBlock
        from .agent_claude_code import _auth_env
        opts = ClaudeAgentOptions(
            system_prompt=system, model=model, tools=[], allowed_tools=[], mcp_servers={}, setting_sources=[],
            cwd=str(DATA_DIR), permission_mode="default",
            env={"ENABLE_CLAUDEAI_MCP_SERVERS": "false", "DISABLE_TELEMETRY": "1", "DISABLE_ERROR_REPORTING": "1",
                 **_auth_env()})
        text, final = "", ""
        async with ClaudeSDKClient(options=opts) as client:
            await client.query(prompt)
            async for msg in client.receive_response():
                if isinstance(msg, AssistantMessage):
                    text += "".join(b.text for b in msg.content if isinstance(b, TextBlock))
                elif isinstance(msg, ResultMessage):
                    final = msg.result or ""
        return text.strip() or final.strip()

    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["text"] = asyncio.run(ask())
        except Exception as e:  # noqa: BLE001
            box["error"] = e

    t = threading.Thread(target=run, daemon=True, name="vigilante-claude")
    t.start()
    t.join(timeout)
    if t.is_alive():
        raise RuntimeError("Claude lleva demasiado sin responder; he cortado la petición.")
    if "error" in box:
        raise box["error"]
    return box.get("text", "")


VIGILANTE = Vigilante()

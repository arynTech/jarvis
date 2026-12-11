"""Interfaz gráfica estilo Zoey: ventana nativa (pywebview) + esfera de partículas.

Además de la ventana principal, Jarvis tiene dos capas flotantes (overlay.py): la isla negra de
arriba, que se abre con el atajo global (hotkey.py) o al hablarle, y su cursor para señalar.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import webview

from .avisos import avisar_fallo as avisos_avisar_fallo, canal_si_falla as avisos_canal_si_falla
from rich.console import Console

from . import atajos, tools
from .backend import make_agent, missing_key_message
from .config import CONFIG, PERMISSIONS_APP, PROJECT_DIR

if sys.platform == "darwin":  # atajo global, isla y cursor usan AppKit: solo en Mac
    from .hotkey import ChordHotkey, describe
    from .overlay import Overlays, tool_label
elif sys.platform == "win32":  # en Windows, lo mismo con user32 (winhotkey.py)
    from .winhotkey import ChordHotkey, describe  # type: ignore[assignment]
    from .winoverlay import tool_label  # las capas se crean en main() (winoverlay.Overlays)
    Overlays = None  # type: ignore[assignment,misc]
else:
    ChordHotkey = Overlays = None  # type: ignore[assignment,misc]

    def tool_label(name: str) -> str | None:
        return None

    def describe(combo: str) -> str:
        return combo
from .voice import Listener, SentenceStreamer, Speaker, wake_match, wake_sound, looks_like_command

console = Console()
SILENT_START = CONFIG.memory_file.parent / "silent_start"  # si existe al arrancar, no saluda (y se borra)
VOZ_OFF = CONFIG.memory_file.parent / "voz_silenciada"  # interruptor «Voz» apagado: se mantiene tras reiniciar
UI_HTML = Path(__file__).parent / "ui" / "index.html"
MARKS_LINGER = 6.0  # segundos que siguen los recuadros en pantalla después de terminar de hablar
CONFIRM_LEJOS_S = 20  # Windows: sin respuesta en el PC en este tiempo, la confirmación va al móvil (web + Telegram)
CONFIRM_ESPERA_S = 15 * 60  # y se espera hasta 15 min (lo que dura el aviso urgente en la web móvil)


def _music_spoken(action: str, args: dict, result: str) -> str:
    """Lo que dice Jarvis tras una orden de música («Suena X, de Y», «No he podido ponerla»…)."""
    if result.startswith("Error"):
        if "no está sonando nada" in result:
            return "Ahora no está sonando nada."
        return {"play": "No he podido ponerla.", "add": "No he podido añadirla."}.get(action, "No he podido.")
    if action == "add":
        return result
    if action == "play" and result.startswith("Sonando: "):
        name, _, artist = result[len("Sonando: "):].rstrip(".").partition(" — ")
        return f"Suena {name}, de {artist}." if artist else f"Suena {name}."
    if action == "play":
        return result
    if args.get("action") == "que suena":
        return result.replace("Sonando: ", "Es ").replace(" — ", ", de ")
    return ""


# Proyectos (proyectos.py) por voz, al momento y sin Claude: «entra en el proyecto TFG», «sal del proyecto»,
# «¿en qué proyecto estoy?». Sobre el texto sin tildes. Lo que nombre la app de Claude, VS Code o carpetas de código no
# es un proyecto de Jarvis: eso lo decide Claude.
_PROY_LEAD = r"^(?:(?:vale|venga|bueno|oye|ok)\s+)?(?:jarvis\s+)?(?:por favor\s+)?(?:(?:quiero que|puedes|podrias)\s+)?"
_PROY_ENTRAR = re.compile(
    _PROY_LEAD + r"(?:entra(?:r|mos)?|metete|meternos|mete(?:me|nos)|cambia(?:te|mos|r)?|pasa(?:te|mos|r)?|vamos|"
    r"vete|ve|ir|activa(?:r)?|usa(?:r)?|trabaja(?:r|mos)?|trabajemos|ponte|ponme|ponnos|abre|abrir)\s+"
    r"(?:(?:en|a|al|con|dentro de)\s+)?(?:el\s+|mi\s+)?proyecto\s+(?:de\s+|del\s+|llamado\s+)?(.+)$")
_PROY_SALIR = re.compile(
    _PROY_LEAD + r"(?:(?:sal|salte|salir|salgamos|salimos|deja|dejar|cierra|cerrar|quita|quitar)\s+(?:(?:de|del)\s+)?"
    r"(?:el\s+|este\s+)?proyecto(?:\s+(?:actual|este))?|(?:sin|fuera del?)\s+proyecto)$")
_PROY_CUAL = re.compile(
    _PROY_LEAD + r"(?:(?:en\s+)?(?:que|cual(?:\s+es)?(?:\s+el)?)\s+proyecto\s+(?:estoy|estamos|tengo(?:\s+activo|\s+abierto)?|"
    r"hay(?:\s+activo)?|esta(?:\s+activo|\s+abierto)?|es\s+el\s+(?:activo|actual))|(?:estoy|estamos)\s+en\s+(?:algun|un)\s+proyecto)$")
# «pon la original», «ponme la otra versión», «la buena»: hablan de la canción que acaba de sonar
_OTRA_VERSION = re.compile(r"^(?:la|el|una|otra)?\s*(?:otra\s+)?(?:version\s*)?(?:original|buena|verdadera|autentica|"
                           r"de verdad|de siempre|normal|otra|otra version|version)(?:\s+de\s+(?:esta|esa|la)"
                           r"(?:\s+cancion)?)?$")
_PROY_NO = re.compile(r"\b(?:claude|cloud|clau de|code|codigo|xcode|cursor|carpeta|visual|github|repo\w*)\b")


def _primera_frase(text: str) -> str:
    """Lo primero que ha dicho (para el aviso de la isla): una frase, corta."""
    t = re.sub(r"\s+", " ", re.sub(r"[*_#`]", "", text)).strip()
    t = re.split(r"(?<=[.!?])\s", t, maxsplit=1)[0]
    return t if len(t) <= 110 else t[:107].rstrip() + "…"


def _dialogo_permiso(prompt: str, cancelar: threading.Event | None = None) -> bool | str:
    """Mac: el permiso con tres botones, «No», «Una vez» y «Siempre» (permisos.SIEMPRE: no lo vuelve a preguntar).
    El diálogo de pywebview solo tiene Aceptar/Cancelar, así que va con `display dialog` de AppleScript (el texto,
    por argv: sin escaparlo dentro del script). Sin respuesta en 10 min, no. `cancelar`: ya se ha contestado en otro
    sitio (la app del iPhone) y el diálogo se cierra solo."""
    from . import permisos
    script = ('on run argv\n'
              'display dialog (item 1 of argv) with title "Jarvis pide permiso" buttons {"No", "Una vez", "Siempre"} '
              'default button "Una vez" cancel button "No" with icon caution giving up after 600\n'
              'return button returned of result\nend run')
    try:
        proc = subprocess.Popen(["osascript", "-e", script, prompt], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True)
    except OSError:
        return False
    fin = time.monotonic() + 620
    while proc.poll() is None:
        if (cancelar is not None and cancelar.is_set()) or time.monotonic() > fin:
            proc.kill()
            return False
        time.sleep(0.3)
    boton = (proc.stdout.read() if proc.stdout else "").strip()
    return permisos.SIEMPRE if boton == "Siempre" else boton == "Una vez"


class App:
    def __init__(self) -> None:
        self._window: webview.Window | None = None
        self.overlays: Overlays | None = None
        self.equipo = None  # equipo.py: lo crea ready() (si está activado)
        self._telegram: Any = None  # el puente de Telegram, si está conectado (para confirmar desde el móvil)
        self.speaker = Speaker()
        if VOZ_OFF.exists():  # la dejaste silenciada (p. ej. en clase): sigue así aunque se reinicie
            CONFIG.speak = False
        self.streamer = SentenceStreamer(self.speaker)
        self.jarvis = make_agent(on_text=self._on_text, resume_recent=True)  # si lo usaste hace poco, sigue ese chat
        self.listener: Listener | None = None
        self.lock = threading.Lock()  # un turno a la vez
        self._turn_text, self._turn_started = "", 0.0   # lo que hace Jarvis ahora (para el jefe del equipo)
        self._mute_turn = False   # este turno solo ha repartido tareas: su respuesta no se dice en voz alta
        self._ghost_on = False    # cara gris en la isla (decidiendo a quién va lo que has dicho)
        self._cambios: list[str] = []                   # cambios de esa tarea llegados mientras la hace
        self._despues: list[str] = []                   # cosas para cuando acabe
        self.listener_lock = threading.Lock()
        self.busy = False
        self.listening = False
        self.handsfree = False
        self.last_interaction = 0.0
        self.ptt_active = False    # escucha lanzada con el atajo: el modo manos libres se aparta
        self.mic_island = False    # escucha con el botón del micro de la ventana: las ondas van a la isla
        self.island_turn = False   # el turno actual se ve en la isla
        self.island_answering = False
        self.turn_id = 0
        self.stopped_turn = -1     # turno que has parado: lo que quede de él ni se dice ni se escribe
        self._proyecto_cambiado = False  # la última petición entró o salió de un proyecto (la ventana empieza otro chat)
        self.restart_code = 0      # al cerrar la ventana, salir con este código (75: Jarvis.exe lo vuelve a abrir)

        self.ducker = None
        if sys.platform == "darwin":  # bajar la música mientras escucha o habla, como Siri
            from . import ducking
            self.ducker = ducking.DUCKER = ducking.Ducker()
        elif sys.platform == "win32":  # lo mismo con el reproductor de Jarvis (winmusic.py)
            from .winmusic import Ducker as WinDucker
            self.ducker = WinDucker()  # type: ignore[assignment]
        self.speaker.on_state = self._on_speaking
        self.speaker.on_level = self._on_voice_level
        self.speaker.on_progress = self._on_voice_progress
        tools.on_tool = self._on_tool
        tools.on_announce = lambda text: self._speak_aviso(text, "✅")
        tools.on_speak = lambda text: self._speak_aviso(text, "🔊")  # decir_en_voz_alta (p. ej. pedido por Telegram)
        tools.set_confirm(self.confirm)

    # ------------------------------------------------------------ comunicación
    def emit(self, type_: str, **data) -> None:
        if not self._window:
            return
        payload = json.dumps({"type": type_, **data}, ensure_ascii=False)
        try:
            self._window.evaluate_js(f"window.jarvisEvent({payload})")
        except Exception:  # noqa: BLE001
            pass

    def _island(self, method: str, *args) -> None:
        if self.overlays and CONFIG.island:
            self.overlays.island_call(method, *args)

    def _on_tool(self, name: str, args: dict) -> None:
        if tools.worker_slot.get() is not None:  # un agente del equipo: lo suyo va en su cara, no en la isla de voz
            return
        if name in ("repartir_tareas", "tarea_de_agente"):
            self._mute_turn = True
        self.emit("tool", name=name, args=json.dumps(args, ensure_ascii=False)[:120])
        if self.island_turn and (label := tool_label(name)):
            self._island("tool", label)

    def _duck(self, reason: str, on: bool) -> None:
        if self.ducker:
            (self.ducker.hold if on else self.ducker.release)(reason)

    def _on_voice_level(self, level: float) -> None:
        """Volumen de lo que dice: mueve las ondas de la isla y la esfera de la ventana."""
        lv = round(level, 4)
        self._island("level", lv)  # la isla primero: la ventana tarda más en pintar y no debe retrasarla
        self.emit("level", value=lv)

    def _on_voice_progress(self, text: str, at: float, total: float | None) -> None:
        """Qué trozo está sonando y por dónde va: el subtítulo de la ventana sigue a la voz real."""
        self.emit("said", text=text, at=round(at, 2), total=round(total, 2) if total else None)

    def _on_speaking(self, on: bool) -> None:
        self._duck("voz", on)
        self.emit("state", value="speaking" if on else "idle")
        # Habla fuera de un turno (avisos, saludo, «Dime»): también se ve en la isla
        if on and not self.busy and self.overlays and not self.overlays.island_visible:
            self._island("answer")
        self._island("speaking", on, self.speaker.uses_pcm)  # con voz neuronal las ondas siguen el audio real
        if not on and not self.busy and not self.ptt_active and not self.mic_island:  # escuchándote, la isla sigue
            self._island("finish", 1200)

    def confirm(self, prompt: str) -> bool | str:
        self.speaker.say("Necesito tu confirmación.")
        self._island("tool", "Necesito tu confirmación")
        if not self._window:
            return False
        self._window.show()  # el diálogo va en la ventana principal: la traemos delante
        if sys.platform == "darwin":
            # Con el iPhone enlazado, el permiso llega también a su app (con aviso): vale la primera respuesta, y
            # «Permitir siempre» se recuerda igual (permisos.py) venga de donde venga
            mando = getattr(self, "mando", None)
            if mando is not None and mando.hay_iphone():
                return mando.confirmar(prompt, desde_mac=True)
            return _dialogo_permiso(prompt)
        if self._telegram is None:
            return bool(self._window.create_confirmation_dialog("Jarvis pide permiso", prompt))
        # Windows: si no contestas en el PC en CONFIRM_LEJOS_S, te llega el aviso a la web móvil y la pregunta a
        # Telegram con Sí/No. Vale la primera respuesta, venga de donde venga.
        hecho, res = threading.Event(), {"ok": False}

        def en_pc() -> None:
            ok = bool(self._window.create_confirmation_dialog("Jarvis pide permiso", prompt))
            if not hecho.is_set():
                res["ok"] = ok
                hecho.set()

        threading.Thread(target=en_pc, daemon=True, name="confirmar-pc").start()
        if hecho.wait(CONFIRM_LEJOS_S):
            return res["ok"]
        ok = self._telegram._confirm(prompt, cancelar=hecho, espera_s=CONFIRM_ESPERA_S)
        if not hecho.is_set():  # contestado en Telegram (o sin respuesta): el diálogo del PC ya no cuenta
            res["ok"] = ok
            hecho.set()
            self.emit("note", text="📱 " + ("Permitido" if ok else "No permitido") + " desde Telegram.")
        return res["ok"]

    def _on_text(self, piece: str) -> None:
        if self.stopped_turn == self.turn_id:
            return
        self.emit("delta", text=piece)
        if self.island_turn and not self.island_answering:  # la isla solo cambia a «hablando»; sin texto
            self.island_answering = True
            self._island("answer")
        if not self._mute_turn:  # si solo ha repartido tareas, no lo dice: lo ves en la isla (caras nuevas)
            self.streamer.feed(piece)

    def _ghost(self, on: bool) -> None:
        """Cara gris con puntos en la isla: has hablado y aún no se sabe quién se lo lleva."""
        if on != self._ghost_on:
            self._ghost_on = on
            self._island("pending", on)

    # ------------------------------------------------------------ turno
    def run_turn(self, text: str, island: bool = False, shown: str | None = None, direct: bool = False) -> str:
        """Una petición entera: piensa, contesta (voz y ventana) y devuelve la respuesta.
        `shown` = lo que se escribe como tu mensaje, si no es el texto que recibe Claude.
        Con el equipo (equipo.py), lo que pides va al jefe, que contesta enseguida y se lo pasa a un agente; el
        resultado llega luego como aviso (_aviso_equipo). `direct`: sin equipo (tareas programadas)."""
        answer = ""
        with self.lock:
            self.busy = True
            self.turn_id += 1
            self.island_turn = island and CONFIG.island
            self.island_answering = False
            if self.overlays:
                self.overlays.annotate("clear", {})
            self._mute_turn = False
            via_jefe = self.equipo is not None and not direct and self.equipo.ocupado()
            if self.island_turn:
                if via_jefe:
                    self._ghost(True)        # el jefe decide a quién va: cara gris
                else:
                    self._ghost(False)
                    self._island("think")    # lo hace Jarvis: su cara azul
            else:
                self._island("hide")  # por si quedaba abierta de una conversación por voz anterior
            if getattr(self.jarvis, "idle_expired", lambda: False)() or self._proyecto_cambiado:
                self.emit("history", items=[])  # empieza un chat nuevo: el anterior queda en la lista
            self._proyecto_cambiado = False
            proyecto_antes = getattr(self.jarvis, "proyecto", None)
            self.emit("user", text=shown or text)
            self.emit("state", value="thinking")
            try:
                # Con agentes trabajando, lo que digas pasa por el jefe (para corregirles, preguntar cómo van o
                # darles más); si es algo simple, el jefe te lo devuelve y lo hace Jarvis como siempre. Sin agentes
                # trabajando, Jarvis directo, y si pides algo largo o varias cosas lo reparte él (repartir_tareas).
                answer = None
                if via_jefe:
                    from .equipo import DIRECTO
                    try:
                        reply = self.equipo.jefe.mensaje(atajos.contexto(self.jarvis, consumir=False) + text,
                                                         origen="app")
                    finally:
                        self._ghost(False)
                    if reply != DIRECTO:
                        answer = reply or "Vale."
                        if self.equipo.jefe.uso_herramienta:  # ha repartido o corregido: se ve en la isla, no se dice
                            self.emit("delta", text=answer)
                        else:                               # una respuesta de verdad («¿cómo vais?»): se dice
                            self._on_text(answer)
                    elif self.island_turn:
                        self._island("think")
                if answer is None:
                    self._turn_text, self._turn_started, self._cambios, self._despues = text, time.time(), [], []
                    ctx = self.equipo.contexto() if self.equipo is not None and not direct else ""
                    answer = self.jarvis.ask(ctx + text) or ""
                    while self._cambios and self.stopped_turn != self.turn_id:
                        cambio, self._cambios = "; ".join(self._cambios), []
                        from .equipo import CORRECCION
                        answer = self.jarvis.ask(CORRECCION.format(user=self.equipo.user if self.equipo else "el usuario",
                                                                   cambio=cambio)) or answer
            except Exception as e:  # noqa: BLE001
                answer = f"Error: {e}"
                self.emit("error", text=f"Error: {e}")
                from .backend import provider_name
                self._island("error", "Ha habido un error hablando con " + provider_name())
                self.speaker.say("Ha habido un error hablando con la API.")
                if (canal := avisos_canal_si_falla(text)) and canal != "voz":  # «si falla, avísame por…»
                    threading.Thread(target=avisos_avisar_fallo, daemon=True, args=(
                        canal, f"No he podido terminar «{text[:120]}»: error hablando con la API ({str(e)[:200]}).")).start()
            finally:
                if self.stopped_turn == self.turn_id:
                    self.streamer.buf = ""  # lo que quedaba a medias no se dice
                else:
                    self.streamer.flush()
                if self.equipo is not None:  # Jarvis acaba: la pantalla queda libre para los agentes (sin cambiarte de app)
                    self.equipo.soltar_pantalla(self.equipo.turno_principal, devolver=False)
                if self.island_turn:
                    quiet = self._mute_turn or self.stopped_turn == self.turn_id or not answer
                    self._island("jarvisDone", "" if quiet else _primera_frase(answer))
                if (stats := getattr(self.jarvis, "last_stats", None)):  # la flecha junto a «JARVIS»: modelo, tokens y tiempo
                    self.emit("stats", **stats)
                self.emit("done")
                self.emit("cost", value=self.jarvis.total_cost)
                if not self.speaker.busy():
                    self.emit("state", value="idle")
                self.busy = False
                self.last_interaction = time.time()
                threading.Thread(target=self._after_speech, args=(self.turn_id,), daemon=True).start()
                if getattr(self.jarvis, "proyecto", None) != proyecto_antes:
                    self._proyecto_cambiado = True  # ha entrado o salido de un proyecto: lo siguiente, en otro chat
                threading.Thread(target=self._send_chats, daemon=True).start()  # nuevo o movido arriba
                threading.Thread(target=self._send_scheduled, daemon=True).start()  # por si ha programado algo
                despues, self._despues = list(self._despues), []
                if despues and self.stopped_turn != self.turn_id:  # lo que le pediste «para cuando acabes»
                    threading.Thread(target=lambda: [self.run_turn(t, island=True) for t in despues], daemon=True).start()
        return answer

    def _run_scheduled(self, task: str, model: str = "", files: list[str] | None = None) -> str:
        """Tarea programada: la hace como si se la pidieras ahora (isla, voz y chat) y devuelve la respuesta.
        model: el de esa tarea, si se programó con uno (si no, el predeterminado). files: sus documentos de base
        (PDF…): su contenido va con la orden, pero en la conversación solo se enseña la orden."""
        from .avisos import task_prompt
        self.speaker.stop()
        shown = f"🗓 {task}" + (f" 📎 {len(files)} documento(s)" if files else "")
        return self.run_turn(task_prompt(task, model, files), island=True, shown=shown, direct=True)

    # ------------------------------------------------------------ panel «Programado»
    def _send_scheduled(self) -> None:
        try:
            from . import avisos
            items = [{"id": a["id"], "kind": a.get("kind", "aviso"), "text": a["text"], "when": a["when"],
                      "repeat": avisos.describe_repeat(a)}
                     for a in avisos.pending() if a.get("source") != "calendario"]
        except Exception as e:  # noqa: BLE001  (p. ej. en Windows no hay avisos)
            console.print(f"[dim]Panel de programados: {e}[/]")
            items = []
        if items != getattr(self, "_last_scheduled", None):
            self._last_scheduled = items
            self.emit("scheduled", items=items)

    def _watch_scheduled(self) -> None:
        """Al programar o quitar algo (también desde Telegram) y cuando una tarea pasa a su siguiente vez."""
        while True:
            self._send_scheduled()
            time.sleep(10)

    def _after_speech(self, turn: int) -> None:
        """Cuando termina de hablar: se recoge la isla y, un poco después, se borran los recuadros."""
        self.speaker.wait()
        self._duck(f"turno{turn}", False)
        if turn != self.turn_id:
            return
        if self.island_turn:
            self._island("finish", 1200)
        time.sleep(MARKS_LINGER)
        if turn == self.turn_id and not self.busy and self.overlays:
            self.overlays.annotate("clear", {})

    # ------------------------------------------------------------ micrófono
    def _ensure_listener(self) -> bool:
        with self.listener_lock:
            if self.listener is None:
                try:
                    listener = Listener()
                    listener.on_level = self._on_mic_level
                    listener.on_dead = self._mic_dead
                    if sys.platform == "darwin":  # oído rápido de Apple para órdenes cortas (si no, solo Whisper)
                        from .oido import Ear
                        listener.ear = Ear(lambda: [CONFIG.wake_word.strip().title(), *tools.app_vocabulary()])
                        listener.ear.start()
                        listener.quick = self._quick_order
                        listener.sure = lambda t: (tools.parse_app_command(t, exact=True) or ("",))[0] == "abrir"
                    listener.on_transcribing = self._on_transcribing
                    listener.on_partial = self._on_heard
                    self.listener = listener
                except Exception as e:  # noqa: BLE001
                    self.emit("error", text=f"Micrófono no disponible: {e}")
                    return False
        return True

    def _on_mic_level(self, level: float) -> None:
        self.emit("mic", value=round(level, 4))
        if self.ptt_active or self.mic_island:
            self._island("level", round(level, 4))

    def _on_heard(self, text: str) -> None:
        """Lo que el escriba lleva entendido mientras hablas: la ventana lo escribe en el centro, en directo."""
        if self.ptt_active:
            self.emit("heard", text=text)

    def _on_transcribing(self) -> None:
        """Ya no escucha: Whisper está pasando tu voz a texto. Sin esto la isla se quedaba con las ondas quietas,
        como colgada, los ~2,7 s que tarda. (En manos libres no: transcribe todo lo que oye, aunque no sea para él.)"""
        if self.ptt_active or self.mic_island:
            self._ghost(True)
            self.emit("state", value="thinking")

    def _mic_dead(self, name: str) -> None:
        now = time.time()
        if now - getattr(self, "_last_dead_warn", 0) < 60:
            return
        self._last_dead_warn = now
        self.emit("error", text=f"El micrófono «{name}» no envía audio. Si son auriculares Bluetooth, "
                                "desconéctalos y vuelve a conectarlos, o usa otro micrófono.")
        if now - getattr(self, "_last_dead_voice", 0) > 180:
            self._last_dead_voice = now
            self.speaker.say("Los auriculares no me envían audio ahora mismo. Sigo intentándolo.")

    def listen_once(self) -> None:
        if self.listening or (self.busy and self.equipo is None) or not self._ensure_listener():
            return
        self.listening = True
        self.mic_island = True
        self.speaker.stop()
        self.emit("state", value="listening")
        self._island("listen")
        self.listener.cancel.clear()  # type: ignore[union-attr]
        try:
            text = self.listener.listen()  # type: ignore[union-attr]
        finally:
            self.listening = False
            self.mic_island = False
        if text:
            if not self._fastpath(text, island=True):
                self.run_turn(text, island=True)
        else:
            self._island("hide")
            self.emit("state", value="idle")

    # ------------------------------------------------------------ parar (Esc, atajo, ■, X de la isla)
    def stop_all(self) -> None:
        """Para todo en seco: la voz, la escucha y lo que esté haciendo (clics incluidos)."""
        was_working = self.busy
        self.speaker.stop()
        if self.handsfree:  # «para» también es «deja de escuchar»: se apaga el modo manos libres
            self.handsfree = False
            self.emit("handsfree", value=False)
        if self.listener and (self.listening or self.ptt_active):
            self.listener.cancel.set()
        if self.equipo is not None and self.equipo.parar_todo():  # los agentes también
            self.emit("note", text="⏹ Parados los agentes.")
        if was_working:
            self.stopped_turn = self.turn_id
            if hasattr(self.jarvis, "interrupt"):
                self.jarvis.interrupt()
            self.emit("note", text="⏹ Parado.")
            console.print("[yellow]⏹ Parado por el usuario.[/]")
        if self.overlays:
            self.overlays.annotate("clear", {})
        self._ghost_on = False
        self._island("jarvisDone", "")
        self._island("hide")
        self.emit("state", value="idle")

    def _on_escape(self) -> None:
        """Esc en cualquier app: solo cuenta si Jarvis está trabajando, hablando o escuchándote."""
        if self.busy or self.speaker.busy() or self.ptt_active or self.mic_island:
            self.stop_all()

    # ------------------------------------------------------------ atajo global (Control + Opción)
    def _ptt_begin(self) -> bool:
        """Deja el micro listo para el atajo: calla a Jarvis y aparta al modo manos libres."""
        if self.busy and self.equipo is None:  # sin equipo: no mezclamos dos peticiones (con él, lo nuevo va a un agente)
            return False
        self.ptt_active = True
        self.speaker.stop()  # si estaba hablando, se calla y te escucha
        if self.listening and self.listener:
            self.listener.cancel.set()
            for _ in range(40):
                if not self.listening:
                    break
                time.sleep(0.05)
        if not self._ensure_listener():
            self._island("error", "No tengo micrófono")
            self.ptt_active = False
            return False
        self._duck("escucha", True)  # sin «tin» al abrir el micro: no le gusta (listen(cue=True) lo volvería a poner)
        self._island("listen")
        self.emit("state", value="listening")
        self.listening = True
        self.listener.cancel.clear()  # type: ignore[union-attr]
        return True

    def _music_fastpath(self, text: str, island: bool) -> bool:
        """Órdenes de música claras sin pasar por Claude: mucho más rápido y sin gastar tokens.
        Devuelve False si no es una de esas órdenes (entonces decide Claude)."""
        if (cmd := self._music_parse(text)) is None:
            return False
        from . import music
        action, args = cmd
        with self.lock:
            self.busy = True
            self.turn_id += 1
            self.island_turn = island and CONFIG.island
            if self.island_turn:
                self._island("tool", {"play": "Poniendo música…", "add": "Añadiendo a la playlist…"}.get(
                    action, "Ajustando la música…"))
            try:
                fn = {"play": music.play, "add": music.add_to_playlist}.get(action, music.control)
                result = fn(**args)
            except Exception as e:  # noqa: BLE001
                result = f"Error: {e}"
            finally:
                self.busy = False
                self.last_interaction = time.time()
            handoff = action in ("play", "add") and result.startswith("Error: no encuentro")
            if not handoff:
                self.emit("user", text=text)
        if handoff:  # no está claro qué quieres: que Claude te pregunte (y tu respuesta siga la conversación)
            console.print(f"[dim]🎵 no encuentro «{args.get('query')}»: se lo paso a Claude[/]")
            self.run_turn(text, island=island)
            return True
        with self.lock:
            self.emit("note", text=f"🎵 {result}")
            atajos.apuntar(self.jarvis, text, result)  # «pero la original» justo después: Claude sabrá qué sonaba
            console.print(f"[dim]🎵 (sin Claude) {text} → {result}[/]")
            spoken = _music_spoken(action, args, result)
            if spoken:
                self.speaker.say(spoken)
            if self.island_turn:
                self._island("finish", 1500)
            self._fast_done()
        return True

    def _music_parse(self, text: str) -> tuple[str, dict] | None:
        """¿Es una orden de música clara («pon X», «pausa», «sube el volumen»…)? (acción, argumentos) o None."""
        if sys.platform not in ("darwin", "win32"):  # en Windows suena en el reproductor de Jarvis (winmusic.py)
            return None
        from . import music
        cmd = music.parse_command(text)
        if cmd is None:
            return None
        action, args = cmd
        args.pop("check", None)
        if action == "play" and _OTRA_VERSION.match(tools._norm(args.get("query", ""))) and music.reciente():
            return None  # «pon la original», «la otra» justo después de una canción: Claude, que sabe cuál sonaba
        if action == "play" and args["kind"] == "auto_name":  # «pon X»: ¿artista, canción… o no es música?
            resolved = music.resolve_name(args["query"])
            if resolved is None:
                return None
            args = {"query": resolved[0], "kind": resolved[1], "show": args.get("show", False)}
        return action, args

    def _mientras_o_musica(self, text: str) -> None:
        """Le dices algo mientras Jarvis trabaja: abrir o cerrar una app, o música, va al momento con su atajo (como
        Siri, sin Claude y sin cortarle); lo demás, al jefe, que se lo da a un agente."""
        if (app := tools.parse_app_command(text)) is not None and self._app_now(text, *app):
            return
        cmd = self._music_parse(text)
        if cmd is None or not self._music_now(text, *cmd):
            self._mientras(text)

    def _app_now(self, text: str, action: str, app: str) -> bool:
        """«Entra en WhatsApp» mientras Jarvis trabaja: al momento, nunca en medio de una tecla o un clic suyo
        (tools.input_lock). Lo que estuviera haciendo con la pantalla espera a que salgas de esa app
        (tools.user_opened). False si no ha salido: que lo mire el jefe."""
        try:
            with tools.input_lock:
                result = tools.quick_app(action, app)
        except Exception as e:  # noqa: BLE001
            result = f"Error: {e}"
        if result.startswith("Error"):
            return False
        if action == "abrir":
            tools.user_opened(app)
        self._ghost(False)
        self.emit("user", text=text)
        self.emit("note", text=f"📱 {result}")
        tools.note_app_used(app)
        atajos.apuntar(self.jarvis, text, result)
        console.print(f"[dim]📱 (sin Claude, mientras Jarvis trabaja) {text} → {result}[/]")
        if result.endswith("no estaba abierta."):
            self.speaker.say("No está abierta.")
        return True

    def _music_now(self, text: str, action: str, args: dict) -> bool:
        """Música al momento, en paralelo a lo que esté haciendo Jarvis (sin su turno ni su cara). False si no
        encuentra qué quieres: entonces que lo mire el jefe."""
        from . import music
        try:
            fn = {"play": music.play, "add": music.add_to_playlist}.get(action, music.control)
            result = fn(**args)
        except Exception as e:  # noqa: BLE001
            result = f"Error: {e}"
        if action in ("play", "add") and result.startswith("Error: no encuentro"):
            return False
        self._ghost(False)
        if action == "play" and not result.startswith("Error"):
            self._duck(f"turno{self.turn_id}", False)  # la has pedido tú: suena a su volumen, no bajada
        self.emit("user", text=text)
        self.emit("note", text=f"🎵 {result}")
        atajos.apuntar(self.jarvis, text, result)
        console.print(f"[dim]🎵 (sin Claude, mientras Jarvis trabaja) {text} → {result}[/]")
        if spoken := _music_spoken(action, args, result):
            self.speaker.say(spoken)
        return True

    def _fast_done(self) -> None:
        """Un atajo (sin Claude) ha acabado: la ventana deja de poner «Pensando» (si había esperado a Whisper)."""
        self._ghost(False)
        self._island("jarvisDone", "")
        self.emit("done")
        if not self.speaker.busy():
            self.emit("state", value="idle")

    def _app_fastpath(self, text: str, island: bool) -> bool:
        """«abre WhatsApp», «cierra Chrome»: al momento y sin hablar, como Siri, sin pasar por Claude (tardaba
        varios segundos en decidir algo tan simple). Devuelve False si no es una de esas órdenes."""
        cmd = tools.parse_app_command(text)
        if cmd is None:
            return False
        action, app = cmd
        with self.lock:
            self.busy = True
            self.turn_id += 1
            self.island_turn = island and CONFIG.island
            try:
                result = tools.quick_app(action, app)
            except Exception as e:  # noqa: BLE001
                result = f"Error: {e}"
            finally:
                self.busy = False
                self.last_interaction = time.time()
            if not result.startswith("Error"):
                if action == "abrir":
                    tools.user_opened(app)  # si un agente usaba la pantalla, espera a que salgas de ella
                self.emit("user", text=text)
                self.emit("note", text=f"📱 {result}")
                tools.note_app_used(app)  # la próxima vez el oído rápido la espera más
                atajos.apuntar(self.jarvis, text, result)  # «abre WhatsApp» y luego «escríbele…»: Claude lo sabrá
        if result.startswith("Error"):  # no ha salido: que lo intente Claude, que tiene más maneras
            console.print(f"[dim]📱 {text} → {result}: se lo paso a Claude[/]")
            self.run_turn(text, island=island)
            return True
        console.print(f"[dim]📱 (sin Claude) {text} → {result}[/]")
        if result.endswith("no estaba abierta."):  # sin el nombre: el de la app va en inglés («Calculator»)
            self.speaker.say("No está abierta.")
        if self.island_turn:
            self._island("finish", 600)
        self._fast_done()
        return True

    @staticmethod
    def _quick_order(text: str) -> tuple | None:
        """La orden cerrada que es esta frase, si basta el oído rápido de Apple: abrir o cerrar apps y controlar la
        música (pausa, siguiente, volumen). None: lo demás (canciones, preguntas…) lo transcribe Whisper, que lo hace
        mejor."""
        if app := tools.parse_app_command(text):
            return app
        from . import music
        cmd = music.parse_command(text)
        return ("música", cmd[1].get("action"), cmd[1].get("value")) if cmd and cmd[0] == "control" else None

    def _fastpath(self, text: str, island: bool) -> bool:
        """Órdenes que no necesitan a Claude (música, abrir o cerrar apps). False: que decida Claude.
        Con el equipo, si Jarvis ya está haciendo algo, lo nuevo no espera ni le corta: apps y música al momento
        (_mientras_o_musica), lo demás al jefe (_mientras)."""
        if self.equipo is not None and self.busy:
            if text.lower().strip(" .!¡").replace("para todo", "para") in ("para", "parad", "detente", "stop", "basta",
                                                                           "cancela", "cállate", "silencio"):
                self.stop_all()
            else:
                self._ghost(True)  # cara gris hasta que se sabe qué es (música al momento, o el jefe decide)
                threading.Thread(target=self._mientras_o_musica, args=(text,), daemon=True).start()
                self.emit("state", value="thinking")
            return True
        return self._proyecto_fastpath(text) or self._music_fastpath(text, island) or self._app_fastpath(text, island)

    def _proyecto_fastpath(self, text: str) -> bool:
        """«Entra en el proyecto TFG», «sal del proyecto», «¿en qué proyecto estoy?»: al momento, sin Claude.
        False si no es eso, si el proyecto no existe o si pide algo más («…y dime qué me falta»): lo hace Claude."""
        if not self._has_proyectos():
            return False
        t = tools._norm(re.sub(r"[¿?¡!.,;:\"«»]+", " ", text))
        t = re.sub(r" (?:por favor|porfa|ahora|ya)$", "", t).strip()
        if "proyecto" not in t or _PROY_NO.search(t):
            return False
        from . import proyectos
        actual = self.jarvis.proyecto
        cambio: Any = ...  # ... = se queda donde está; None = sale; un id = entra en ese
        if m := _PROY_ENTRAR.match(t):
            pid = proyectos.buscar(m.group(1), estricto=True)
            if not pid:
                return False
            nombre = proyectos.nombre_de(pid)
            say = f"Ya estamos en el proyecto {nombre}." if pid == actual else f"Vale, proyecto {nombre}."
            cambio = ... if pid == actual else pid
        elif _PROY_SALIR.match(t):
            if not actual:
                return False
            say, cambio = f"Vale, salimos del proyecto {proyectos.nombre_de(actual)}.", None
        elif _PROY_CUAL.match(t):
            say = f"Estamos en el proyecto {proyectos.nombre_de(actual)}." if actual else \
                "Ahora no estamos en ningún proyecto."
        else:
            return False
        if cambio is not ... and not self._cambiar_proyecto(cambio):
            self._fast_done()
            return True
        console.print(f"[dim]📁 (sin Claude) {text} → {say}[/]")
        self.emit("user", text=text)
        self.emit("note", text=f"📁 {say}")
        self._fast_done()
        self.speaker.say(say)
        return True

    def _mientras(self, text: str) -> None:
        """Le pides algo mientras Jarvis trabaja: el jefe se lo da a un agente (o, si es un cambio de lo que hace
        Jarvis, se lo pasa a él). Lo de antes sigue."""
        self.emit("user", text=text)
        hablar = True
        try:
            from .equipo import DIRECTO
            hechos = atajos.contexto(self.jarvis, consumir=False)  # «pero la original» mientras trabaja
            reply = self.equipo.jefe.mensaje(hechos + text, origen="app")
            hablar = not self.equipo.jefe.uso_herramienta  # si ha repartido o corregido, se ve en la isla
            if reply == DIRECTO:  # «hazlo tú»: Jarvis está ocupado, así que lo hace un agente
                reply, hablar = self.equipo.nueva(text[:40], hechos + text, "app"), False
        except Exception as e:  # noqa: BLE001
            reply = f"Error: {e}"
        finally:
            self._ghost(False)
        self.emit("note", text=f"👔 {reply}")
        if hablar:
            self.speaker.say(reply)

    # ---- Jarvis como «el 1» del equipo: el jefe sabe qué hace y le puede pasar cambios
    def _principal_resumen(self) -> str:
        if not self.busy:
            return "Jarvis (el 1, el principal): libre"
        mins = max(0, round((time.time() - self._turn_started) / 60))
        return f"Jarvis (el 1, el principal): haciendo él mismo «{self._turn_text[:160]}» desde hace {mins} min"

    def _principal_corregir(self, cambio: str) -> str:
        if not self.busy:
            return "Jarvis no está haciendo nada ahora: mejor una nueva_tarea."
        self._cambios.append(cambio)
        if hasattr(self.jarvis, "interrupt"):
            self.jarvis.interrupt()  # corta, y run_turn sigue con el cambio sin empezar de cero
        return "Jarvis cambia lo que está haciendo sobre la marcha."

    def _principal_despues(self, tarea: str) -> str:
        if not self.busy:
            return "Jarvis no está haciendo nada ahora: mejor una nueva_tarea."
        self._despues.append(tarea)
        return "Apuntado: Jarvis lo hará al terminar lo que está haciendo."

    def _principal_cancelar(self) -> str:
        if not self.busy:
            return "Jarvis no estaba haciendo nada."
        self.stopped_turn = self.turn_id
        if hasattr(self.jarvis, "interrupt"):
            self.jarvis.interrupt()
        return "Jarvis deja lo que estaba haciendo."

    def _ptt_end(self, text: str, grab: tuple | None = None) -> None:
        """grab: la captura que arrancó el atajo con pantalla (⌃⌥⌘), para mandarla con lo que has dicho."""
        self.listening = False
        self.ptt_active = False
        if text and self._fastpath(text, island=True):
            self._duck("escucha", False)
            return
        if text:  # la música sigue baja mientras piensa y contesta (se sube en _after_speech)
            self._duck(f"turno{self.turn_id + 1}", True)
        self._duck("escucha", False)
        if not text:
            self._ghost(False)
            if sys.platform == "win32" and self.listener and self.listener.mic_error:
                self._mic_failed(self.listener.mic_error)
                return
            self._island("hide")
            self.emit("state", value="idle")
            return
        if grab:
            grab[0].join(timeout=4)
            if (shot := grab[1].get("shot")) and any(b.get("type") == "image" for b in shot):
                self.jarvis.attach_next = shot  # el agente la manda con este mensaje (agent_claude_code)
        try:
            self.run_turn(text, island=True)
        finally:
            if hasattr(self.jarvis, "attach_next"):
                self.jarvis.attach_next = None  # si fue al jefe o a un atajo rápido, no se queda para la siguiente

    def _mic_failed(self, error: str) -> None:
        """Windows: el micro no se ha abierto al pulsar el atajo o Espacio. Antes no pasaba nada (solo el registro);
        ahora se dice. «Invalid device» (-9996) es lo que da Windows cuando la clavija del micro está vacía."""
        name = (self.listener.device_name if self.listener else "") or CONFIG.mic
        if "-9996" in error or "Invalid device" in error:
            msg = (f"No puedo abrir el micrófono «{name}»: Windows lo ve desconectado. Enchúfalo (o mira en "
                   "Configuración › Sistema › Sonido qué entrada tienes) y vuelve a probar.")
        else:
            msg = f"No puedo abrir el micrófono «{name}»: {error}"
        self._island("error", "No puedo abrir el micrófono")
        self.emit("error", text=msg)
        self.emit("state", value="idle")
        self.speaker.say("No puedo abrir el micrófono.")

    # ------------------------------------------------------------ extra: atajo con pantalla
    @staticmethod
    def _grab_screen() -> tuple[threading.Thread, dict]:
        """Captura la pantalla al pulsar el atajo (antes de que salga la isla, que además no sale en capturas) en
        segundo plano, mientras le hablas. Al acabar de hablar, _ptt_end la adjunta a lo que hayas dicho."""
        box: dict = {}

        def grab() -> None:
            try:
                box["shot"] = tools.take_screenshot("screen")
            except Exception as e:  # noqa: BLE001
                console.print(f"[yellow]No pude capturar la pantalla para el atajo: {e}[/]")

        t = threading.Thread(target=grab, daemon=True)
        t.start()
        return t, box

    def push_to_talk_screen(self) -> None:
        """⌃⌥⌘ (toque): como push_to_talk, pero Claude recibe ya tu pantalla con lo que digas."""
        if (self.busy and self.equipo is None) or self.ptt_active:
            self.push_to_talk()  # parar / cancelar, igual que el atajo de siempre
            return
        self.push_to_talk(grab=self._grab_screen())

    def hold_to_talk_screen(self) -> None:
        """⌃⌥⌘ (mantener): como hold_to_talk, pero Claude recibe ya tu pantalla con lo que digas."""
        self.hold_to_talk(grab=self._grab_screen())

    def push_to_talk(self, grab: tuple | None = None) -> None:
        """Toque rápido: escucha hasta que te callas. Otro toque mientras escucha, cancela.
        Mientras está trabajando en algo, un toque lo para (con el equipo, no: te escucha y lo nuevo va a un
        agente; para pararlo, Esc, la X de la isla o di «para»)."""
        if self.busy and self.equipo is None:
            self.stop_all()
            return
        if self.ptt_active:
            if self.listener:
                self.listener.cancel.set()
            return
        if not self._ptt_begin():
            return
        text = ""
        try:
            text = self.listener.listen(wait_for_speech=8, nube=True)  # type: ignore[union-attr]
        finally:
            self._ptt_end(text, grab)

    def hold_to_talk(self, grab: tuple | None = None) -> None:
        """Mantener pulsado (como HeyClicky): graba mientras lo mantienes y envía al soltar."""
        self._released = threading.Event()  # lo primero: si sueltas enseguida, hold_released ya lo encuentra
        if self.busy and self.equipo is None:  # sin equipo: para lo que hacía y te escucha para lo nuevo
            self.stop_all()
            for _ in range(100):
                if not self.busy:
                    break
                time.sleep(0.05)
        if self.ptt_active and self.listener:  # venía de un toque: lo sustituye
            self.listener.cancel.set()
            for _ in range(40):
                if not self.ptt_active:
                    break
                time.sleep(0.05)
        if not self._ptt_begin():
            return
        text = ""
        try:
            text = self.listener.listen_while(self._released)  # type: ignore[union-attr]
        finally:
            self._ptt_end(text, grab)

    def hold_released(self) -> None:
        if getattr(self, "_released", None):
            self._released.set()

    def hold_cancelled(self) -> None:
        if self.ptt_active and self.listener:
            self.listener.cancel.set()

    def handsfree_loop(self) -> None:
        if not self._ensure_listener():
            self.handsfree = False
            self.emit("handsfree", value=False)
            return
        while self.handsfree:
            if self.busy or self.listening or self.ptt_active:
                time.sleep(0.2)
                continue
            self.speaker.wait()
            in_window = time.time() - self.last_interaction < CONFIG.follow_up_seconds
            self.listening = True
            self.emit("state", value="listening" if in_window else "idle")
            self.listener.cancel.clear()  # type: ignore[union-attr]
            try:
                text = self.listener.listen(wait_for_speech=30)  # type: ignore[union-attr]
            finally:
                self.listening = False
            if not text or not self.handsfree or self.ptt_active:
                continue
            has_wake, rest = wake_match(text)
            if not has_wake and not in_window:
                if CONFIG.accept_commands and looks_like_command(text):
                    console.print(f"[dim](activado por orden directa: {text})[/]")
                    wake_sound()
                else:
                    console.print(f"[dim](ignorado: {text})[/]")
                    continue
            if has_wake:
                console.print(f"[dim](activado con: {text})[/]")
                wake_sound()
                text = rest
            if not text:
                self.speaker.say("Dime.")
                self.last_interaction = time.time()
                continue
            if text.lower().rstrip(".!") in ("para", "cállate", "silencio", "basta"):
                self.speaker.stop()
                continue
            if not self._fastpath(text, island=True):
                self.run_turn(text, island=True)

    # ------------------------------------------------------------ calendario
    def _refresh_events(self) -> None:
        """El panel «HOY»: Jarvis está abierto todo el día, así que se refresca cada 10 minutos."""
        while True:
            self.load_events()
            time.sleep(600)

    def load_events(self) -> None:
        try:
            raw = tools.calendar_events(1)
        except Exception:  # noqa: BLE001
            raw = ""
        items = []
        for line in (raw or "").splitlines():
            if "—" not in line:
                continue
            when, title = line.split("—", 1)
            m = re.search(r"(\d{1,2}:\d{2})", when)
            items.append({"time": m.group(1) if m else when.strip()[:16], "title": title.strip()})
        self.emit("events", items=items[:8])

    # ------------------------------------------------------------ chats guardados
    def _has_chats(self) -> bool:
        return hasattr(self.jarvis, "open_chat")  # solo con Claude Code (los otros cerebros no guardan chats)

    def _send_chats(self) -> None:
        if not self._has_chats():
            return
        from .agent_claude_code import list_chats
        pid = getattr(self.jarvis, "proyecto", None)
        try:
            self.emit("chats", items=list_chats(proyecto=pid), current=self.jarvis.session_id, proyecto=pid)
        except Exception as e:  # noqa: BLE001
            console.print(f"[yellow]No pude leer los chats: {e}[/]")
        self._send_proyectos()

    # ------------------------------------------------------------ proyectos (proyectos.py)
    def _has_proyectos(self) -> bool:
        return hasattr(self.jarvis, "set_proyecto")  # solo con Claude Code (los otros cerebros no guardan chats)

    def _send_proyectos(self) -> None:
        if not self._has_proyectos():
            return
        from . import proyectos
        try:
            self.emit("proyectos", items=proyectos.listar(), current=self.jarvis.proyecto)
        except Exception as e:  # noqa: BLE001
            console.print(f"[yellow]No pude leer los proyectos: {e}[/]")

    def _entrar_proyecto(self, pid: str | None) -> None:
        """Chat nuevo dentro del proyecto (None = sin proyecto); la ventana lo enseña vacío y con sus chats."""
        self.jarvis.set_proyecto(pid)
        self._proyecto_cambiado = False
        self.emit("history", items=[])
        threading.Thread(target=self._send_chats, daemon=True).start()

    def _cambiar_proyecto(self, pid: str | None) -> bool:
        """Entra en el proyecto (o sale) si no hay una petición en marcha. El candado de los turnos hace que no
        empiece una justo mientras se cambia (si no, se cortaría su conexión)."""
        if self.busy or not self.lock.acquire(blocking=False):
            self.emit("error", text="Estoy con otra cosa: espera a que termine o páralo antes de cambiar de proyecto.")
            return False
        try:
            self._entrar_proyecto(pid)
        finally:
            self.lock.release()
        return True

    def proyecto_entrar(self, pid: str | None) -> bool:
        if not self._has_proyectos():
            return False
        from . import proyectos
        pid = pid if pid and proyectos.cargar(pid) else None
        if pid == self.jarvis.proyecto:  # el mismo: sigues en tu chat (la lista ya enseña los del proyecto)
            return True
        return self._cambiar_proyecto(pid)

    def proyecto_detalle(self, pid: str) -> dict | None:
        from . import proyectos
        return proyectos.detalle(pid)

    def proyecto_crear(self, nombre: str, descripcion: str = "") -> dict | None:
        """«Nuevo proyecto»: lo crea y entra en él (como en Claude). Devuelve todo para el editor."""
        from . import proyectos
        if not str(nombre).strip():
            return None
        p = proyectos.crear(nombre, str(descripcion or "").strip())
        if not self._cambiar_proyecto(p["id"]):  # ocupado: queda creado y entras luego
            self._send_proyectos()
        return proyectos.detalle(p["id"])

    def proyecto_guardar(self, pid: str, datos: dict) -> bool:
        """Lo que escribes en el editor (se guarda solo al rato de dejar de escribir)."""
        from . import proyectos
        ok = proyectos.actualizar(pid, **{k: datos.get(k) for k in ("nombre", "descripcion", "instrucciones", "notas")
                                          if isinstance(datos.get(k), str)}) is not None
        self._send_proyectos()
        return ok

    def proyecto_editor_cerrado(self, pid: str) -> None:
        """Al cerrar el editor: si es el proyecto en el que estás, el chat abierto se pone al día ya (en segundo plano)."""
        if self._has_proyectos() and pid == self.jarvis.proyecto and not self.busy:
            self.jarvis.refrescar_proyecto()
        threading.Thread(target=self._send_chats, daemon=True).start()

    def proyecto_archivos(self, pid: str) -> dict | None:
        """«Añadir archivos»: el selector del Mac; se copian a los documentos del proyecto."""
        from . import proyectos
        paths = self._window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=True) if self._window else None
        for path in paths or ():
            msg = proyectos.añadir_documento(pid, path)
            if msg.startswith("Error"):
                self.emit("error", text=msg)
        self._send_proyectos()
        return proyectos.detalle(pid)

    def proyecto_carpeta(self, pid: str) -> dict | None:
        """«Carpeta»: una carpeta del Mac donde buscar (no se copia: la mira cuando hace falta)."""
        from . import proyectos
        paths = self._window.create_file_dialog(webview.FileDialog.FOLDER) if self._window else None
        for path in paths or ():
            proyectos.añadir_referencia(pid, path, tipo="carpeta")
        self._send_proyectos()
        return proyectos.detalle(pid)

    def proyecto_referencia(self, pid: str, valor: str) -> dict | None:
        from . import guard, proyectos
        valor = str(valor).strip()
        if valor.startswith(("/", "~")) and (why := guard.read_reason(str(Path(valor).expanduser()))):
            self.emit("error", text=f"{why} No lo pongo en un proyecto.")
        elif valor:
            r = proyectos.añadir_referencia(pid, valor)
            if isinstance(r, str):
                self.emit("error", text=r)
        self._send_proyectos()
        return proyectos.detalle(pid)

    def proyecto_quitar(self, pid: str, clase: str, clave: str) -> dict | None:
        from . import proyectos
        if clase == "documento":
            proyectos.quitar_documento(pid, clave)
        elif clase == "referencia":
            proyectos.quitar_referencia(pid, clave)
        self._send_proyectos()
        return proyectos.detalle(pid)

    def proyecto_borrar(self, pid: str) -> bool:
        from . import proyectos
        if self._has_proyectos() and pid == self.jarvis.proyecto and not self._cambiar_proyecto(None):
            return False  # estás trabajando en él: espera a que termine para borrarlo
        ok = proyectos.borrar(pid)
        threading.Thread(target=self._send_chats, daemon=True).start()
        return ok

    # ------------------------------------------------------------ buscador (⌘K)
    def buscador_indice(self) -> dict:
        """Proyectos y chats para el buscador: los filtra la página mientras escribes, al momento."""
        from . import proyectos
        out: dict = {"proyectos": [], "chats": []}
        try:
            if self._has_proyectos():
                out["proyectos"] = proyectos.listar()
            if self._has_chats():
                from .agent_claude_code import list_chats
                out["chats"] = list_chats(limit=150)
        except Exception as e:  # noqa: BLE001
            console.print(f"[yellow]Buscador: {e}[/]")
        return out

    def buscador_contenido(self, consulta: str) -> list:
        """Los chats en los que se habló de eso aunque no salga en el título (recuerdos.py)."""
        from . import recuerdos
        try:
            return recuerdos.chats_sobre(str(consulta))
        except Exception as e:  # noqa: BLE001
            console.print(f"[yellow]Buscador: {e}[/]")
            return []

    def proyecto_mostrar(self, pid: str) -> None:
        """«Abrir carpeta»: la del proyecto en el Finder o el Explorador (ahí están las copias de sus documentos)."""
        from . import proyectos
        if not proyectos.cargar(pid):
            return
        if sys.platform == "darwin":
            subprocess.run(["open", str(proyectos.BASE / pid)], check=False)
        elif sys.platform == "win32":  # antes, en Windows, el botón no hacía nada
            os.startfile(str(proyectos.BASE / pid))  # type: ignore[attr-defined]  # solo Windows

    def _show_chat(self, session_id: str | None) -> None:
        from .agent_claude_code import chat_history
        try:
            self.emit("history", items=chat_history(session_id) if session_id else [])
        except Exception as e:  # noqa: BLE001
            self.emit("error", text=f"No pude leer ese chat: {e}")
        self._send_chats()

    def open_chat(self, session_id: str | None) -> None:
        if not self._has_chats():
            return
        if self.busy:
            self.emit("error", text="Estoy con otra cosa: espera a que termine o páralo antes de cambiar de chat.")
            return
        if session_id != self.jarvis.session_id or session_id is None:
            self.jarvis.open_chat(session_id)
        threading.Thread(target=self._show_chat, args=(session_id,), daemon=True).start()

    def new_chat(self) -> None:
        self.open_chat(None)

    def abrir_configuracion(self) -> None:
        """El botón de ajustes: Jarvis se cierra y sale la ventana de configuración (cerebro y voz)."""
        from . import configurar
        if self.busy:
            self.stop_all()
        configurar.ABRIR.touch()
        self.restart_code = configurar.REINICIAR
        if self._window:
            self._window.destroy()  # main() se vuelve a abrir cuando se cierra la ventana

    # ------------------------------------------------------------ API expuesta a JS
    def ready(self) -> None:
        self.emit("name", value=CONFIG.name)
        self.emit("mute", value=CONFIG.speak)
        if self._has_chats():  # el chat retomado al arrancar, con lo que se habló
            threading.Thread(target=self._show_chat, args=(self.jarvis.session_id,), daemon=True).start()
        threading.Thread(target=self._refresh_events, daemon=True).start()
        threading.Thread(target=self._watch_scheduled, daemon=True).start()
        threading.Thread(target=self._ensure_listener, daemon=True).start()  # precarga Whisper
        from .backend import provider
        if CONFIG.equipo and provider() == "claude-code":  # jefe + agentes, el mismo para la app, la voz y Telegram
            from .equipo import Equipo
            self.equipo = Equipo(make_agent)
            self.equipo.conectar("app", self._aviso_equipo, self.confirm)
            tools.equipo_actual = self.equipo  # para repartir_tareas del Jarvis de siempre
            self.equipo.turno_principal.agent = self.jarvis  # su «para» corta también su espera de pantalla
            self.equipo.principal = SimpleNamespace(resumen=self._principal_resumen, corregir=self._principal_corregir,
                                                    despues=self._principal_despues, cancelar=self._principal_cancelar,
                                                    num=1)
            self.jarvis.turn["origen"] = "app"
            self.equipo.proyecto_de = lambda origen: getattr(self.jarvis, "proyecto", None) if origen == "app" else None
            if self.overlays and CONFIG.island:
                self.overlays.attach_equipo(self.equipo)  # las caras de los agentes, en la isla
        if CONFIG.telegram_token and CONFIG.telegram_chat_id:
            from .telegram_bot import TelegramBridge
            try:
                from .vigilante import VIGILANTE
                VIGILANTE.hablando = self.speaker.busy  # en modo escucha, la voz de Jarvis no cuenta como intruso
            except Exception:  # noqa: BLE001
                pass
            self._telegram = TelegramBridge(make_agent, transcribe=self._transcribe, equipo=self.equipo)
            self._telegram.start()
        if sys.platform == "darwin":
            from .puente_iphone import PuenteIPhone
            PuenteIPhone(make_agent).start()  # solo si el iPhone está enlazado
            # La app nativa del iPhone (mando.py)
            from .mando import Mando
            self.mando = Mando(make_agent, app=self)
            self.mando.start()
        if sys.platform == "win32":  # las apps del menú Inicio, para que «abre X» vaya al momento sin Claude
            threading.Thread(target=tools.refresh_windows_apps, daemon=True).start()
        if sys.platform in ("darwin", "win32"):
            from .avisos import Avisador
            Avisador(speak=self._speak_aviso, run_task=self._run_scheduled).start()
        if sys.platform == "win32":  # web móvil privada: solo si la has activado (python -m jarvis.movil --con-jarvis si)
            from .movil import vigilar
            threading.Thread(target=vigilar, daemon=True, name="web-movil").start()
        if sys.platform == "darwin":
            self._set_dock_icon()
            threading.Thread(target=self._watch_show_requests, daemon=True).start()
            threading.Thread(target=self._watch_pruebas, daemon=True).start()
            threading.Thread(target=self._island_watchdog, daemon=True).start()
        elif sys.platform == "win32":  # la isla nativa de Windows tampoco se queda colgada
            threading.Thread(target=self._island_watchdog, daemon=True).start()
            if CONFIG.recarga:  # cambias el código y Jarvis se pone al día solo
                threading.Thread(target=self._watch_code, daemon=True, name="recarga").start()
        hint = ""
        if CONFIG.hotkey != "none" and ChordHotkey is not None:
            try:
                hk = ChordHotkey(CONFIG.hotkey, on_tap=self.push_to_talk, on_hold_start=self.hold_to_talk,
                                 on_hold_end=self.hold_released, on_hold_cancel=self.hold_cancelled)
                hk.on_escape = self._on_escape
                hk.on_permission_missing = lambda: self.emit("error", text=(
                    "Para el atajo " + describe(CONFIG.hotkey) + f" dale permiso de Accesibilidad a {PERMISSIONS_APP} en "
                    "Ajustes del Sistema › Privacidad y seguridad › Accesibilidad. Funcionará en cuanto lo actives."))
                hk.start()
                self.hotkey = hk
                hint = f" Mantén {describe(CONFIG.hotkey)} mientras me hablas."
            except ValueError as e:
                self.emit("error", text=str(e))
        if CONFIG.hotkey_screen != "none" and ChordHotkey is not None and sys.platform == "darwin":
            try:  # extra: el atajo con una tecla más manda también tu pantalla de ese momento
                self.hotkey_screen = ChordHotkey(CONFIG.hotkey_screen, on_tap=self.push_to_talk_screen,
                                                 on_hold_start=self.hold_to_talk_screen,
                                                 on_hold_end=self.hold_released, on_hold_cancel=self.hold_cancelled)
                self.hotkey_screen.start()
            except ValueError as e:
                self.emit("error", text=f"JARVIS_HOTKEY_SCREEN: {e}")
        if sys.platform == "darwin":
            try:
                import Quartz
                if not Quartz.CGPreflightScreenCaptureAccess():  # sin él las capturas salen sin ventanas
                    self.emit("error", text=(
                        f"Sin permiso de Grabación de pantalla para {PERMISSIONS_APP}, no puedo ver tus ventanas. "
                        "Actívalo en Ajustes del Sistema › Privacidad y seguridad › Grabación de pantalla y "
                        "reiníciame."))
            except Exception:  # noqa: BLE001
                pass
        # Arranque sin saludo (p. ej. al reiniciarlo de noche para aplicar cambios): existe ~/.jarvis/silent_start
        silent = SILENT_START.exists()
        SILENT_START.unlink(missing_ok=True)
        if CONFIG.handsfree:
            if not silent:
                self.speaker.say(f"Hola, soy {CONFIG.name}.{hint or ' Di «oye ' + CONFIG.name + '» cuando me necesites.'}")
            self.handsfree = True
            self.emit("handsfree", value=True)
            threading.Thread(target=self.handsfree_loop, daemon=True).start()
        elif not silent:
            self.speaker.say(f"Hola, soy {CONFIG.name}.{hint or ' ¿En qué te ayudo?'}")

    # ------------------------------------------------------------ recarga del código (Windows)
    def _code_files(self) -> dict[Path, float]:
        """Lo que, si cambia, pide reiniciar: el código, la ventana y la configuración."""
        base = Path(__file__).parent
        files = [*base.rglob("*.py"), *(base / "ui").glob("*.html"), PROJECT_DIR / ".env"]
        out: dict[Path, float] = {}
        for f in files:
            if "__pycache__" in f.parts:
                continue
            with contextlib.suppress(OSError):
                out[f] = f.stat().st_mtime
        return out

    def _idle_for_restart(self) -> bool:
        return not (self.busy or self.listening or self.ptt_active or self.speaker.busy() or tools.confirming)

    def _watch_code(self) -> None:
        """Jarvis.exe no lleva el código dentro: arranca el Python de la carpeta con jarvis\\. Así que para usar un
        cambio basta con reiniciarlo, y esto lo hace solo: cuando cambia un archivo (y lleva 2 s sin cambiar, que los
        editores guardan a trozos), espera a que Jarvis esté libre, comprueba que el código nuevo compila y sale con
        75, que Jarvis.exe (y consola.ps1) entienden como «vuelve a abrirme». Sin saludo y siguiendo el mismo chat."""
        seen = self._code_files()
        while True:
            time.sleep(1.5)
            now = self._code_files()
            if now == seen:
                continue
            time.sleep(2)  # que acabe de guardar
            if self._code_files() != now:
                continue
            changed = [f for f in now if seen.get(f) != now[f]] + [f for f in seen if f not in now]
            seen = now
            broken = []
            for f in changed:
                if f.suffix == ".py" and f.exists():
                    try:  # solo compilar en memoria (sin escribir .pyc)
                        compile(f.read_bytes(), str(f), "exec")
                    except (SyntaxError, ValueError, OSError) as e:
                        broken.append(f"{f.name}: {e}")
            names = ", ".join(f.name for f in changed[:4])
            if broken:  # reiniciar ahora dejaría a Jarvis sin arrancar: se espera al siguiente cambio
                console.print(f"[red]Código cambiado ({names}) pero con errores; no me reinicio: {'; '.join(broken)}[/]")
                self.emit("error", text="He visto cambios en mi código, pero tienen errores; sigo con la versión de "
                                        "antes: " + "; ".join(broken))
                continue
            while not self._idle_for_restart():
                time.sleep(1)
                if self._code_files() != seen:
                    break  # ha vuelto a cambiar: otra vuelta (y otra comprobación)
            else:
                console.print(f"[cyan]Código cambiado ({names}): me reinicio para usarlo.[/]")
                with contextlib.suppress(OSError):
                    SILENT_START.touch()  # sin «Hola, soy Jarvis» en cada cambio
                self.restart_code = 75
                if self._window:
                    self._window.destroy()  # main() sale con 75 cuando se cierra la ventana
                else:
                    os._exit(75)
                return

    def _island_watchdog(self) -> None:
        """Red de seguridad: si la isla sigue abierta pero Jarvis no escucha, no trabaja y no habla
        durante 3 s seguidos, se recoge sola (nunca se queda colgada en naranja)."""
        idle_since = None
        while True:
            time.sleep(0.5)
            ov = self.overlays
            if ov is None or not ov.island_visible or ov._hover:
                idle_since = None
                continue
            if self.busy or self.listening or self.ptt_active or self.speaker.busy():
                idle_since = None
                continue
            idle_since = idle_since or time.time()
            if time.time() - idle_since > 3:
                self._island("hide")
                idle_since = None

    def _set_dock_icon(self) -> None:
        """El logo de Jarvis en el Dock (si no, macOS enseña el cohete de Python)."""
        import AppKit
        from PyObjCTools import AppHelper
        icon = AppKit.NSImage.alloc().initWithContentsOfFile_(str(Path(__file__).parent / "ui" / "icon.png"))
        if icon is not None:
            AppHelper.callAfter(AppKit.NSApp.setApplicationIconImage_, icon)

    def _watch_show_requests(self) -> None:
        """El acceso directo del escritorio (o un segundo arranque) deja ~/.jarvis/mostrar: nos ponemos delante."""
        from .config import DATA_DIR
        flag = DATA_DIR / "mostrar"
        flag.unlink(missing_ok=True)
        while True:
            if flag.exists():
                flag.unlink(missing_ok=True)
                if self._window:
                    self._window.restore()  # por si estaba minimizada
                    self._window.show()
            time.sleep(0.5)

    def _watch_pruebas(self) -> None:
        """Modo pruebas (solo si existe ~/.jarvis/pruebas): cada línea de pruebas/pedir.txt es como escribir en la
        ventana; «!mute», «!vista», «!estado» (deja el equipo en pruebas/estado.json) y «!hover N» para probarlo
        sin tocar el teclado. Sin la carpeta no hace nada."""
        from .config import DATA_DIR
        base = DATA_DIR / "pruebas"
        while True:
            time.sleep(1)
            pedir = base / "pedir.txt"
            if not pedir.exists():
                continue
            lines = [ln.strip() for ln in pedir.read_text().splitlines() if ln.strip()]
            pedir.unlink(missing_ok=True)
            for ln in lines:
                console.print(f"[magenta]🧪 {ln}[/]")
                try:
                    if ln == "!mute":
                        CONFIG.speak = False
                        self.speaker.stop()
                        self.emit("mute", value=False)
                    elif ln == "!vista" and self.overlays and self.overlays.vista:
                        threading.Thread(target=self.overlays.vista.toggle, daemon=True).start()
                    elif ln == "!estado" and self.equipo is not None:
                        (base / "estado.json").write_text(json.dumps(
                            {"agentes": self.equipo.estado(), "vista": self.equipo.vista_abierta,
                             "busy": self.busy}, ensure_ascii=False, indent=1))
                    elif ln.startswith("!hover") and self.overlays:
                        n = ln.split()[1] if len(ln.split()) > 1 else "null"
                        self.overlays._js(self.overlays.island, f"hoverNum = {n}; render();")
                    else:
                        self.send_text(ln)
                except Exception as e:  # noqa: BLE001
                    console.print(f"[red]🧪 {e}[/]")

    def _aviso_equipo(self, text: str) -> None:
        """Un agente ha terminado algo que pediste aquí: queda escrito y se dice (sin la cabecera con el ✅)."""
        head, _, body = text.partition("\n")
        self.emit("note", text=text)
        self.speaker.say(body.strip() or head.lstrip("✅▶️ ").strip())

    def _speak_aviso(self, text: str, icon: str = "⏰") -> None:
        """Un aviso programado o del calendario (o una descarga que ha acabado en segundo plano): se dice en voz
        alta (tras lo que esté diciendo)."""
        self.emit("note", text=f"{icon} {text}")  # queda también escrito en la conversación
        self.speaker.say(text)

    def _transcribe(self, audio) -> str:
        """Notas de voz de Telegram: reutiliza el Whisper ya cargado para el micrófono."""
        return self.listener.transcribe(audio) if self._ensure_listener() else ""  # type: ignore[union-attr]

    def send_text(self, text: str) -> None:
        self.speaker.stop()

        def go() -> None:  # escrito también va a la isla: si te vas a otra app, sigues viendo qué hace
            if not self._fastpath(text, island=True):
                self.run_turn(text, island=True)
        threading.Thread(target=go, daemon=True).start()

    def cancel_scheduled(self, item_id: str) -> None:  # el × del panel «Programado»
        from . import avisos
        avisos.remove(item_id)
        self._send_scheduled()

    def run_scheduled_now(self, item_id: str) -> None:  # el ▶ del panel: hace la tarea ya, sin esperar a su hora
        from . import avisos
        item = next((a for a in avisos.pending() if a["id"] == item_id and a.get("kind") == "tarea"), None)
        if item:
            threading.Thread(target=self._run_scheduled, args=(item["text"],), daemon=True).start()

    def toggle_listen(self) -> None:
        if self.listening and self.listener:
            self.listener.cancel.set()
            return
        threading.Thread(target=self.listen_once, daemon=True).start()

    def stop_speaking(self) -> None:  # botón ■ y Esc en la ventana: para todo, no solo la voz
        self.stop_all()

    def toggle_handsfree(self) -> None:
        self.handsfree = not self.handsfree
        self.emit("handsfree", value=self.handsfree)
        if self.handsfree:
            threading.Thread(target=self.handsfree_loop, daemon=True).start()
        elif self.listener:
            self.listener.cancel.set()

    def toggle_mute(self) -> None:
        CONFIG.speak = not CONFIG.speak
        if not CONFIG.speak:
            self.speaker.stop()
        try:
            if CONFIG.speak:
                VOZ_OFF.unlink(missing_ok=True)
            else:
                VOZ_OFF.touch()
        except OSError:
            pass
        self.emit("mute", value=CONFIG.speak)


def _unblock_dlls() -> None:
    """Windows marca como «de Internet» todo lo que sale de un zip descargado, y .NET se niega a cargar esas DLL
    (la ventana usa pythonnet: «Failed to resolve Python.Runtime.Loader.Initialize»). Les quita la marca, como
    «Desbloquear» en Propiedades."""
    for base in (Path(sys.prefix), PROJECT_DIR):
        for dll in base.rglob("*.dll"):
            try:
                os.remove(f"{dll}:Zone.Identifier")
            except OSError:
                pass  # sin marca (lo normal) o en un disco sin NTFS


def _single_instance() -> object | None:
    """Candado: si Jarvis ya está abierto (p. ej. arrancó solo al encender el Mac), no abrimos otro."""
    import fcntl
    from .config import DATA_DIR
    fd = open(DATA_DIR / "jarvis-ui.lock", "w")
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fd.close()
        return None
    return fd


def main() -> None:
    if sys.platform != "win32":
        lock = _single_instance()
        if lock is None:
            from .config import DATA_DIR
            (DATA_DIR / "mostrar").touch()  # el Jarvis que ya está abierto se pone delante
            console.print("Jarvis ya está abierto; lo traigo delante.")
            sys.exit(0)
        globals()["_INSTANCE_LOCK"] = lock  # vivo mientras dure el proceso
    if sys.platform == "win32":
        import ctypes
        # En la barra de tareas, Jarvis con su icono (y no Python)
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Jarvis")  # type: ignore[attr-defined]
        _unblock_dlls()  # antes de abrir cualquier ventana (la de configuración incluida)
    # Primera vez, o el proveedor rechazó las credenciales: la ventana de configuración (cerebro y voz). Al guardar,
    # Jarvis se vuelve a abrir ya con lo elegido.
    from . import configurar
    if "--sin-configurar" not in sys.argv and configurar.hace_falta():
        if not configurar.run() and configurar.hace_falta():
            sys.exit(0)  # cerrada sin acabar y sigue faltando algo
        configurar.reabrir()
    msg = missing_key_message(PROJECT_DIR / ".env")
    if msg:
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, msg, "Jarvis: configuración pendiente", 0x30)  # type: ignore[attr-defined]
        else:
            subprocess.run(["osascript", "-e", 'display alert "Configuración pendiente" message "' + msg.replace('"', "'") + '"'])
        sys.exit(1)
    from .maintenance import cleanup_loop
    threading.Thread(target=cleanup_loop, daemon=True).start()
    # Antes de cargar nada: lo que dejó el otro sistema (Mac o Windows) en la partición COMPARTIDO (compartido.py)
    from . import compartido
    compartido.arrancar()
    app = App()
    app._window = webview.create_window(
        CONFIG.name, str(UI_HTML), js_api=app, width=1320, height=820, min_size=(960, 640),
        background_color="#ECECEA", text_select=True,
    )
    if sys.platform == "darwin":
        overlays = Overlays()
        overlays.on_stop = app.stop_all  # la X de la isla
        overlays.on_open = lambda: (app._window.restore(), app._window.show())  # clic en una cara de la isla
        app.overlays = overlays
        tools.annotator = overlays.annotate
        tools.on_synthetic_mouse = overlays.synthetic_mouse

        def quit_all() -> None:  # sin esto la app seguiría viva con las capas invisibles
            for w in (overlays.island, overlays.pointer, overlays.screens):
                w.destroy()
        app._window.events.closed += quit_all
    elif sys.platform == "win32":  # isla y señalador nativos (winoverlay.py): pywebview no hace transparencias aquí
        try:
            from .winoverlay import Overlays as WinOverlays
            win_overlays = WinOverlays()
            win_overlays.on_stop = app.stop_all  # la X de la isla
            app.overlays = win_overlays  # type: ignore[assignment]
            tools.annotator = win_overlays.annotate
            tools.on_synthetic_mouse = win_overlays.synthetic_mouse
            app._window.events.closed += win_overlays.close
        except Exception as e:  # noqa: BLE001  (sin capas, Jarvis funciona igual: solo no se ven)
            console.print(f"[yellow]Sin isla ni señalador: {e}[/]")
    icon = UI_HTML.parent / "icon.ico"  # solo lo usa Windows (la ventana y la barra de tareas)
    webview.start(debug="--debug" in sys.argv, icon=str(icon) if sys.platform == "win32" and icon.exists() else None)
    compartido.cerrar()  # lo último, para el otro sistema
    if app.restart_code:  # recarga del código o botón de ajustes: Jarvis se vuelve a abrir
        from . import configurar
        configurar.reabrir()  # sin esperar a los hilos de fondo (micro, Chrome, avisos…)


if __name__ == "__main__":
    main()

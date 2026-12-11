"""Capas flotantes: la isla negra de arriba y el cursor de Jarvis que señala cosas en pantalla.

Son ventanas de pywebview transparentes, sin foco y que dejan pasar los clics. Flotan sobre
todas las apps y escritorios (también en pantalla completa) y nunca le quitan el foco a la app
en la que estás.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

import AppKit
import webview
from PyObjCTools import AppHelper

UI = Path(__file__).parent / "ui"
_PRUEBAS = Path.home() / ".jarvis" / "pruebas"  # modo pruebas (ui_app._watch_pruebas)
ISLAND_W, ISLAND_H = 760, 560  # transparente y sin clics salvo la píldora: cabe el panel de un agente debajo
BEHAVIOR = (AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces | AppKit.NSWindowCollectionBehaviorStationary
            | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary | AppKit.NSWindowCollectionBehaviorIgnoresCycle)

# Qué enseña la isla mientras Jarvis usa cada herramienta
TOOL_LABELS = {
    "take_screenshot": "Mirando tu pantalla…", "run_applescript": "Controlando el Mac…",
    "run_shell": "Ejecutando un comando…", "open": "Abriendo…", "read_file": "Leyendo el archivo…",
    "write_file": "Escribiendo el archivo…", "remember": "Apuntándolo…", "forget": "Olvidándolo…",
    "recordar": "Recordando…",
    "clipboard": "Usando el portapapeles…", "add_reminder": "Creando el recordatorio…",
    "calendar_events": "Mirando el calendario…", "calendar_add_event": "Creando el evento…",
    "calendar_list": "Mirando el calendario…", "telegram_send": "Enviándotelo a Telegram…",
    "play_music": "Poniendo música…", "music_control": "Ajustando la música…", "add_to_playlist": "Añadiendo a la playlist…",
    "click": "Haciendo clic…", "type_text": "Escribiendo…", "press_keys": "Pulsando teclas…", "choose_files": "Eligiendo los archivos…",
    "scroll": "Desplazando la vista…",
    "WebSearch": "Buscando en internet…", "WebFetch": "Leyendo la web…", "ToolSearch": "Preparando herramientas…",
    "schedule_message": "Programando el aviso…", "schedule_task": "Programando la tarea…",
    "list_scheduled": "Mirando lo programado…", "modelo": "Cambiando de modelo…", "cancel_scheduled": "Cancelándolo…",
}
MARKS_IDLE_CLEAR = 45.0  # red de seguridad: marcas sin actividad nueva se borran solas
POINTER_PARK_AFTER = 0.8  # tras borrar, lo que tardan en desvanecerse las marcas (0,6 s) y un margen: luego se aparca
POINTER_CALLS = {"click": "tap", "move": "move", "box": "box", "point": "point"}
QUIET_TOOLS = {"point_at", "highlight", "clear_annotations", "notify"}


def tool_label(name: str) -> str | None:
    if name in QUIET_TOOLS:
        return None
    if name in TOOL_LABELS:
        return TOOL_LABELS[name]
    for app in ("Gmail", "Notion", "n8n"):
        if name.lower().startswith(app.lower()):
            return f"Consultando {app}…"
    return "Trabajando…"


class _IslandApi:
    def __init__(self, owner: "Overlays") -> None:
        self._owner = owner

    def island_hidden(self) -> None:  # la isla avisa al terminar de recogerse
        self._owner._order_out(self._owner.island)
        # Terminado el turno, fuera también el marco y el cursor que señalaban algo
        threading.Thread(target=self._owner.annotate, args=("clear", {}), daemon=True).start()

    def pill(self, w: float, h: float) -> None:  # tamaño actual de la pastilla (para saber si el ratón está encima)
        self._owner._pill = (float(w), float(h))

    def stop(self) -> None:  # la X de la isla
        self._owner._stop_clicked()

    def agente(self, action: str, num: int = 0) -> None:  # botones de las caras (equipo.py)
        threading.Thread(target=self._owner._agent_action, args=(str(action), int(num or 0)), daemon=True).start()


class _ScreensApi:
    def __init__(self, owner: "Overlays") -> None:
        self._owner = owner

    def cerrar(self) -> None:  # «Cerrar» o clic en lo oscuro de la vista de pantallas
        if self._owner.vista is not None:
            threading.Thread(target=self._owner.vista.cerrar, daemon=True).start()


class Overlays:
    def __init__(self) -> None:
        common: dict[str, Any] = dict(frameless=True, transparent=True, focus=False, on_top=True, easy_drag=False,
                                      shadow=False, hidden=True, resizable=False, background_color="#000000")
        self.island = webview.create_window("Jarvis · isla", str(UI / "island.html"), js_api=_IslandApi(self),
                                            width=ISLAND_W, height=ISLAND_H, **common)
        self.pointer = webview.create_window("Jarvis · señalador", str(UI / "pointer.html"),
                                             width=800, height=600, **common)
        # Vista de pantallas de los agentes (pantallas.py): a pantalla completa, solo al pulsar su botón
        self.screens = webview.create_window("Jarvis · pantallas", str(UI / "pantallas.html"), js_api=_ScreensApi(self),
                                             width=800, height=600, **common)
        self.equipo = None             # el equipo de Telegram (attach_equipo): sus caras van en la isla
        self.vista = None              # pantallas.Vista
        self.screen_h = 1080.0
        self.on_stop = None            # lo pone la app: qué hacer al pulsar la X de la isla
        self.on_open = None            # lo pone la app: traer la ventana de Jarvis (clic en una cara)
        self._pill = (44.0, 44.0)      # ancho y alto de la pastilla, según la isla
        self._island_frame = (0.0, 0.0, float(ISLAND_W), float(ISLAND_H))
        self._hover = False
        self._hover_thread: threading.Thread | None = None
        self._prev_app = None          # app en la que estabas antes de pulsar la X
        self.island_visible = False
        self._marks = 0  # cuenta de marcas: el borrado por inactividad solo actúa si no ha llegado otra
        self._pending = 3
        self._ready = threading.Event()
        for w in (self.island, self.pointer, self.screens):
            w.events.loaded += self._on_loaded

    # ------------------------------------------------------------ preparación nativa
    def _on_loaded(self) -> None:
        if self._ready.is_set():  # el señalador recargado tras quedarse en blanco: ya estaba preparado
            return
        self._pending -= 1
        if self._pending == 0:
            AppHelper.callAfter(self._native_setup)

    def _native_setup(self) -> None:
        frame = AppKit.NSScreen.screens()[0].frame()
        for win, level in ((self.screens, AppKit.NSStatusWindowLevel), (self.pointer, AppKit.NSStatusWindowLevel + 1),
                           (self.island, AppKit.NSStatusWindowLevel + 2)):
            ns = win.native
            ns.setLevel_(level)
            ns.setCollectionBehavior_(BEHAVIOR)
            ns.setIgnoresMouseEvents_(True)
            ns.setHasShadow_(False)
            ns.setOpaque_(False)
            # fuera de las capturas: Jarvis no se ve a sí mismo (salvo en modo pruebas, para poder comprobarlas)
            ns.setSharingType_(AppKit.NSWindowSharingReadOnly if _PRUEBAS.exists() else AppKit.NSWindowSharingNone)
        # pywebview hace las ventanas «sin marco» con título oculto, y macOS recoloca esas bajo la barra de menús
        # al mostrarlas: todo lo que se señalaba salía 25 px más abajo. Sin bordes de verdad, cubre la pantalla entera.
        self.pointer.native.setStyleMask_(AppKit.NSWindowStyleMaskBorderless)
        self.screens.native.setStyleMask_(AppKit.NSWindowStyleMaskBorderless)
        self.screens.native.setFrame_display_(frame, True)
        self._bring_pointer()
        self._park_pointer(self._marks)  # espera aparcado hasta la primera marca
        self._place_island()
        self._ready.set()

    def _place_island(self) -> None:
        """(Hilo principal) La isla, arriba en el centro de la pantalla principal (la de la barra de menús, la
        primera de NSScreen.screens()). No mainScreen(): esa es la de la ventana activa, y si al arrancar Jarvis el
        foco estaba en la pantalla secundaria, la isla se quedaba allí para siempre. Se mira cada vez que sale, por si
        conectas o cambias pantallas."""
        screen = AppKit.NSScreen.screens()[0]
        frame, visible = screen.frame(), screen.visibleFrame()
        x = frame.origin.x + (frame.size.width - ISLAND_W) / 2
        y = visible.origin.y + visible.size.height - ISLAND_H  # justo debajo de la barra de menús
        if self._island_frame[:2] != (x, y):
            self.island.native.setFrame_display_(AppKit.NSMakeRect(x, y, ISLAND_W, ISLAND_H), True)
            self._island_frame = (x, y, float(ISLAND_W), float(ISLAND_H))

    def _bring_pointer(self) -> None:
        """(Hilo principal) El señalador cubre la pantalla principal, la de la barra de menús, que es donde empiezan
        las coordenadas de los clics; si cambias la resolución o conectas otra pantalla, se recoloca. Y se queda
        siempre delante: es transparente, deja pasar los clics y no sale en las capturas. Antes se escondía entre
        usos, y al volver WebKit lo tenía dormido: a veces el avión no salía o llegaba tarde y el clic se veía
        con la flecha del Mac. Entre usos no se esconde: se aparca (ver _park_pointer)."""
        frame = AppKit.NSScreen.screens()[0].frame()
        ns = self.pointer.native
        if not AppKit.NSEqualRects(ns.frame(), frame):
            ns.setFrame_display_(frame, True)
        self.screen_h = frame.size.height
        ns.orderFrontRegardless()

    def _parked_frame(self):
        """Dónde espera el señalador entre usos: con su tamaño (la página no se recoloca), pero fuera de la pantalla
        salvo 1 px de una esquina, en una que no caiga en otra pantalla. Así sigue a la vista y WebKit no lo duerme,
        pero no tapa ninguna ventana: a pantalla completa y encima de todo, ⌘⇧4 + espacio lo elegía a él y, como no
        sale en las capturas, macOS decía que no podía capturar la ventana."""
        screens = list(AppKit.NSScreen.screens())
        f = screens[0].frame()
        x, y, w, h = f.origin.x, f.origin.y, f.size.width, f.size.height
        corners = ((x - w + 1, y - h + 1), (x + w - 1, y - h + 1), (x - w + 1, y + h - 1), (x + w - 1, y + h - 1))
        for cx, cy in corners:
            rect = AppKit.NSMakeRect(cx, cy, w, h)
            if not any(AppKit.NSIntersectsRect(rect, s.frame()) for s in screens[1:]):
                return rect
        return AppKit.NSMakeRect(corners[0][0], corners[0][1], w, h)

    def _park_pointer(self, marks: int) -> None:
        """(Hilo principal) Aparca el señalador, salvo que haya llegado otra marca desde que se pidió: annotate
        cuenta la marca antes de traerlo delante, así que un aparcado atrasado nunca esconde un avión en vuelo."""
        if marks == self._marks:
            self.pointer.native.setFrame_display_(self._parked_frame(), False)

    def _on_main(self, fn, timeout: float = 1.0) -> None:
        """Ejecuta fn en el hilo principal y espera a que termine (como mucho `timeout` s)."""
        if AppKit.NSThread.isMainThread():
            fn()
            return
        done = threading.Event()

        def run() -> None:
            try:
                fn()
            finally:
                done.set()
        AppHelper.callAfter(run)
        done.wait(timeout)

    def _order_front(self, win) -> None:
        if win is self.island:
            AppHelper.callAfter(self._place_island)
        AppHelper.callAfter(win.native.orderFrontRegardless)

    def _order_out(self, win) -> None:
        if win is self.island:
            self.island_visible = False
            self._set_hover(False)
        AppHelper.callAfter(win.native.orderOut_, None)

    # ------------------------------------------------------------ ratón sobre la isla
    def synthetic_mouse(self, on: bool) -> None:
        """Jarvis (o un agente) va a mover el ratón para pulsar o desplazar: la isla y la vista de pantallas dejan
        pasar ese clic, aunque la flecha pase por encima de ellas (si no, se lo quedaban y no llegaba a la web)."""
        if not on or not self._ready.is_set():
            return

        def ignore() -> None:
            self.island.native.setIgnoresMouseEvents_(True)
            self.screens.native.setIgnoresMouseEvents_(True)
        self._on_main(ignore)

    def _mouse_on_pill(self) -> bool:
        from . import tools
        if time.time() < tools.synthetic_mouse_until:  # el ratón lo mueve Jarvis, no tú
            return False
        p = AppKit.NSEvent.mouseLocation()  # coordenadas de Cocoa: la y cuenta desde abajo
        fx, fy, fw, fh = self._island_frame
        w, h = self._pill
        m = 8  # un poco de margen para que no parpadee en el borde
        left = fx + (fw - w) / 2 - m
        top = fy + fh - 6 + m            # la pastilla está 6 px por debajo del borde superior
        bottom = fy + fh - 6 - h - m
        return left <= p.x <= left + w + 2 * m and bottom <= p.y <= top

    def _set_hover(self, on: bool) -> None:
        if on == self._hover:
            return
        self._hover = on
        if on:
            front = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
            if front is not None and front.processIdentifier() != os.getpid():
                self._prev_app = front
        # Solo acepta clics mientras el ratón está encima de la pastilla; el resto deja pasar los clics.
        AppHelper.callAfter(self.island.native.setIgnoresMouseEvents_, not on)
        self._js(self.island, f"island.hover({'true' if on else 'false'})")

    def _hover_loop(self) -> None:
        last = None
        while self.island_visible:
            try:
                on = self._mouse_on_pill()
                self._set_hover(on)
                if on and self.equipo is not None:  # sobre las caras: a cuál apunta (bocadillo sin hacer clic)
                    p = AppKit.NSEvent.mouseLocation()
                    fx, fy, fw, fh = self._island_frame
                    pos = (round(p.x - fx), round(fy + fh - p.y))
                    if pos != last:
                        last = pos
                        self._js(self.island, f"island.mouse({pos[0]},{pos[1]})")
                elif last is not None:
                    last = None
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.06)
        self._set_hover(False)
        self._hover_thread = None

    def _stop_clicked(self) -> None:
        if self.on_stop:
            threading.Thread(target=self.on_stop, daemon=True).start()
        prev = self._prev_app
        if prev is not None:  # que la X no te saque de la app en la que estabas
            AppHelper.callAfter(lambda: prev.activateWithOptions_(0))

    def _js(self, win, code: str) -> None:
        if not self._ready.is_set():
            return
        try:
            win.evaluate_js(code)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------ caras de los agentes (equipo.py)
    def attach_equipo(self, equipo: Any) -> None:
        from .pantallas import Vista
        self.equipo = equipo
        self.vista = Vista(self)
        equipo.on_cambio.append(lambda _snap: self._push_agents())

    def _push_agents(self) -> None:
        data = self.equipo.estado()
        if data or self.island_visible:
            self.island_call("agents", data)
        if self.vista is not None and self.vista.abierta:
            threading.Thread(target=self.vista.actualizar, daemon=True).start()

    def _agent_action(self, action: str, num: int) -> None:
        if action == "abrir":  # clic en una cara: la ventana de Jarvis delante (sin devolverte a la app de antes)
            if self.on_open:
                self.on_open()
            return
        if action == "pantallas":
            self.vista.toggle()
            return
        if action == "ver":
            self.vista.abrir(foco=num)
            return
        if action == "detener" and num == 1 and self.equipo.principal is not None:  # Jarvis mismo
            self.equipo.principal.cancelar()
        elif action == "detener" and (w := self.equipo.trabajador(num)) is not None:
            w.cancelar()
            from .telegram_bot import send_message
            try:
                send_message(f"⏹ He parado a {w.nombre} ({w.num}) desde la isla: «{w.titulo}».")
            except Exception:  # noqa: BLE001
                pass
        prev = self._prev_app  # un clic en la isla no te saca de la app en la que estabas
        if prev is not None:
            AppHelper.callAfter(lambda: prev.activateWithOptions_(0))

    # ------------------------------------------------------------ vista de pantallas (pantallas.py)
    def screens_show(self, data: dict[str, Any]) -> None:
        self._order_front(self.screens)
        self._js(self.screens, f"vista.show({json.dumps(data, ensure_ascii=False)})")

    def screens_update(self, agentes: list[dict[str, Any]]) -> None:
        self._js(self.screens, f"vista.update({json.dumps(agentes, ensure_ascii=False)})")

    def screens_hide(self) -> None:
        self._js(self.screens, "vista.hide()")
        threading.Timer(0.32, AppHelper.callAfter, args=(self.screens.native.orderOut_, None)).start()
        AppHelper.callAfter(self.screens.native.setIgnoresMouseEvents_, True)

    # ------------------------------------------------------------ isla
    def island_call(self, method: str, *args: Any) -> None:
        if not self._ready.is_set():
            return
        if method == "vista" and not self.island_visible:
            return
        quiet = ("level", "speaking", "finish", "hide", "jarvisDone")  # no abren la isla si está recogida
        if method == "pending" and not (args and args[0]):
            quiet += ("pending",)
        if method not in quiet and not self.island_visible:
            self.island_visible = True
            self._order_front(self.island)
            if self._hover_thread is None:
                self._hover_thread = threading.Thread(target=self._hover_loop, daemon=True)
                self._hover_thread.start()
        if method in quiet and not self.island_visible:
            return
        self._js(self.island, f"island.{method}({','.join(json.dumps(a, ensure_ascii=False) for a in args)})")

    # ------------------------------------------------------------ señalador
    def _mouse_css(self) -> list[float]:
        p = AppKit.NSEvent.mouseLocation()
        return [p.x, self.screen_h - p.y]  # Cocoa cuenta la y desde abajo; la web, desde arriba

    def _pointer_js(self, call: str) -> bool:
        """Llama a pointer.* y dice si la página la ha recibido (False si está en blanco o aún cargando)."""
        if not self.pointer.events._pywebviewready.wait(4):  # recargándose: no bloquear el clic los 20 s de pywebview
            return False
        try:
            return self.pointer.evaluate_js(f"window.pointer ? ({call}, true) : false") is True
        except Exception:  # noqa: BLE001
            return False

    def annotate(self, kind: str, data: dict[str, Any]) -> bool:
        """Dibuja en el señalador. Devuelve si el avión ha salido de verdad (para los clics)."""
        if not self._ready.is_set():
            return False
        if kind == "clear":
            self._pointer_js("pointer.clear()")
            threading.Timer(POINTER_PARK_AFTER, AppHelper.callAfter, args=(self._park_pointer, self._marks)).start()
            return True
        self._marks += 1
        threading.Timer(MARKS_IDLE_CLEAR, self._idle_clear, args=(self._marks,)).start()
        self._on_main(self._bring_pointer)  # delante y en su sitio antes de que salga el avión
        x, y = data["x"], data["y"]
        args = [x, y, data["w"], data["h"]] if kind == "box" else [x, y]
        if kind in ("box", "point"):
            args.append(data.get("label", ""))
        args.append(self._mouse_css())  # sale de donde está tu ratón
        call = f"pointer.{POINTER_CALLS.get(kind, 'point')}({','.join(json.dumps(a, ensure_ascii=False) for a in args)})"
        if self._pointer_js(call):
            return True
        # WebKit a veces descarga la página de una ventana transparente que lleva rato sin cambiar y la deja en
        # blanco: se recarga y se vuelve a intentar, para que el avión salga siempre.
        self.pointer.load_url(self.pointer.real_url)
        return self._pointer_js(call)

    def _idle_clear(self, marks: int) -> None:
        if marks == self._marks:  # no ha habido marcas nuevas desde entonces
            self.annotate("clear", {})

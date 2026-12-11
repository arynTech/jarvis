"""Vista de pantallas: al pulsar el botón de la isla, las ventanas en las que trabajan los agentes se ponen en
mosaico (arriba a la izquierda uno, arriba a la derecha otro…) para verlos trabajar en directo, con su cara, su
nombre y lo que están pensando encima de cada una. Al cerrarla, todo vuelve a como estaba.

Cada trabajador del equipo usa su propia ventana de Chrome (chrome._worker_tab): son ventanas de verdad, así que
se ven moverse y hasta puedes tocarlas. Quien no tiene ventana (comandos, apps, el ratón) sale como una tarjeta con
lo que está haciendo; si usa el ratón, espera quieto mientras miras (equipo.coger_pantalla).
"""
from __future__ import annotations

import os
import subprocess
import threading
import time
from typing import Any

import AppKit
from PyObjCTools import AppHelper

from . import chrome, tools

TOP = 84        # hueco para la isla
LABEL = 40      # la etiqueta de cada ventana (cara, nombre, pensamiento)
GAP = 22
SIDE = 28
BOTTOM = 24


def _grid(n: int) -> tuple[int, int]:
    return {1: (1, 1), 2: (2, 1), 3: (2, 2), 4: (2, 2)}.get(n, (3, 2))


def layout(n: int, W: float, H: float) -> list[tuple[float, float, float, float]]:
    """n huecos (x, y, ancho, alto) de ventana, en puntos y desde arriba a la izquierda, con sitio para su etiqueta."""
    cols, rows = _grid(n)
    cw = (W - 2 * SIDE - (cols - 1) * GAP) / cols
    ch = (H - TOP - BOTTOM - (rows - 1) * GAP) / rows - LABEL
    if n == 1:  # una sola: grande pero no a pantalla completa
        cw, ch = min(cw, W * .78), min(ch, (H - TOP - BOTTOM) * .9 - LABEL)
    out = []
    for i in range(n):
        r, c = divmod(i, cols)
        in_row = min(cols, n - r * cols)  # la última fila, centrada
        x0 = (W - (in_row * cw + (in_row - 1) * GAP)) / 2
        out.append((x0 + c * (cw + GAP), TOP + r * (ch + LABEL + GAP) + LABEL, cw, ch))
    return out


def _osa(script: str, *args: str) -> str:
    try:
        r = subprocess.run(["osascript", "-e", script, *args], capture_output=True, text=True, timeout=15)
    except subprocess.TimeoutExpired:
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def _bounds(wid: str) -> list[int] | None:
    out = _osa('on run argv\ntell application "Google Chrome"\nrepeat with w in windows\n'
               'if ((id of w) as text) is (item 1 of argv) then\nset b to bounds of w\n'
               'return ((item 1 of b) as text) & "," & (item 2 of b) & "," & (item 3 of b) & "," & (item 4 of b)\n'
               'end if\nend repeat\nend tell\nreturn ""\nend run', wid)
    try:
        return [int(float(v)) for v in out.split(",")] if out else None
    except ValueError:
        return None


def _volver_a(app: Any) -> None:
    """Pone delante esa app. macOS a veces ignora que otra app la active (si Jarvis no está delante): entonces
    por LaunchServices, que siempre vale."""
    AppHelper.callAfter(lambda: app.activateWithOptions_(0))
    time.sleep(0.35)
    front = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
    if front is not None and front.processIdentifier() != app.processIdentifier() and (b := app.bundleIdentifier()):
        subprocess.run(["open", "-b", str(b)], capture_output=True)


class Vista:
    def __init__(self, overlays: Any) -> None:
        self.ov = overlays
        self.abierta = False
        self.lock = threading.RLock()
        self._prev_app = None
        self._prev_front: str = ""                      # la ventana de Chrome que tenías delante
        self._saved: dict[str, list[int]] = {}         # ventana → dónde estaba antes
        self._holes: list[tuple[float, float, float, float]] = []
        self._nums: tuple = ()
        self._ignoring = None
        self._looping = False

    # ------------------------------------------------------------ abrir / cerrar
    def toggle(self) -> None:
        if self.abierta:
            self.cerrar()
        else:
            self.abrir()

    def abrir(self, foco: int | None = None) -> None:
        eq = self.ov.equipo
        with self.lock:
            agentes = [a for a in eq.estado() if a["estado"] not in ("terminado", "cancelada")] if eq else []
            if not agentes:
                return
            if not self.abierta:
                # Al pulsar la isla, Jarvis se pone delante un momento: la tuya es la de antes de pasar el ratón
                front = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
                if front is None or front.processIdentifier() == os.getpid():
                    front = self.ov._prev_app
                self._prev_app = front
                # Tu ventana de Chrome de delante (no una de los agentes), para dejarla otra vez la primera
                suyas = [str(t.agent.turn.get(chrome.WIN_KEY)) for t in eq.trabajadores
                         if t.agent is not None and t.agent.turn.get(chrome.WIN_KEY)]
                self._prev_front = _osa('on run argv\nif application "Google Chrome" is not running then return ""\n'
                                        'tell application "Google Chrome"\nrepeat with w in windows\n'
                                        'if mode of w is "normal" and minimized of w is false and '
                                        '(argv does not contain ((id of w) as text)) then return (id of w) as text\n'
                                        'end repeat\nend tell\nreturn ""\nend run', *suyas)
                self._saved = {}
                self.abierta = True
                eq.vista_abierta = True
            if foco is not None:  # el que has pedido ver, el primero (arriba a la izquierda)
                agentes.sort(key=lambda a: a["num"] != foco)
            self._colocar(agentes)
        eq.cambio()
        self.ov.island_call("vista", True)

    def _colocar(self, agentes: list[dict[str, Any]]) -> None:
        eq = self.ov.equipo
        frame = AppKit.NSScreen.mainScreen().frame()
        W, H = float(frame.size.width), float(frame.size.height)
        rects = layout(len(agentes), W, H)
        tiles, holes, script_args = [], [], []
        for a, (x, y, w, h) in zip(agentes, rects):
            t = eq.trabajador(a["num"])
            win = chrome.worker_window(t.agent.turn) if t and t.agent is not None else None
            tile = {**a, "x": x, "y": y, "w": w, "h": h, "chrome": bool(win)}
            if win:
                wid, tid = win
                if wid not in self._saved and (b := _bounds(wid)):
                    self._saved[wid] = b
                script_args += [wid, tid, str(int(x)), str(int(y)), str(int(x + w)), str(int(y + h))]
            tiles.append(tile)
        if script_args:
            # Cada ventana a su hueco, con la pestaña del agente a la vista; Chrome delante y las suyas encima
            _osa('on run argv\ntell application "Google Chrome"\nactivate\n'
                 'repeat with k from 1 to (count of argv) by 6\nset wid to item k of argv\n'
                 'repeat with w in windows\nif ((id of w) as text) is wid then\n'
                 'if minimized of w then set minimized of w to false\n'
                 'set bounds of w to {(item (k + 2) of argv) as integer, (item (k + 3) of argv) as integer, '
                 '(item (k + 4) of argv) as integer, (item (k + 5) of argv) as integer}\n'
                 'set ids to id of tabs of w\nrepeat with i from 1 to count of ids\n'
                 'if ((item i of ids) as text) is (item (k + 1) of argv) then set active tab index of w to i\n'
                 'end repeat\nset index of w to 1\nend if\nend repeat\nend repeat\nend tell\nend run', *script_args)
            time.sleep(0.25)
            for tile in tiles:  # Chrome puede no dejarla tan pequeña: el marco va donde ha quedado de verdad
                t = eq.trabajador(tile["num"])
                win = chrome.worker_window(t.agent.turn) if tile["chrome"] else None
                if win and (b := _bounds(win[0])):
                    tile.update(x=b[0], y=b[1], w=b[2] - b[0], h=b[3] - b[1])
                    holes.append((b[0], b[1], b[2] - b[0], b[3] - b[1]))
        self._holes = holes
        self._nums = tuple((t["num"], t["chrome"]) for t in tiles)
        self.ov.screens_show({"W": W, "H": H, "tiles": tiles})
        if not self._looping:
            self._looping = True
            threading.Thread(target=self._mouse_loop, daemon=True).start()

    def actualizar(self) -> None:
        """Algo ha cambiado en el equipo: textos al día; si ha entrado o salido alguien (o tiene ventana nueva),
        se recolocan; si ya no queda nadie trabajando, se cierra."""
        if not self.abierta:
            return
        eq = self.ov.equipo
        agentes = [a for a in eq.estado() if a["estado"] not in ("terminado", "cancelada")]
        if not agentes:
            self.cerrar()
            return
        with self.lock:
            nums = tuple((a["num"], a["chrome"]) for a in agentes)
            if {n for n, _ in nums} != {n for n, _ in self._nums} or \
                    any(c and not dict(self._nums).get(n) for n, c in nums):
                self._colocar(agentes)
                return
        self.ov.screens_update(agentes)

    def cerrar(self) -> None:
        with self.lock:
            if not self.abierta:
                return
            self.abierta = False
            self.ov.screens_hide()
            args: list[str] = []
            for wid, b in self._saved.items():
                args += [wid, *(str(v) for v in b)]
            # Las ventanas de los agentes, a su sitio; la tuya de Chrome, otra vez la primera
            _osa('on run argv\nif application "Google Chrome" is not running then return\n'
                 'tell application "Google Chrome"\nrepeat with k from 2 to (count of argv) by 5\n'
                 'repeat with w in windows\nif ((id of w) as text) is (item k of argv) then\n'
                 'set bounds of w to {(item (k + 1) of argv) as integer, (item (k + 2) of argv) as integer, '
                 '(item (k + 3) of argv) as integer, (item (k + 4) of argv) as integer}\nend if\nend repeat\n'
                 'end repeat\nif (item 1 of argv) is not "" then\nrepeat with w in windows\n'
                 'if ((id of w) as text) is (item 1 of argv) then set index of w to 1\nend repeat\nend if\n'
                 'end tell\nend run', self._prev_front, *args)
            prev = self._prev_app
            if prev is not None:  # vuelves a la app en la que estabas
                threading.Thread(target=_volver_a, args=(prev,), daemon=True).start()
            self._saved, self._holes, self._nums = {}, [], ()
            if self.ov.equipo is not None:
                self.ov.equipo.vista_abierta = False
        if self.ov.equipo is not None:
            self.ov.equipo.cambio()
        self.ov.island_call("vista", False)

    # ------------------------------------------------------------ ratón: dentro de una ventana pasa a Chrome
    def _mouse_loop(self) -> None:
        win = self.ov.screens.native
        H = AppKit.NSScreen.mainScreen().frame().size.height
        while self.abierta:
            p = AppKit.NSEvent.mouseLocation()
            x, y = p.x, H - p.y
            inside = any(hx <= x <= hx + hw and hy <= y <= hy + hh for hx, hy, hw, hh in self._holes)
            if time.time() < tools.synthetic_mouse_until:  # clic o rueda de un agente: que llegue a su ventana
                inside = True
            if inside != self._ignoring:
                self._ignoring = inside
                AppHelper.callAfter(win.setIgnoresMouseEvents_, inside)
            time.sleep(0.04)
        self._ignoring = None
        self._looping = False

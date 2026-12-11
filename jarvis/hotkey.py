"""Atajo global con dos teclas modificadoras (por defecto Control + Opción), como HeyClicky:

- Mantenerlas pulsadas: Jarvis graba mientras hablas y envía al soltar.
- Un toque rápido: Jarvis escucha hasta que te callas.

Solo cuenta si pulsas exactamente esa combinación sin tocar ninguna otra tecla, así no se activa
con atajos como ⌃⌥⌘T. Escuchar el teclado fuera de la app necesita el permiso
de Accesibilidad (Ajustes del Sistema › Privacidad y seguridad › Accesibilidad) para la app
desde la que se abre Jarvis (Terminal si usas Jarvis.command).
"""
from __future__ import annotations

import ctypes
import os
import threading
import time
from typing import Callable

import AppKit
import objc
from Foundation import NSDictionary
from PyObjCTools import AppHelper

MODIFIERS = {
    "ctrl": AppKit.NSEventModifierFlagControl, "control": AppKit.NSEventModifierFlagControl,
    "option": AppKit.NSEventModifierFlagOption, "alt": AppKit.NSEventModifierFlagOption,
    "cmd": AppKit.NSEventModifierFlagCommand, "command": AppKit.NSEventModifierFlagCommand,
    "shift": AppKit.NSEventModifierFlagShift, "fn": AppKit.NSEventModifierFlagFunction,
}
ALL_MODIFIERS = (AppKit.NSEventModifierFlagControl | AppKit.NSEventModifierFlagOption
                 | AppKit.NSEventModifierFlagCommand | AppKit.NSEventModifierFlagShift
                 | AppKit.NSEventModifierFlagFunction)
# Las flechas y teclas F llevan la marca «fn» aunque no pulses fn: para decidir si una tecla es parte de un
# atajo (⌃⌥T…) no cuenta.
REAL_MODIFIERS = ALL_MODIFIERS & ~AppKit.NSEventModifierFlagFunction
PRETTY = {"ctrl": "Control", "control": "Control", "option": "Opción", "alt": "Opción",
          "cmd": "Comando", "command": "Comando", "shift": "Mayúsculas", "fn": "Fn"}

_ax = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
_ax.AXIsProcessTrusted.restype = ctypes.c_bool
_ax.AXIsProcessTrustedWithOptions.restype = ctypes.c_bool
_ax.AXIsProcessTrustedWithOptions.argtypes = [ctypes.c_void_p]


def accessibility_trusted(prompt: bool = False) -> bool:
    """¿Tiene Jarvis permiso de Accesibilidad? Con prompt=True macOS muestra su aviso para darlo."""
    if not prompt:
        return bool(_ax.AXIsProcessTrusted())
    opts = NSDictionary.dictionaryWithObject_forKey_(True, "AXTrustedCheckOptionPrompt")
    return bool(_ax.AXIsProcessTrustedWithOptions(objc.pyobjc_id(opts)))


def parse_combo(combo: str) -> int:
    mask = 0
    for part in combo.lower().replace(" ", "").split("+"):
        if part not in MODIFIERS:
            raise ValueError(f"Tecla no válida en JARVIS_HOTKEY: {part!r} (usa ctrl, option, cmd, shift o fn)")
        mask |= MODIFIERS[part]
    if bin(mask).count("1") < 2:
        raise ValueError("JARVIS_HOTKEY necesita al menos dos teclas modificadoras, p. ej. ctrl+option")
    return mask


def describe(combo: str) -> str:
    return " + ".join(PRETTY.get(p, p) for p in combo.lower().replace(" ", "").split("+"))


class ChordHotkey:
    HOLD_AFTER = 0.3  # más de esto pulsado = «mantener para hablar»; menos = toque

    def __init__(self, combo: str, on_tap: Callable[[], None], on_hold_start: Callable[[], None],
                 on_hold_end: Callable[[], None], on_hold_cancel: Callable[[], None]) -> None:
        self.mask = parse_combo(combo)
        self.on_tap, self.on_hold_start = on_tap, on_hold_start
        self.on_hold_end, self.on_hold_cancel = on_hold_end, on_hold_cancel
        self.armed_at: float | None = None
        self.arm_id = 0
        self.holding = False
        self.tainted = False  # otra tecla de por medio: no dispara hasta soltarlo todo
        self.last_flags = 0
        self.monitors: list = []
        self.on_permission_missing: Callable[[], None] | None = None
        self.on_escape: Callable[[], None] | None = None  # Esc en cualquier app (para parar a Jarvis)

    def start(self) -> None:
        """Instala los monitores en el hilo principal. Si falta el permiso, lo pide y espera a tenerlo."""
        AppHelper.callAfter(self._install)
        if not accessibility_trusted():
            print("Atajo y Esc global: sin permiso de Accesibilidad; lo pido y espero.", flush=True)
            accessibility_trusted(prompt=True)
            if self.on_permission_missing:
                self.on_permission_missing()
            threading.Thread(target=self._wait_for_permission, daemon=True).start()

    def _wait_for_permission(self) -> None:
        # Un monitor global instalado sin permiso no recibe nada: al concederlo, lo reinstalamos.
        while not accessibility_trusted():
            time.sleep(2)
        AppHelper.callAfter(self._install)

    def _install(self) -> None:
        for m in self.monitors:
            AppKit.NSEvent.removeMonitor_(m)
        mask = AppKit.NSEventMaskFlagsChanged | AppKit.NSEventMaskKeyDown

        def local(event):
            self._on_event(event)
            return event

        self.monitors = [
            AppKit.NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(mask, self._on_event),
            AppKit.NSEvent.addLocalMonitorForEventsMatchingMask_handler_(mask, local),
        ]

    @staticmethod
    def _fire(fn: Callable[[], None]) -> None:
        threading.Thread(target=fn, daemon=True).start()

    def _abort(self) -> None:
        """Otra tecla de por medio: era otro atajo. Si ya estaba grabando, se cancela."""
        if self.holding:
            self.holding = False
            self._fire(self.on_hold_cancel)
        self.armed_at, self.tainted = None, True

    def _check_hold(self, arm_id: int) -> None:
        AppHelper.callAfter(self._start_hold, arm_id)  # el estado se toca siempre en el hilo principal

    def _start_hold(self, arm_id: int) -> None:
        still_held = (AppKit.NSEvent.modifierFlags() & ALL_MODIFIERS) == self.mask  # las dos siguen pulsadas
        if arm_id == self.arm_id and self.armed_at is not None and not self.tainted and not self.holding and still_held:
            self.holding = True
            self._fire(self.on_hold_start)

    @staticmethod
    def _from_jarvis(event) -> bool:
        """¿La pulsación la ha generado el propio Jarvis (press_keys)? Esas no cuentan como tuyas."""
        try:
            import Quartz
            return Quartz.CGEventGetIntegerValueField(event.CGEvent(), Quartz.kCGEventSourceUnixProcessID) == os.getpid()
        except Exception:  # noqa: BLE001
            return False

    def _on_event(self, event) -> None:
        if event.type() == AppKit.NSEventTypeKeyDown:
            if event.keyCode() == 53 and self.on_escape and not self._from_jarvis(event):  # 53 = Esc
                self._fire(self.on_escape)
            # Solo es «otro atajo» si hay modificadoras pulsadas (⌃⌥T, ⌃C…). Escribir normal no cuenta: antes
            # dejaba el atajo bloqueado y la primera pulsación después de escribir no hacía nada.
            if self.armed_at is not None or self.holding or event.modifierFlags() & REAL_MODIFIERS:
                self._abort()
            return
        flags = event.modifierFlags() & ALL_MODIFIERS
        last, self.last_flags = self.last_flags, flags
        if bin(flags).count("1") <= 1 and not self.holding and self.armed_at is None:
            # Con una sola tecla (o ninguna) pulsada empieza otra combinación: si macOS no nos avisó de que
            # soltaste la anterior, aquí se olvida y la siguiente pulsación funciona a la primera.
            self.tainted = False
        if flags == 0:
            if self.holding:
                self._fire(self.on_hold_end)
            elif self.armed_at is not None and not self.tainted:
                self._fire(self.on_tap)
            self.armed_at, self.holding, self.tainted = None, False, False
            self.arm_id += 1
        elif flags == self.mask:
            # Nueva pulsación; o la anterior quedó a medias (soltaste una y la volviste a pulsar, o se perdió
            # el aviso de soltar): se empieza de cero en vez de ignorarla.
            fresh = self.armed_at is None or (not self.holding and last != self.mask)
            if fresh and not self.tainted:
                self.armed_at = time.monotonic()
                self.arm_id += 1
                threading.Timer(self.HOLD_AFTER, self._check_hold, args=(self.arm_id,)).start()
        elif flags & ~self.mask:  # ha entrado otra modificadora (⌘, ⇧…): es otro atajo
            self._abort()
        elif self.armed_at is not None and not self.holding:
            # Soltaste una de las dos antes de que contara como «mantener»: es un toque; se decide al soltar todo.
            pass

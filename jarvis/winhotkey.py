"""Atajo global en Windows: lo mismo que hotkey.py en el Mac, con la misma interfaz (ChordHotkey, describe).

- Mantener las dos teclas (por defecto Ctrl + Alt izquierdo): Jarvis graba mientras hablas y envía al soltar.
- Un toque rápido: Jarvis escucha hasta que te callas.
- Esc en cualquier app: para a Jarvis.

Solo cuenta esa combinación exacta, sin otra tecla de por medio, así no salta con Ctrl+Alt+Supr ni con atajos de
otras apps. «option»/«alt» es solo el Alt IZQUIERDO: el derecho es AltGr en los teclados españoles (@, #, €…) y
Windows lo manda como Ctrl + Alt, así que con él saltaría al escribir.

Se sondea el teclado (GetAsyncKeyState cada 20 ms) en vez de instalar un gancho de teclado (WH_KEYBOARD_LL): con un
gancho en Python, cuando Jarvis está ocupado (Whisper, una respuesta larga) todo Windows teclearía a trompicones, y
Windows lo quita sin avisar si tarda. No necesita permisos.
"""
from __future__ import annotations

import threading
import time
from typing import Callable

from . import winput

# Cada modificadora y las teclas físicas que cuentan como ella (izquierda/derecha)
GROUPS: dict[str, tuple[int, ...]] = {
    "ctrl": (0xA2, 0xA3), "alt": (0xA4,), "altgr": (0xA5,), "shift": (0xA0, 0xA1), "win": (0x5B, 0x5C),
}
NAMES = {"ctrl": "ctrl", "control": "ctrl", "option": "alt", "alt": "alt", "opt": "alt", "shift": "shift",
         "mayus": "shift", "cmd": "win", "command": "win", "win": "win", "windows": "win", "altgr": "altgr"}
PRETTY = {"ctrl": "Ctrl", "alt": "Alt", "altgr": "AltGr", "shift": "Mayús", "win": "Windows"}
_MODIFIER_VKS = {vk for vks in GROUPS.values() for vk in vks} | {0x10, 0x11, 0x12}
# «Otra tecla»: todo menos ratón (0x01–0x06), modificadoras y VK_PACKET (lo que manda type_text)
OTHER_VKS = tuple(vk for vk in range(0x08, 0xFF) if vk not in _MODIFIER_VKS and vk != 0xE7)
VK_ESCAPE = 0x1B


def parse_combo(combo: str) -> frozenset[str]:
    mask: set[str] = set()
    for part in combo.lower().replace(" ", "").split("+"):
        if part == "fn":
            raise ValueError("JARVIS_HOTKEY: la tecla fn no existe para Windows; usa ctrl, alt, shift o win")
        if part not in NAMES:
            raise ValueError(f"Tecla no válida en JARVIS_HOTKEY: {part!r} (usa ctrl, alt, shift o win)")
        mask.add(NAMES[part])
    if len(mask) < 2:
        raise ValueError("JARVIS_HOTKEY necesita al menos dos teclas modificadoras, p. ej. ctrl+alt")
    return frozenset(mask)


def describe(combo: str) -> str:
    try:
        groups = sorted(parse_combo(combo), key=list(GROUPS).index)
    except ValueError:
        return combo
    return " + ".join(PRETTY[g] + (" izquierdo" if g == "alt" else "") for g in groups)


class ChordHotkey:
    HOLD_AFTER = 0.3  # más de esto pulsado = «mantener para hablar»; menos = toque
    POLL = 0.02

    def __init__(self, combo: str, on_tap: Callable[[], None], on_hold_start: Callable[[], None],
                 on_hold_end: Callable[[], None], on_hold_cancel: Callable[[], None]) -> None:
        self.mask = parse_combo(combo)
        self.on_tap, self.on_hold_start = on_tap, on_hold_start
        self.on_hold_end, self.on_hold_cancel = on_hold_end, on_hold_cancel
        self.on_permission_missing: Callable[[], None] | None = None  # en Windows no hace falta permiso
        self.on_escape: Callable[[], None] | None = None
        self._stop = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True, name="atajo-global").start()

    def stop(self) -> None:
        self._stop.set()

    @staticmethod
    def _fire(fn: Callable[[], None] | None) -> None:
        if fn:
            threading.Thread(target=fn, daemon=True).start()

    @staticmethod
    def _held() -> frozenset[str]:
        return frozenset(g for g, vks in GROUPS.items() if any(winput.is_down(vk) for vk in vks))

    @staticmethod
    def _other_key() -> bool:
        return any(winput.is_down(vk) for vk in OTHER_VKS)

    def _loop(self) -> None:
        armed_at: float | None = None
        holding = tainted = esc_was = False
        while not self._stop.wait(self.POLL):
            try:
                esc = winput.is_down(VK_ESCAPE)
                if esc and not esc_was and time.monotonic() > winput.injected_until:  # el Esc de press_keys no cuenta
                    self._fire(self.on_escape)
                esc_was = esc
                flags = self._held()
                busy = bool(flags) or armed_at is not None or holding
                if busy and self._other_key():
                    # Otra tecla de por medio (Ctrl+Alt+T, Ctrl+C…): era otro atajo. Si ya grababa, se cancela.
                    if holding:
                        self._fire(self.on_hold_cancel)
                    armed_at, holding, tainted = None, False, True
                    continue
                if not flags:
                    if holding:
                        self._fire(self.on_hold_end)
                    elif armed_at is not None and not tainted:
                        self._fire(self.on_tap)
                    armed_at, holding, tainted = None, False, False
                elif len(flags) <= 1 and armed_at is None and not holding:
                    tainted = False  # empieza otra combinación: lo de antes se olvida
                elif flags == self.mask:
                    if armed_at is None and not tainted:
                        armed_at = time.monotonic()
                    elif armed_at is not None and not holding and not tainted and \
                            time.monotonic() - armed_at >= self.HOLD_AFTER:
                        holding = True
                        self._fire(self.on_hold_start)
                elif flags - self.mask:  # ha entrado otra modificadora (Mayús, Windows, AltGr…): es otro atajo
                    if holding:
                        self._fire(self.on_hold_cancel)
                    armed_at, holding, tainted = None, False, True
                # Si soltaste una de las dos: si era un toque se decide al soltarlo todo; si grababa, sigue hasta soltar
            except Exception:  # noqa: BLE001  (que un fallo raro no deje a Jarvis sin atajo para siempre)
                time.sleep(1)

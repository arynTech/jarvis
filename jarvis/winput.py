"""Ratón y teclado en Windows con user32 (SendInput), sin dependencias: lo que en el Mac hace Quartz.

Coordenadas en píxeles físicos de la pantalla virtual (0,0 = arriba a la izquierda de la principal), las mismas
que da PIL.ImageGrab: pywebview pone el proceso «DPI aware» al arrancar y aquí se pide también por si se usa sin
ventana (jarvis.main, pruebas), así SetCursorPos no escala nada.

Solo se importa en Windows (tools.py, hotkey.py y ui_app.py lo cargan detrás de IS_WIN).
"""
from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes

if sys.platform != "win32":
    raise ImportError("winput solo funciona en Windows")

user32 = ctypes.WinDLL("user32", use_last_error=True)
ULONG_PTR = ctypes.c_size_t  # del tamaño de un puntero, como en la cabecera de Windows


class MOUSEINPUT(ctypes.Structure):
    # mouseData es DWORD en la cabecera, pero la rueda lo lee con signo: LONG deja pasar los negativos
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.LONG),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _INPUT_U(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_U)]


user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT
user32.SetCursorPos.argtypes = (ctypes.c_int, ctypes.c_int)
user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.VkKeyScanW.argtypes = (wintypes.WCHAR,)
user32.VkKeyScanW.restype = ctypes.c_short
user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP = 0x0020, 0x0040
MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x0800, 0x1000
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x0001, 0x0002, 0x0004
WHEEL_DELTA = 120
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79

VK_SHIFT, VK_CONTROL, VK_MENU, VK_LWIN = 0x10, 0x11, 0x12, 0x5B
# Nombres de teclas: los del Mac (cmd, option, return…) también valen. «cmd» es Control en Windows: los atajos que
# en el Mac van con ⌘ (copiar, pegar, buscar…) aquí van con Ctrl.
VK: dict[str, int] = {
    "enter": 0x0D, "return": 0x0D, "intro": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B, "space": 0x20,
    "espacio": 0x20, "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "supr": 0x2E, "forwarddelete": 0x2E,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27, "arriba": 0x26, "abajo": 0x28, "izquierda": 0x25,
    "derecha": 0x27, "home": 0x24, "inicio": 0x24, "end": 0x23, "fin": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "insert": 0x2D, "capslock": 0x14, "printscreen": 0x2C,
    "ctrl": VK_CONTROL, "control": VK_CONTROL, "cmd": VK_CONTROL, "command": VK_CONTROL, "meta": VK_CONTROL,
    "shift": VK_SHIFT, "mayus": VK_SHIFT, "alt": VK_MENU, "option": VK_MENU, "opt": VK_MENU,
    "win": VK_LWIN, "windows": VK_LWIN, "super": VK_LWIN,
    "volumeup": 0xAF, "volumedown": 0xAE, "mute": 0xAD, "volumemute": 0xAD,
    "playpause": 0xB3, "nexttrack": 0xB0, "prevtrack": 0xB1, "previoustrack": 0xB1, "stop": 0xB2,
    **{f"f{i}": 0x6F + i for i in range(1, 25)},
}
MODIFIERS = {VK_SHIFT, VK_CONTROL, VK_MENU, VK_LWIN}
# Sin la marca de «tecla extendida», Windows confunde las flechas y compañía con las del teclado numérico
_EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0xAD, 0xAE, 0xAF, 0xB0, 0xB1, 0xB2, 0xB3}


def ensure_dpi_aware() -> None:
    """Coordenadas físicas para todo el proceso, como hace pywebview al arrancar la ventana (SetProcessDPIAware): sin
    eso, con la pantalla al 125–150 %, SetCursorPos iría en píxeles «lógicos» y las capturas en físicos, y los clics
    caerían desplazados. Si el proceso ya lo es (la app con ventana), no se toca: cambiarlo a «por monitor» le
    descolocaría la ventana a pywebview. Solo hace algo sin ventana (jarvis.main, pruebas)."""
    try:
        user32.GetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        user32.GetAwarenessFromDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
        if user32.GetAwarenessFromDpiAwarenessContext(user32.GetThreadDpiAwarenessContext()) != 0:
            return
    except AttributeError:  # Windows antiguo: no se puede saber; pedirlo es inofensivo
        pass
    user32.SetProcessDPIAware()


def system_dpi() -> int:
    try:
        return int(user32.GetDpiForSystem()) or 96
    except AttributeError:
        return 96


def release_modifiers() -> None:
    """Suelta Ctrl, Alt, Mayús y Windows si se han quedado pulsadas (un atajo anterior, el tuyo): si no, cada letra de
    type_text sería un atajo."""
    held = [vk for vk in (0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C) if is_down(vk)]
    if held:
        _send(*[_key(vk, up=True) for vk in held])


# Hasta cuándo las teclas que se ven pulsadas son de Jarvis (press_keys): el atajo global no confunde su Esc con el
# tuyo. En Windows no hay forma de saber quién mandó una tecla sin un gancho de teclado (winhotkey.py dice por qué no).
injected_until = 0.0


def _send(*inputs: INPUT) -> None:
    global injected_until
    if any(i.type == INPUT_KEYBOARD for i in inputs):
        injected_until = time.monotonic() + 0.4
    arr = (INPUT * len(inputs))(*inputs)
    if user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT)) != len(inputs):
        # Lo normal: una ventana de administrador delante (UIPI no deja que un proceso normal le mande teclas)
        raise OSError("Windows no ha dejado mandar la pulsación (¿hay una ventana de administrador delante?)")


def _mouse(flags: int, data: int = 0) -> INPUT:
    return INPUT(type=INPUT_MOUSE, u=_INPUT_U(mi=MOUSEINPUT(0, 0, data, flags, 0, 0)))


def _key(vk: int, up: bool = False, scan: int = 0, unicode: bool = False) -> INPUT:
    flags = (KEYEVENTF_KEYUP if up else 0) | (KEYEVENTF_UNICODE if unicode else 0)
    if not unicode and vk in _EXTENDED:
        flags |= KEYEVENTF_EXTENDEDKEY
    return INPUT(type=INPUT_KEYBOARD, u=_INPUT_U(ki=KEYBDINPUT(vk, scan, flags, 0, 0)))


def virtual_screen() -> tuple[int, int, int, int]:
    """(x, y, ancho, alto) de todas las pantallas juntas, en píxeles físicos."""
    g = user32.GetSystemMetrics
    return g(SM_XVIRTUALSCREEN), g(SM_YVIRTUALSCREEN), g(SM_CXVIRTUALSCREEN), g(SM_CYVIRTUALSCREEN)


def cursor() -> tuple[int, int]:
    p = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def move(x: int, y: int) -> None:
    if not user32.SetCursorPos(int(x), int(y)):
        raise OSError(f"no he podido mover el ratón a ({x}, {y})")


def click(x: int, y: int, button: str = "left", clicks: int = 1) -> None:
    """Mueve el ratón a (x, y) y hace `clicks` clics (2 = doble clic) con ese botón."""
    down, up = {"right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
                "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP)}.get(
        button, (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP))
    move(x, y)
    time.sleep(0.03)  # que la ventana de debajo vea el ratón antes del clic (menús que se abren al pasar)
    for i in range(max(1, clicks)):
        _send(_mouse(down), _mouse(up))
        if i + 1 < clicks:
            time.sleep(0.05)  # dentro del tiempo de doble clic de Windows (500 ms por defecto)


def scroll(x: int, y: int, dy: float, dx: float = 0) -> None:
    """Rueda sobre (x, y): dy > 0 baja el contenido (ves lo de más abajo), como en el Mac. En «muescas»."""
    move(x, y)
    if dy:
        _send(_mouse(MOUSEEVENTF_WHEEL, int(-dy * WHEEL_DELTA)))  # en Windows, positivo = hacia arriba
    if dx:
        _send(_mouse(MOUSEEVENTF_HWHEEL, int(dx * WHEEL_DELTA)))


def type_text(text: str, delay: float = 0.004) -> None:
    """Escribe el texto tal cual (tildes, ñ, emojis) con KEYEVENTF_UNICODE: no depende del teclado configurado."""
    for ch in text.replace("\r\n", "\n"):
        if ch == "\n":
            _send(_key(0x0D), _key(0x0D, up=True))
        elif ch == "\t":
            _send(_key(0x09), _key(0x09, up=True))
        else:
            data = ch.encode("utf-16-le")  # fuera del plano básico (emojis) son dos unidades: se mandan las dos
            units = [int.from_bytes(data[i:i + 2], "little") for i in range(0, len(data), 2)]
            _send(*[_key(0, scan=u, unicode=True) for u in units],
                  *[_key(0, up=True, scan=u, unicode=True) for u in units])
        if delay:
            time.sleep(delay)


def _vk_for(name: str) -> tuple[int, int]:
    """(código de tecla, modificadoras que necesita: 1 Mayús, 2 Ctrl, 4 Alt) para un nombre («enter», «f5») o un
    carácter («a», «+», «@»). Lo de AltGr (@, #, € en un teclado español) sale como 2|4."""
    n = name.strip().lower().replace(" ", "").replace("_", "")
    if n in VK:
        return VK[n], 0
    if len(name) == 1:
        if name.isalnum() and name.isascii():
            return ord(name.upper()), 0
        code = user32.VkKeyScanW(name)
        if code != -1:
            return code & 0xFF, (code >> 8) & 0x07
    raise ValueError(f"no conozco la tecla «{name}»")


def press(combo: str) -> None:
    """Un atajo como «ctrl+c», «alt+f4», «cmd+shift+t», «enter» o «win+d»: pulsa en orden y suelta al revés."""
    parts = [p for p in combo.replace(" ", "").split("+") if p] or ([combo] if combo else [])
    if combo.endswith("++"):  # «ctrl++»: la última tecla es el propio «+»
        parts.append("+")
    if len(parts) == 1 and len(parts[0]) == 1 and _vk_for(parts[0])[1] & 0x06:
        type_text(parts[0])  # un carácter de AltGr suelto («@»): se escribe tal cual, sin depender del teclado
        return
    keys: list[int] = []
    for p in parts:
        vk, mods = _vk_for(p)
        if mods & 1 and VK_SHIFT not in keys:
            keys.insert(0, VK_SHIFT)
        keys.append(vk)
    if not keys:
        raise ValueError("no hay teclas que pulsar")
    _send(*[_key(k) for k in keys], *[_key(k, up=True) for k in reversed(keys)])


def is_down(vk: int) -> bool:
    """Si esa tecla está pulsada ahora mismo, tenga el foco quien lo tenga (para el atajo global)."""
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


def foreground() -> tuple[str, int]:
    """(título, pid) de la ventana que está delante."""
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return "", 0
    buf = ctypes.create_unicode_buffer(user32.GetWindowTextLengthW(hwnd) + 1)
    user32.GetWindowTextW(hwnd, buf, len(buf))
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return buf.value, pid.value

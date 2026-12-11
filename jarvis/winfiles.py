"""El selector de archivos «Abrir» de Windows (choose_files): lo que en el Mac hace tools.choose_files con Accesibilidad.

Sirve para el diálogo común de Windows, el que usan casi todas las apps (Office, WhatsApp, Discord, Teams, el
Explorador…): una ventana de clase «#32770» con la casilla «Nombre:» (control 1148). Jarvis escribe la ruta en esa
casilla con WM_SETTEXT (sin teclear, sin depender del foco ni del teclado), comprueba que ha quedado tal cual y pulsa
«Abrir» (el botón 1, IDOK) con BM_CLICK. Con varios archivos, primero lleva el selector a una carpeta solo con ellos
(tools._stage) y luego pone sus nombres entre comillas, como haría una persona.

Las webs de Chrome no pasan por aquí: chrome 'subir' le da los archivos a la página sin abrir el selector (cdp.py).
"""
from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes
from pathlib import Path

PANEL_BLIND = ("Error: hay un selector de archivos («Abrir») delante. No pulses Ctrl+A ni Intro en él a ciegas: usa "
               "choose_files con las rutas de los archivos y él elige y pulsa Abrir.")
NO_DIALOG = ("Error: no veo ningún selector de archivos («Abrir») abierto. Si es una web, no uses esto: chrome action "
             "'subir' con las rutas en `archivos` le da los archivos a la página él solo. En una app, pulsa antes su "
             "botón de subir o adjuntar. Si al pulsarlo no se abre, no repitas los clics: haz una captura y cuéntaselo "
             "al usuario.")
FILENAME_ID, OLD_FILENAME_ID, IDOK = 1148, 1152, 1
WM_SETTEXT, WM_GETTEXT, WM_GETTEXTLENGTH, BM_CLICK = 0x000C, 0x000D, 0x000E, 0x00F5
SMTO_ABORTIFHUNG = 0x0002

if sys.platform == "win32":
    _u32 = ctypes.WinDLL("user32", use_last_error=True)  # copia propia: no pisa los argtypes de pywebview
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _u32.EnumWindows.argtypes = (ENUMPROC, wintypes.LPARAM)
    _u32.EnumChildWindows.argtypes = (wintypes.HWND, ENUMPROC, wintypes.LPARAM)
    _u32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    _u32.IsWindowVisible.argtypes = (wintypes.HWND,)
    _u32.IsWindow.argtypes = (wintypes.HWND,)
    _u32.IsWindowEnabled.argtypes = (wintypes.HWND,)
    _u32.GetDlgCtrlID.argtypes = (wintypes.HWND,)
    _u32.GetParent.argtypes = (wintypes.HWND,)
    _u32.GetParent.restype = wintypes.HWND
    _u32.GetDlgItem.argtypes = (wintypes.HWND, ctypes.c_int)
    _u32.GetDlgItem.restype = wintypes.HWND
    _u32.GetForegroundWindow.restype = wintypes.HWND
    _u32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    _u32.SendMessageTimeoutW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, ctypes.c_void_p,
                                         wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t))
    _u32.SendMessageTimeoutW.restype = ctypes.c_size_t
    _u32.SetForegroundWindow.argtypes = (wintypes.HWND,)
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD))
    _k32.CloseHandle.argtypes = (wintypes.HANDLE,)


def _class(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(64)
    _u32.GetClassNameW(hwnd, buf, 64)
    return buf.value


def _children(hwnd: int) -> list[int]:
    out: list[int] = []
    cb = ENUMPROC(lambda h, _l: out.append(h) or True)
    _u32.EnumChildWindows(hwnd, cb, 0)
    return out


def _send(hwnd: int, msg: int, wp: int = 0, lp: ctypes.c_void_p | None = None) -> int | None:
    """SendMessage con plazo: si la app está colgada no se queda Jarvis esperando."""
    res = ctypes.c_size_t()
    if not _u32.SendMessageTimeoutW(hwnd, msg, wp, lp, SMTO_ABORTIFHUNG, 3000, ctypes.byref(res)):
        return None
    return res.value


def _text(hwnd: int) -> str:
    n = _send(hwnd, WM_GETTEXTLENGTH) or 0
    buf = ctypes.create_unicode_buffer(n + 2)
    _send(hwnd, WM_GETTEXT, n + 1, ctypes.cast(buf, ctypes.c_void_p))
    return buf.value


def _name_box(dialog: int) -> int | None:
    """La casilla «Nombre:» del diálogo: un Edit dentro del control 1148 (o el 1152 de los diálogos antiguos)."""
    for h in _children(dialog):
        if _class(h) != "Edit":
            continue
        p = h
        for _ in range(4):
            if _u32.GetDlgCtrlID(p) in (FILENAME_ID, OLD_FILENAME_ID):
                return h
            p = _u32.GetParent(p)
            if not p or p == dialog:
                break
    return None


def dialogs() -> list[int]:
    """Los selectores «Abrir» visibles, el que está delante primero."""
    found: list[int] = []

    def visit(h: int, _l: int) -> bool:
        if _u32.IsWindowVisible(h) and _class(h) == "#32770" and _name_box(h):
            found.append(h)
        return True
    _u32.EnumWindows(ENUMPROC(visit), 0)
    front = _u32.GetForegroundWindow()
    return sorted(found, key=lambda h: h != front)


def front_dialog() -> int | None:
    if sys.platform != "win32":
        return None
    front = _u32.GetForegroundWindow()
    return front if front and _class(front) == "#32770" and _name_box(front) else None


def _app_name(hwnd: int) -> str:
    pid = wintypes.DWORD()
    _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = _k32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return "la app"
    try:
        buf, n = ctypes.create_unicode_buffer(512), wintypes.DWORD(512)
        return Path(buf.value).stem if _k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)) else "la app"
    finally:
        _k32.CloseHandle(h)


def _put(box: int, text: str) -> bool:
    buf = ctypes.create_unicode_buffer(text)
    if _send(box, WM_SETTEXT, 0, ctypes.cast(buf, ctypes.c_void_p)) is None:
        return False
    return _text(box) == text


def _ok(dialog: int) -> bool:
    btn = _u32.GetDlgItem(dialog, IDOK)
    if not btn or not _u32.IsWindowEnabled(btn):
        return False
    return _send(btn, BM_CLICK) is not None


def _gone(dialog: int, timeout: float) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if not _u32.IsWindow(dialog) or not _u32.IsWindowVisible(dialog):
            return True
        time.sleep(0.1)
    return False


def choose(folder: Path, names: list[str]) -> str:
    """Elige `names` (que están en `folder`, ya preparada por tools._stage) en el selector abierto y pulsa Abrir."""
    end = time.time() + 6
    while not (found := dialogs()) and time.time() < end:
        time.sleep(0.25)
    if not found:
        return NO_DIALOG
    dialog = found[0]
    box = _name_box(dialog)
    if box is None:
        return "Error: el selector no tiene la casilla «Nombre» donde escribir la ruta. No he seleccionado nada."
    app = _app_name(dialog)
    if len(names) == 1:
        if not _put(box, str(folder / names[0])):
            return "Error: no he podido escribir la ruta en el selector (¿es de un programa de administrador?)."
    else:
        # Primero a la carpeta (escribir su ruta y «Abrir» la abre, no la elige); luego los nombres entre comillas
        if not _put(box, str(folder) + "\\") or not _ok(dialog):
            return "Error: no he podido llevar el selector a la carpeta de los archivos. No he seleccionado nada."
        time.sleep(0.8)
        if not _u32.IsWindow(dialog):
            return "Error: el selector se ha cerrado al cambiar de carpeta. Haz una captura para ver qué ha pasado."
        if not _put(box, " ".join(f'"{n}"' for n in names)):
            return "Error: no he podido escribir los nombres en el selector. No he seleccionado nada."
    if not _ok(dialog):
        return "Error: el botón Abrir del selector no está disponible. No he seleccionado nada."
    if not _gone(dialog, 5):
        extra = (" Puede que este selector solo acepte un archivo: prueba de uno en uno." if len(names) > 1 else "")
        return f"Error: he pulsado Abrir pero el selector sigue abierto.{extra} Haz una captura para ver qué pasa."
    return (f"Elegidos {len(names)} archivos en el selector de {app}: {', '.join(names)}. Haz una captura para "
            "comprobar que los está subiendo.")

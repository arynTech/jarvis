"""El Chrome de Jarvis (cdp.py + chrome.py) contra una web de prueba local (pruebas\\web), con un perfil temporal.

No toca el Chrome de la persona, ni el de Jarvis (~\\.jarvis\\chrome), ni Descargas: todo va a una carpeta temporal
que se borra al acabar. No gasta Claude.

    runtime\\python.exe pruebas\\probar_chrome.py            sin ventana (headless): abrir, pulsar, descargar, subir…
    runtime\\python.exe pruebas\\probar_chrome.py --ventana  con ventana de verdad: además mira si arranca minimizada
                                                             y si se pone delante cuando una web pide contraseña
"""
from __future__ import annotations

import ctypes
import functools
import os
import http.server
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
os.environ["JARVIS_CHROME_EXT"] = "0"  # esta prueba es la del Chrome propio de Jarvis (la extensión: probar_extension)
from jarvis import cdp, chrome  # noqa: E402

VENTANA = "--ventana" in sys.argv
WEB = Path(__file__).resolve().parent / "web"
TMP = Path(tempfile.mkdtemp(prefix="jarvis-prueba-chrome-"))
cdp.PROFILE, cdp.DOWNLOADS, cdp.CHROME_DIR = TMP / "perfil", TMP / "descargas", TMP / "sin-historial"
cdp.DOWNLOADS.mkdir()
if not VENTANA:
    cdp.FLAGS = [*cdp.FLAGS, "--headless=new"]
chrome._use_cdp()  # vuelve a copiar en chrome.py lo de cdp.py, ya con las carpetas de prueba
fallos: list[str] = []
avisos: list[str] = []


def ver(nombre: str, ok: bool, detalle: str = "", conocido: str = "") -> None:
    """conocido: si falla, es un problema ya apuntado en CLAUDE.md (sale como AVISO, no como FALLO)."""
    tag = "OK   " if ok else ("AVISO" if conocido else "FALLO")
    print(f"{tag} {nombre}{f'  ({detalle})' if detalle else ''}{f'  → {conocido}' if not ok and conocido else ''}")
    if not ok:
        (avisos if conocido else fallos).append(nombre)


def paso(nombre: str, accion: str, objetivo: str = "", archivos: list[str] | None = None) -> str:
    t = time.time()
    out = chrome.run(accion, objetivo, archivos)
    print(f"\n── {nombre} [{time.time() - t:.1f} s]\n   " + out[:400].replace("\n", "\n   "))
    return out


def estado(tab: chrome.Tab) -> str:
    return cdp._js("document.getElementById('estado')?.textContent || ''", tab)


def ventana(tab: chrome.Tab) -> str:
    with cdp._browser() as b:
        return b.call("Browser.getWindowForTarget", {"targetId": tab[1]})["bounds"].get("windowState", "")


def delante() -> str:
    """El título de la ventana que está delante en Windows."""
    if sys.platform != "win32":
        return ""
    user32 = ctypes.WinDLL("user32")
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    user32.GetWindowTextW.argtypes = (ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int)
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(user32.GetForegroundWindow(), buf, 512)
    return buf.value


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(
    http.server.SimpleHTTPRequestHandler, directory=str(WEB)))
srv.RequestHandlerClass.log_message = lambda *a: None  # type: ignore[method-assign]
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_address[1]}"
print(f"Chrome: {cdp._exe()} · {'con ventana' if VENTANA else 'headless'} · carpeta temporal {TMP}")

try:
    chrome.new_request()
    out = paso("abrir (arranca su Chrome)", "abrir", f"{base}/index.html")
    ver("abrir", not out.startswith("Error"))
    tab = chrome._current()
    if VENTANA:
        ver("arranca minimizada", ventana(tab) == "minimized", ventana(tab))  # type: ignore[arg-type]

    paso("pulsar «Cambiar texto» (clic por JavaScript)", "pulsar", "Cambiar texto")
    ver("el clic por JavaScript cambia la página", estado(tab) == "cambiado por JS", estado(tab))  # type: ignore[arg-type]

    paso("pulsar «Solo de verdad» (la web solo acepta clics de verdad)", "pulsar", "Solo de verdad")
    ver("pulsar repite con clic de verdad si el de JavaScript no hace nada", estado(tab) == "pulsado de verdad",  # type: ignore[arg-type]
        estado(tab), conocido="problema conocido 1 del CLAUDE.md")  # type: ignore[arg-type]
    print("\n── clic de verdad directo (cdp._fallback_click)\n  ", cdp._fallback_click(tab, "Solo de verdad").strip())  # type: ignore[arg-type]
    ver("el clic de verdad llega a la página", estado(tab) == "pulsado de verdad", estado(tab))  # type: ignore[arg-type]

    paso("descargar «Apuntes tema 1»", "descargar", "Apuntes tema 1")
    ver("descarga sin preguntar dónde", (cdp.DOWNLOADS / "apuntes.pdf").exists(),
        ", ".join(p.name for p in cdp.DOWNLOADS.iterdir()) or "Descargas vacía")

    paso("pulsar un enlace", "pulsar", "Siguiente página")
    ver("el enlace lleva a la otra página", chrome._state(tab)[1].endswith("/pagina2.html"), chrome._state(tab)[1])  # type: ignore[arg-type]

    subidas = TMP / "subidas"
    subidas.mkdir()
    archivos = []
    for n in ("tema1.txt", "tema2.txt"):
        (subidas / n).write_text(f"prueba {n}", encoding="utf-8")
        archivos.append(str(subidas / n))
    paso("abrir la página de subir", "abrir", f"{base}/subir.html")
    out = paso("subir 2 archivos (sin selector)", "subir", "", archivos)
    lista = cdp._js("[...document.querySelectorAll('#lista li')].map(li => li.textContent).join(', ')", tab)  # type: ignore[arg-type]
    ver("la web recibe los 2 archivos", lista == "tema1.txt, tema2.txt", lista or out[:120])
    out = paso("pulsar un botón de subir (tiene que mandar a 'subir')", "pulsar", "Subir archivos")
    ver("pulsar no abre el selector y manda a 'subir'", "chrome 'subir'" in out)

    out = paso("abrir una página de login", "abrir", f"{base}/login/index.html")
    ver("detecta que pide contraseña", "pide iniciar sesión" in out)
    if VENTANA:
        time.sleep(1)
        ver("la ventana deja de estar minimizada", ventana(tab) == "normal", ventana(tab))  # type: ignore[arg-type]
        titulo = delante()
        ver("la ventana del login se pone delante de todo", titulo.startswith("Login"), titulo or "nada",
            conocido="Windows puede no dejar que una ventana en segundo plano se ponga delante: ver CLAUDE.md")

    out = paso("leer la pestaña activa", "leer", "activa")
    ver("leer", not out.startswith("Error"))

    with cdp._browser() as b:  # como si la persona cerrara la ventana de su Chrome
        b.call("Browser.close")
    time.sleep(2)
    ver("Chrome cerrado", not cdp._running())
    t = time.time()
    out = paso("abrir con su Chrome cerrado (tiene que volver a abrirlo)", "abrir", f"{base}/pagina2.html")
    ver("lo vuelve a abrir solo", not out.startswith("Error"), f"{time.time() - t:.1f} s")
finally:
    try:
        with cdp._browser() as b:
            b.call("Browser.close")
    except Exception:  # noqa: BLE001
        pass
    srv.shutdown()
    time.sleep(1.5)
    shutil.rmtree(TMP, ignore_errors=True)

print()
print("Todo bien." if not fallos else f"{len(fallos)} fallos: {', '.join(fallos)}")
if avisos:
    print(f"{len(avisos)} avisos de cosas ya conocidas: {', '.join(avisos)}")
sys.exit(1 if fallos else 0)

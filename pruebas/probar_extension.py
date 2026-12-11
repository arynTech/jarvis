"""La extensión de Jarvis (extension\\ + cdp_ext.py) contra la web de prueba local (pruebas\\web), en el Chrome de
siempre de la persona. No gasta Claude.

Antes: Chrome abierto con la extensión cargada (chrome://extensions → Modo desarrollador → Cargar descomprimida →
la carpeta extension\\) y Jarvis cerrado (usa el mismo puerto).

Lo que mira, además de que abrir, leer, pulsar y subir funcionen: que el ratón no se mueva, que la ventana de
delante no cambie y que la pestaña de Jarvis quede en segundo plano, en su grupo. No descarga nada (no toca
Descargas) y al acabar cierra solo las pestañas que ha abierto (las del grupo «Jarvis»).

    .venv\\Scripts\\python.exe pruebas\\probar_extension.py
"""
from __future__ import annotations

import ctypes
import functools
import http.server
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
os.environ["JARVIS_CHROME_EXT"] = "1"
from jarvis import cdp, cdp_ext, chrome  # noqa: E402

WEB = Path(__file__).resolve().parent / "web"
TMP = Path(tempfile.mkdtemp(prefix="jarvis-prueba-ext-"))
cdp_ext.ENABLED = True
cdp_ext.PERFILES = TMP / "perfiles_chrome.json"  # no existe: un rol por perfil conectado (no abre los de verdad)
fallos: list[str] = []
abiertas: list[str] = []


def ver(nombre: str, ok: bool, detalle: str = "") -> None:
    print(f"{'OK   ' if ok else 'FALLO'} {nombre}{f'  ({detalle})' if detalle else ''}")
    if not ok:
        fallos.append(nombre)


def paso(nombre: str, accion: str, objetivo: str = "", archivos: list[str] | None = None) -> str:
    t = time.time()
    out = chrome.run(accion, objetivo, archivos)
    print(f"\n── {nombre} [{time.time() - t:.1f} s]\n   " + out[:300].replace("\n", "\n   "))
    if (tab := chrome._holder().get(chrome.TAB_KEY)) and tab not in abiertas:
        abiertas.append(tab)
    return out


def estado(tab: chrome.Tab) -> str:
    return cdp._js("document.getElementById('estado')?.textContent || ''", tab)


class _Point(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def raton() -> tuple[int, int]:
    p = _Point()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def delante() -> int:
    ctypes.windll.user32.GetForegroundWindow.restype = ctypes.c_void_p
    return ctypes.windll.user32.GetForegroundWindow() or 0


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(
    http.server.SimpleHTTPRequestHandler, directory=str(WEB)))
srv.RequestHandlerClass.log_message = lambda *a: None  # type: ignore[method-assign]
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_address[1]}"

cdp_ext.start()
print(f"Esperando a la extensión en el puerto {cdp_ext.PORT} (hasta 40 s; Chrome la despierta cada 30 s)…")
for _ in range(200):
    if cdp_ext.connected():
        break
    time.sleep(0.2)
if not cdp_ext.connected():
    print("FALLO la extensión no se ha conectado. ¿Está Chrome abierto con la extensión cargada y Jarvis cerrado?")
    sys.exit(1)
print("Extensión conectada.")

try:
    raton0, delante0 = raton(), delante()
    activa0 = cdp_ext.active()
    chrome.new_request()
    out = paso("abrir", "abrir", f"{base}/index.html")
    ver("abrir", not out.startswith("Error"))
    tab = chrome._current()
    info = next((t for t in cdp_ext.tabs() if t["targetId"] == tab[1]), {})  # type: ignore[index]
    ver("la pestaña de Jarvis está en su grupo", bool(info.get("jarvis")))
    ver("y en segundo plano", info.get("active") is False)

    paso("pulsar «Cambiar texto» (clic por JavaScript)", "pulsar", "Cambiar texto")
    ver("el clic por JavaScript cambia la página", estado(tab) == "cambiado por JS", estado(tab))  # type: ignore[arg-type]

    paso("pulsar «Solo de verdad» (solo acepta clics de verdad)", "pulsar", "Solo de verdad")
    if estado(tab) != "pulsado de verdad":  # type: ignore[arg-type]
        print("   ", cdp._fallback_click(tab, "Solo de verdad").strip())  # type: ignore[arg-type]
    ver("el clic de verdad llega a la página (pestaña de fondo)", estado(tab) == "pulsado de verdad",  # type: ignore[arg-type]
        estado(tab))  # type: ignore[arg-type]

    paso("pulsar un enlace", "pulsar", "Siguiente página")
    ver("el enlace lleva a la otra página", chrome._state(tab)[1].endswith("/pagina2.html"), chrome._state(tab)[1])  # type: ignore[arg-type]

    archivos = []
    for n in ("tema1.txt", "tema2.txt"):
        (TMP / n).write_text(f"prueba {n}", encoding="utf-8")
        archivos.append(str(TMP / n))
    paso("abrir la página de subir", "abrir", f"{base}/subir.html")
    out = paso("subir 2 archivos (sin selector)", "subir", "", archivos)
    lista = cdp._js("[...document.querySelectorAll('#lista li')].map(li => li.textContent).join(', ')", tab)  # type: ignore[arg-type]
    ver("la web recibe los 2 archivos", lista == "tema1.txt, tema2.txt", lista or out[:160])

    ver("el ratón no se ha movido", raton() == raton0, f"{raton0} → {raton()}")
    ver("la ventana de delante es la misma", delante() == delante0)
    activa1 = cdp_ext.active()
    ver("la pestaña que ves no ha cambiado", (activa0 or {}).get("targetId") == (activa1 or {}).get("targetId"))

    out = paso("leer la pestaña que tienes delante", "leer", "activa")
    ver("leer 'activa'", not out.startswith("Error"), out[:80].replace("\n", " "))
finally:
    for tid in abiertas:
        cdp._close_tab(("cdp", tid))
    srv.shutdown()
    shutil.rmtree(TMP, ignore_errors=True)

print()
print("Todo bien." if not fallos else f"{len(fallos)} fallos: {', '.join(fallos)}")
sys.exit(1 if fallos else 0)

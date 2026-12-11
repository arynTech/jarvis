"""Varios perfiles de Chrome con la extensión de Jarvis a la vez (cdp_ext.py): que no se quiten la conexión y que
cada web vaya al perfil que toca. No gasta Claude ni toca ~/.jarvis/perfiles_chrome.json (usa uno temporal).

Antes: dos o más perfiles (o Chrome distintos) con la extensión cargada y Jarvis cerrado. Para probarlo sin tocar
los perfiles de la persona, se puede usar una copia de extension\\ con otro puerto en background.js y
JARVIS_CHROME_EXT_PORT con ese puerto.

    .venv\\Scripts\\python.exe pruebas\\probar_perfiles.py
"""
from __future__ import annotations

import functools
import http.server
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
os.environ["JARVIS_CHROME_EXT"] = "1"
from jarvis import cdp, cdp_ext, chrome  # noqa: E402

WEB = Path(__file__).resolve().parent / "web"
cdp_ext.ENABLED = True
cdp_ext.PERFILES = Path(tempfile.mkdtemp(prefix="jarvis-prueba-perfiles-")) / "perfiles_chrome.json"
fallos: list[str] = []
abiertas: set[str] = set()


def ver(nombre: str, ok: bool, detalle: str = "") -> None:
    print(f"{'OK   ' if ok else 'FALLO'} {nombre}{f'  ({detalle})' if detalle else ''}")
    if not ok:
        fallos.append(nombre)


def abrir(url: str, perfil: str = "") -> tuple[str, str]:
    chrome.new_request()
    token = cdp_ext.pedir(perfil)
    try:
        out = chrome.run("abrir", url)
    finally:
        cdp_ext.soltar(token)
    tid = chrome._holder().get(chrome.TAB_KEY) or ""
    abiertas.add(tid)
    print(f"\n── abrir {url}{f' (perfil {perfil})' if perfil else ''}\n   " + out[:160].replace("\n", "\n   "))
    return out, tid


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(
    http.server.SimpleHTTPRequestHandler, directory=str(WEB)))
srv.RequestHandlerClass.log_message = lambda *a: None  # type: ignore[method-assign]
threading.Thread(target=srv.serve_forever, daemon=True).start()
port = srv.server_address[1]

cdp_ext.start()
print(f"Esperando a 2 perfiles en el puerto {cdp_ext.PORT} (hasta 40 s)…")
for _ in range(200):
    if len(cdp_ext.conectados()) >= 2:
        break
    time.sleep(0.2)
keys = cdp_ext.conectados()
if len(keys) < 2:
    print(f"FALLO solo hay {len(keys)} perfiles conectados: {keys}")
    sys.exit(1)
a, b = keys[:2]
print(f"Conectados: {keys}")
cdp_ext.PERFILES.write_text(json.dumps({"por_defecto": "uno", "perfiles": {
    "uno": {"chrome": a, "para": "pruebas uno", "webs": ["localhost"]},
    "dos": {"chrome": b, "para": "pruebas dos", "webs": ["127.0.0.1"]}}}), encoding="utf-8")

try:
    out, t1 = abrir(f"http://localhost:{port}/index.html")
    ver("localhost va al perfil uno", cdp_ext.key_of(t1) == a and "«uno»" in out, t1)
    chrome.run("pulsar", "Cambiar texto")
    ver("pulsar en el perfil uno", cdp._js("document.getElementById('estado').textContent", ("cdp", t1)) ==
        "cambiado por JS")

    out, t2 = abrir(f"http://127.0.0.1:{port}/pagina2.html")
    ver("127.0.0.1 va al perfil dos", cdp_ext.key_of(t2) == b and "«dos»" in out, t2)

    out, t3 = abrir(f"http://127.0.0.1:{port}/index.html", perfil="uno")
    ver("si se pide un perfil, gana al de la regla", cdp_ext.key_of(t3) == a, t3)

    time.sleep(5)
    ver("los dos siguen conectados (no se quitan la conexión)", set(cdp_ext.conectados()) >= {a, b},
        str(cdp_ext.conectados()))
    todas = {t["targetId"] for t in cdp_ext.tabs()}
    ver("las pestañas están cada una en su perfil", {t1, t2, t3} <= todas)
    ver("leer 'activa' contesta", not chrome.run("leer", "activa").startswith("Error"))
finally:
    for tid in abiertas:
        if tid:
            cdp._close_tab(("cdp", tid))
    srv.shutdown()

print()
print("Todo bien." if not fallos else f"{len(fallos)} fallos: {', '.join(fallos)}")
sys.exit(1 if fallos else 0)

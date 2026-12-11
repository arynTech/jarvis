"""chrome 'escribir', 'tecla' y 'ver' (cdp.py), la elección de perfil por reglas y el arranque de un perfil con
ventana (cdp_ext.py). Con todo esto Jarvis hace una web entera en segundo plano, sin capturas ni clics de pantalla.
No gasta Claude ni toca ~/.jarvis/perfiles_chrome.json (usa uno temporal para lo de abrir).

Antes: un Chrome con la extensión de Jarvis conectado al puerto de JARVIS_CHROME_EXT_PORT y Jarvis cerrado (o, para
no tocar nada, un Chrome temporal con una copia de extension\\ con otro puerto en background.js).

    .venv\\Scripts\\python.exe pruebas\\probar_escribir.py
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
from unittest import mock

sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
os.environ["JARVIS_CHROME_EXT"] = "1"
from jarvis import cdp, cdp_ext, chrome, tools  # noqa: E402

WEB = Path(__file__).resolve().parent / "web"
REAL_CFG = cdp_ext.PERFILES
cdp_ext.ENABLED = True
fallos: list[str] = []
abiertas: set[str] = set()


def ver(nombre: str, ok: bool, detalle: str = "") -> None:
    print(f"{'OK   ' if ok else 'FALLO'} {nombre}{f'  ({detalle})' if detalle else ''}")
    if not ok:
        fallos.append(nombre)


def paso(accion: str, objetivo: str = "", texto: str | None = None) -> str | list:
    out = tools.chrome(accion, objetivo, texto=texto)
    if (tab := chrome._holder().get(chrome.TAB_KEY)):
        abiertas.add(tab)
    corto = out if isinstance(out, str) else f"[imagen] {out[1]['text']}"
    print(f"\n── {accion} {objetivo!r}{f' texto={texto!r}' if texto is not None else ''}\n   " +
          corto[:220].replace("\n", "\n   "))
    return out


def pagina(js: str) -> str:
    return cdp._js(js, ("cdp", chrome._holder().get(chrome.TAB_KEY)))


# ---------------------------------------------------------------- 1. reglas de perfiles (sin Chrome)
print("1. Perfiles por reglas (con un perfiles_chrome.json de ejemplo, temporal, sin abrir nada)")
cdp_ext.PERFILES = Path(tempfile.mkdtemp(prefix="jarvis-prueba-reglas-")) / "perfiles_chrome.json"
cdp_ext.PERFILES.write_text(json.dumps({"por_defecto": "personal", "perfiles": {
    "personal": {"chrome": "Default", "para": "lo mío: correo, compras, vídeos", "webs": []},
    "trabajo": {"chrome": "Profile 1", "para": "la empresa y sus redes", "webs": ["business.facebook.com", "linkedin.com"]},
    "clase": {"chrome": "Profile 2", "para": "la escuela", "webs": ["campus.example.edu"]}}}), encoding="utf-8")
for url, pedido, quiere in (
        ("https://business.facebook.com/latest/home", "", "trabajo"),
        ("https://www.linkedin.com/feed/", "", "trabajo"),
        ("https://aula.campus.example.edu/my/", "", "clase"),
        ("https://www.youtube.com/", "", "personal"),
        ("https://mail.google.com/mail/u/0/", "", "personal"),
        ("https://mail.google.com/mail/u/0/", "trabajo", "trabajo"),
        ("https://www.youtube.com/", "la empresa", "trabajo"),
        ("https://www.youtube.com/", "escuela", "clase")):
    token = cdp_ext.pedir(pedido)
    try:
        key, why = cdp_ext.elegir(url)
    finally:
        cdp_ext.soltar(token)
    ver(f"{url.split('/')[2]}{' pidiendo ' + pedido if pedido else ''} → {quiere}",
        cdp_ext.nombre(key) == quiere, f"{key}: {why}")
cdp_ext.PERFILES = REAL_CFG

# ---------------------------------------------------------------- 2. arrancar un perfil: con ventana
print("\n2. Con Chrome cerrado, el perfil se abre CON ventana (antes --no-startup-window: Chrome se cerraba solo)")
with mock.patch("subprocess.Popen") as popen, mock.patch.object(cdp_ext, "LAUNCH_WAIT", 0.1):
    real_dir = next((p.name for p in cdp_ext.USER_DATA.glob("Default")), None)
    if real_dir:
        cdp_ext._launch(real_dir)
        args = popen.call_args[0][0] if popen.call_args else []
        ver("lanza chrome con --profile-directory y about:blank", f"--profile-directory={real_dir}" in args and
            "about:blank" in args and "--no-startup-window" not in args, " ".join(args[1:]))
    else:
        print("   (este PC no tiene perfiles de Chrome: me lo salto)")

# ---------------------------------------------------------------- 3. reintento si Chrome suelta el depurador
print("\n3. «Detached while handling command» al navegar: se repite una vez")
calls: list[str] = []


def _falla_una(op: str, timeout: float = 20, key: str | None = None, **kw: object) -> dict:
    calls.append(str(kw.get("method")))
    if len(calls) == 1:
        raise RuntimeError("Detached while handling command.")
    return {"frameId": "x"}


with mock.patch.object(cdp_ext, "request", _falla_una), mock.patch.object(cdp_ext, "connected", lambda k=None: True):
    page = cdp_ext.Page("Default#1")
    ok = page.call("Page.navigate", {"url": "https://example.com"}) == {"frameId": "x"}
    page.close()
ver("Page.navigate se repite tras soltarse", ok and calls == ["Page.navigate", "Page.navigate"], str(calls))

# ---------------------------------------------------------------- 4. en una pestaña de verdad (extensión)
srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(
    http.server.SimpleHTTPRequestHandler, directory=str(WEB)))
srv.RequestHandlerClass.log_message = lambda *a: None  # type: ignore[method-assign]
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_address[1]}"

cdp_ext.PERFILES = Path(tempfile.mkdtemp(prefix="jarvis-prueba-escribir-")) / "perfiles_chrome.json"
cdp_ext.start()
print(f"\n4. En una pestaña de fondo: esperando a la extensión en el puerto {cdp_ext.PORT} (hasta 40 s)…")
for _ in range(200):
    if cdp_ext.conectados():
        break
    time.sleep(0.2)
if not cdp_ext.conectados():
    print("FALLO ninguna extensión conectada")
    sys.exit(1)
key = cdp_ext.conectados()[0]
cdp_ext.PERFILES.write_text(json.dumps({"por_defecto": "uno", "perfiles": {
    "uno": {"chrome": key, "para": "pruebas", "webs": []}}}), encoding="utf-8")

try:
    chrome.new_request()
    out = paso("abrir", f"{base}/escribir.html")
    ver("'abrir' lista los campos para escribir", "Campos para escribir" in out and "Título del vídeo" in out)
    ver("…sin la contraseña ni nada que no se pueda escribir", "password" not in out.split("Campos para")[-1])

    out = paso("escribir", "Título del vídeo", "Carta de temporada")
    ver("escribir sustituye el texto viejo de un campo", pagina("document.getElementById('titulo').value") ==
        "Carta de temporada", out)

    pie = "Le pidieron la carta nueva 🍽️\nEnvíaselo a quien escribe la carta\n#cocina #hosteleria"
    out = paso("escribir", "pie de foto", pie)
    espejo = pagina("document.getElementById('espejo').textContent")
    ver("escribir en un editor tipo Instagram (contenteditable que solo se fía de eventos de verdad)",
        cdp._same_text(espejo, pie) and "\n" in pagina("document.getElementById('pie').innerText"), repr(espejo[:80]))

    out = paso("escribir", "c3", "nota uno\nnota dos")
    ver("escribir por número c<n> (textarea, con saltos de línea)",
        pagina("document.getElementById('notas').value") == "nota uno\nnota dos", out)

    out = paso("escribir", "no existe", "x")
    ver("un campo que no está da error con la lista de campos", out.startswith("Error") and "c0" in out)

    paso("escribir", "Buscar", "pintxos")
    out = paso("tecla", "Enter")
    ver("Enter en un buscador no pide permiso y busca", "buscado: pintxos" in out)

    paso("escribir", "Título del vídeo", "otro")
    with mock.patch.object(tools, "ask_confirm", return_value=False) as ask:
        out = paso("tecla", "Enter")
    ver("Enter fuera de un buscador pide permiso", ask.called and "no lo ha permitido" in out)

    out = paso("tecla", "patata")
    ver("una tecla que no existe da error", out.startswith("Error"))

    shot = paso("ver")
    ok = isinstance(shot, list) and shot[0]["type"] == "image" and len(shot[0]["source"]["data"]) > 1000
    ver("'ver' devuelve una captura de su pestaña de fondo", ok)
    paso("ver", "abajo")
    ver("'ver' con 'abajo' baja la página", int(pagina("String(Math.round(scrollY))") or 0) > 100)
    seguidas = [tools.chrome("ver", d) for d in ("arriba", "abajo", "principio", "")]
    ver("'ver' 4 veces seguidas en la pestaña de fondo, sin quedarse colgado (antes, tras desplazar, 0 de 10)",
        all(isinstance(s, list) and s[0]["type"] == "image" for s in seguidas))
    final = tools.chrome("ver", "Final de la página")
    if isinstance(final, list) and len(sys.argv) > 1:  # para mirarla: probar_escribir.py <ruta.jpg>
        import base64
        Path(sys.argv[1]).write_bytes(base64.b64decode(final[0]["source"]["data"]))

    out = paso("abrir", f"{base}/login/index.html")
    ver("en una página de iniciar sesión, la nota dice que pregunte en qué perfil", "otro perfil" in out, out[-160:])
    out = paso("escribir", "correo", "alguien@example.com")
    ver("…y escribir ahí está prohibido (lo hace la persona)", out.startswith("Error") and "iniciar sesión" in out)
finally:
    for tid in abiertas:
        if tid:
            cdp._close_tab(("cdp", tid))
    srv.shutdown()

print()
print("Todo bien." if not fallos else f"{len(fallos)} fallos: {', '.join(fallos)}")
sys.exit(1 if fallos else 0)

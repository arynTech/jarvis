"""Un solo grupo «Jarvis» por ventana (extension\\background.js, putInGroup). No gasta Claude ni toca el Chrome de la
persona: abre un Chrome temporal (sin ventana, perfil en una carpeta temporal) con una copia de la extensión que
habla por el puerto 47394, así que se puede pasar con Jarvis abierto.

Mira que las pestañas de Jarvis acaban en un único grupo por ventana:
- abriendo de una en una y varias a la vez;
- si ya había varios grupos «Jarvis» (de antes del arreglo), los junta en uno;
- en otra ventana, su propio grupo (no se mezclan ventanas);
- después de dormirse el service worker de la extensión y después de reiniciar Chrome.

    .venv\\Scripts\\python.exe pruebas\\probar_grupos.py
    .venv\\Scripts\\python.exe pruebas\\probar_grupos.py --ext respaldo-antes-grupos\\extension   (la de antes)
"""
from __future__ import annotations

import argparse
import itertools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
PORT = 47394
os.environ["JARVIS_CHROME_EXT"] = "1"
os.environ["JARVIS_CHROME_EXT_PORT"] = str(PORT)
from websockets.sync.client import connect  # noqa: E402

from jarvis import cdp_ext  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
ap = argparse.ArgumentParser()
ap.add_argument("--ext", default=str(ROOT / "extension"), help="carpeta de la extensión a probar")
args = ap.parse_args()

CHROME = next((p for p in (Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
                           Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe")) if p.exists()), None)
if CHROME is None:
    print("FALLO no encuentro chrome.exe")
    sys.exit(1)

TMP = Path(tempfile.mkdtemp(prefix="jarvis-prueba-grupos-"))
EXT = TMP / "ext"
shutil.copytree(Path(args.ext), EXT)
for extra in ("icon.png", "LEEME.txt"):  # la copia de seguridad solo tiene los archivos cambiados
    if not (EXT / extra).exists() and (ROOT / "extension" / extra).exists():
        shutil.copy(ROOT / "extension" / extra, EXT / extra)
bg = EXT / "background.js"
bg.write_text(bg.read_text(encoding="utf-8").replace("127.0.0.1:47391", f"127.0.0.1:{PORT}"), encoding="utf-8")
PROFILE = TMP / "perfil"
fallos: list[str] = []


def ver(nombre: str, ok: bool, detalle: str = "") -> None:
    print(f"{'OK   ' if ok else 'FALLO'} {nombre}{f'  ({detalle})' if detalle else ''}")
    if not ok:
        fallos.append(nombre)


class Chrome:
    """Un Chrome temporal sin ventana, manejado por DevTools (solo para la prueba)."""

    def __init__(self) -> None:
        (PROFILE / "DevToolsActivePort").unlink(missing_ok=True)
        self.proc = subprocess.Popen([str(CHROME), f"--user-data-dir={PROFILE}", "--headless=new",
                                      "--remote-debugging-port=0", "--enable-unsafe-extension-debugging",
                                      "--no-first-run", "--no-default-browser-check", "--restore-last-session",
                                      "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(150):
            f = PROFILE / "DevToolsActivePort"
            if f.exists() and len(lines := f.read_text().split()) >= 2:
                break
            time.sleep(0.2)
        else:
            raise RuntimeError("Chrome no abre DevTools")
        self.ws = connect(f"ws://127.0.0.1:{lines[0]}{lines[1]}", max_size=None).__enter__()
        self.ids = itertools.count(1)
        self.ext_id = self.call("Extensions.loadUnpacked", {"path": str(EXT)})["id"]

    def call(self, method: str, params: dict[str, Any] | None = None, session: str | None = None,
             timeout: float = 20) -> dict[str, Any]:
        mid = next(self.ids)
        msg: dict[str, Any] = {"id": mid, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        self.ws.send(json.dumps(msg))
        end = time.time() + timeout
        while time.time() < end:
            r = json.loads(self.ws.recv(timeout=max(0.1, end - time.time())))
            if r.get("id") == mid:
                if "error" in r:
                    raise RuntimeError(f"{method}: {r['error']}")
                return r.get("result", {})
        raise TimeoutError(method)

    def sw(self, code: str) -> Any:
        """Ejecuta JavaScript en el service worker de la extensión (con chrome.tabs, chrome.tabGroups…)."""
        for _ in range(50):
            tgt = next((t for t in self.call("Target.getTargets")["targetInfos"] if t["type"] == "service_worker"
                        and t["url"].startswith(f"chrome-extension://{self.ext_id}/")), None)
            if tgt:
                break
            time.sleep(0.2)
        else:
            raise RuntimeError("no encuentro el service worker de la extensión")
        sid = self.call("Target.attachToTarget", {"targetId": tgt["targetId"], "flatten": True})["sessionId"]
        try:
            r = self.call("Runtime.evaluate", {"expression": code, "awaitPromise": True, "returnByValue": True},
                          session=sid)
            if "exceptionDetails" in r:
                raise RuntimeError(json.dumps(r["exceptionDetails"])[:300])
            return r["result"].get("value")
        finally:
            try:
                self.call("Target.detachFromTarget", {"sessionId": sid}, timeout=3)
            except Exception:  # noqa: BLE001 (el worker puede haberse ido)
                pass

    def dormir(self) -> None:
        """Para el service worker de la extensión, como cuando Chrome lo duerme: la alarma lo despierta."""
        for t in self.call("Target.getTargets")["targetInfos"]:
            if t["type"] == "service_worker" and t["url"].startswith(f"chrome-extension://{self.ext_id}/"):
                self.call("Target.closeTarget", {"targetId": t["targetId"]})

    def close(self) -> None:
        try:
            self.call("Browser.close", timeout=5)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()


GRUPOS_JS = """(async () => {
  const out = [];
  for (const g of await chrome.tabGroups.query({title: 'Jarvis'}))
    out.push({id: g.id, ventana: g.windowId, pestanas: (await chrome.tabs.query({groupId: g.id})).length});
  return out;
})()"""


def grupos(c: Chrome) -> list[dict[str, Any]]:
    return c.sw(GRUPOS_JS)


def por_ventana(gs: list[dict[str, Any]]) -> dict[int, int]:
    cuenta: dict[int, int] = {}
    for g in gs:
        cuenta[g["ventana"]] = cuenta.get(g["ventana"], 0) + 1
    return cuenta


def esperar_conexion() -> str:
    for _ in range(600):  # hasta 60 s: dormida, la alarma la despierta cada 30 s
        if cdp_ext.conectados():
            return cdp_ext.conectados()[0]
        time.sleep(0.1)
    raise RuntimeError("la extension no se conecta")


def crear(n: int, a_la_vez: bool) -> list[str]:
    errores: list[str] = []

    def uno() -> None:
        try:
            cdp_ext.request("create", url="about:blank")
        except Exception as e:  # noqa: BLE001
            errores.append(str(e))

    if a_la_vez:
        hilos = [threading.Thread(target=uno) for _ in range(n)]
        for h in hilos:
            h.start()
        for h in hilos:
            h.join()
    else:
        for _ in range(n):
            uno()
    return errores


def esperar_desconexion() -> None:
    for _ in range(100):
        if not cdp_ext.conectados():
            return
        time.sleep(0.1)


cdp_ext.start()
print(f"Extensión: {args.ext}\nChrome temporal en {PROFILE}, puerto {PORT}")
c = Chrome()
try:
    esperar_conexion()

    err = crear(8, a_la_vez=True)
    gs = grupos(c)
    ver("sin grupo, 8 a la vez: 1 grupo", not err and len(gs) == 1 and gs[0]["pestanas"] == 8,
        f"{len(gs)} grupos: {gs} {err}")

    err = crear(3, a_la_vez=False)
    gs = grupos(c)
    ver("de una en una: siguen en 1 grupo", not err and len(gs) == 1 and sum(g["pestanas"] for g in gs) == 11,
        f"{gs} {err}")

    # Restos de antes: dos grupos «Jarvis» más en la misma ventana, hechos a mano (como los que dejaba el fallo)
    c.sw("""(async () => {
      const [w] = await chrome.windows.getAll({windowTypes: ['normal']});
      for (let i = 0; i < 2; i++) {
        const t = await chrome.tabs.create({windowId: w.id, url: 'about:blank', active: false});
        const g = await chrome.tabs.group({tabIds: [t.id], createProperties: {windowId: w.id}});
        await chrome.tabGroups.update(g, {title: 'Jarvis', color: 'blue', collapsed: true});
      }
    })()""")
    antes = len(grupos(c))
    err = crear(1, a_la_vez=False)
    gs = grupos(c)
    ver("con 3 grupos de antes, al abrir otra quedan juntos en 1", antes == 3 and len(gs) == 1
        and gs[0]["pestanas"] == 14, f"antes {antes}, ahora {gs} {err}")

    # Otra ventana con su grupo «Jarvis»: no se mezcla con el de la primera
    c.sw("""(async () => {
      const w = await chrome.windows.create({url: 'about:blank', focused: false});
      const g = await chrome.tabs.group({tabIds: [w.tabs[0].id], createProperties: {windowId: w.id}});
      await chrome.tabGroups.update(g, {title: 'Jarvis'});
    })()""")
    crear(1, a_la_vez=False)
    gs = grupos(c)
    ver("dos ventanas: un grupo en cada una", len(gs) == 2 and set(por_ventana(gs).values()) == {1}, str(gs))

    # El service worker se duerme y vuelve: no recuerda nada en memoria
    c.dormir()
    esperar_desconexion()
    esperar_conexion()
    time.sleep(1)
    err = crear(4, a_la_vez=True)
    gs = grupos(c)
    ver("tras dormirse la extensión: 4 a la vez, sigue un grupo por ventana",
        not err and set(por_ventana(gs).values()) == {1} and len(gs) == 2, f"{gs} {err}")

    # Restos de antes y la extensión se conecta: los junta sin esperar a abrir nada
    c.sw("""(async () => {
      const ws = await chrome.windows.getAll({windowTypes: ['normal']});
      const t = await chrome.tabs.create({windowId: ws[0].id, url: 'about:blank', active: false});
      const g = await chrome.tabs.group({tabIds: [t.id], createProperties: {windowId: ws[0].id}});
      await chrome.tabGroups.update(g, {title: 'Jarvis'});
    })()""")
    antes = len(grupos(c))
    c.dormir()
    esperar_desconexion()
    esperar_conexion()
    time.sleep(2)
    gs = grupos(c)
    ver("al conectarse junta los grupos repetidos (sin abrir nada)", antes == 3 and len(gs) == 2
        and set(por_ventana(gs).values()) == {1}, f"antes {antes}, ahora {gs}")

    # Chrome se reinicia: si restaura los grupos, se reutilizan
    total_antes = sum(g["pestanas"] for g in gs)
    c.close()
    esperar_desconexion()
    c = Chrome()
    esperar_conexion()
    time.sleep(2)
    restaurados = grupos(c)
    err = crear(3, a_la_vez=True)
    gs = grupos(c)
    detalle = f"restaurados {len(restaurados)} grupos ({sum(g['pestanas'] for g in restaurados)} de " \
              f"{total_antes} pestañas), ahora {gs} {err}"
    ver("tras reiniciar Chrome: un grupo por ventana", not err and bool(gs)
        and set(por_ventana(gs).values()) == {1}, detalle)
    if not restaurados:
        print("     (este Chrome sin ventana no ha restaurado las pestañas: el reinicio solo prueba que crea uno)")
finally:
    c.close()
    shutil.rmtree(TMP, ignore_errors=True)

print()
print("Todo bien." if not fallos else f"{len(fallos)} fallos: {', '.join(fallos)}")
sys.exit(1 if fallos else 0)

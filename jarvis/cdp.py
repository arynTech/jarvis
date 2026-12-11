"""Chrome en Windows: lo mismo que chrome.py hace en el Mac con AppleScript, con el protocolo de DevTools de Chrome.

Chrome no deja controlar por DevTools el perfil de siempre del usuario (desde la versión 136), así que Jarvis abre
SU Chrome: una ventana aparte, minimizada, con su propio perfil en ~/.jarvis/chrome. Las sesiones que se inician ahí
(Google, su correo…) se quedan guardadas. Cuando una web pide el correo o la contraseña, esa ventana se pone delante
para que la persona entre con su cuenta: Jarvis nunca escribe contraseñas.
Comparado con el Mac, los clics «de verdad» van directos a la página (sin mover el ratón ni traer nada delante) y
para subir archivos Chrome se los da a la web sin abrir el selector de archivos.
En Windows chrome.py cambia sus funciones que hablan con Chrome por las de aquí (OVERRIDES); leer, pulsar, descargar
y el historial siguen siendo los suyos.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from . import cdp_ext
from .config import DATA_DIR, user_folder

PROFILE = DATA_DIR / "chrome"  # el perfil del Chrome de Jarvis
CHROME_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Google" / "Chrome" / "User Data"  # el suyo
DOWNLOADS = user_folder("Downloads")  # la de verdad, aunque esté en OneDrive o en otro disco
FLAGS = ["--no-first-run", "--no-default-browser-check", "--remote-debugging-port=0",
         # Minimizada, Chrome iría a cámara lenta (temporizadores y pestañas en reposo) y las webs no acabarían de cargar
         "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
         "--disable-backgrounding-occluded-windows",
         "--disable-features=IntensiveWakeUpThrottling,CalculateNativeWinOcclusion"]
Tab = tuple[str, str]  # ("cdp", id de la pestaña): una tupla, como en el Mac, para que chrome.py la trate igual
# Lo que chrome.py toma de aquí en Windows
OVERRIDES = ("CHROME_DIR", "DOWNLOADS", "_running", "_front", "_give_back_focus", "_ensure_window", "_new_tab",
             "_locate", "_active", "_js", "_state", "_set_url", "_go", "_show", "_to_front", "_real_click",
             "_upload_click", "_fallback_click", "_close_tab", "_history_files", "subir")
_BLANK = ("about:blank", "chrome://newtab/", "chrome://new-tab-page/", "edge://newtab/")

# Dónde está (en la página) el elemento marcado, para un clic directo; hit: nada lo tapa
_POINT = """((mark) => {
  const el = document.querySelector('[data-jarvis-pick="' + mark + '"]');
  if (!el) return '';
  el.scrollIntoView({block: 'center', inline: 'center'});
  const r = el.getBoundingClientRect();
  const x = r.left + r.width / 2, y = r.top + r.height / 2;
  const top = document.elementFromPoint(x, y);
  return JSON.stringify({x, y, hit: !!top && (top === el || el.contains(top))});
})(%s)"""
# ¿La página pide el correo, la contraseña o un código? (eso lo tiene que escribir la persona)
_CREDENTIALS = """(() => [...document.querySelectorAll('input[type=password], input[type=email], input[name=loginfmt], ' +
  'input[autocomplete=username], input[autocomplete=one-time-code]')]
  .some(el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; }))()"""
_LOGIN = re.compile(r"/login\b|/signin|/sso/|/auth/|login\.microsoftonline|login\.live\.com|accounts\.google\.", re.I)
LOGIN_NOTE = ("\n(Esta web pide iniciar sesión con correo o contraseña. En Windows trabajas en un Chrome propio de "
              "Jarvis, aparte del suyo, y ahí aún no ha entrado: he puesto esa ventana delante. Pídele en una frase que "
              "inicie sesión en ella (basta una vez: se queda guardada) y que te avise; tú no escribas contraseñas.)")
LOGIN_NOTE_EXT = ("\n(Esta web pide iniciar sesión con correo o contraseña. Trabajas en el Chrome de siempre del usuario "
                  "(extensión de Jarvis) y ahí aún no ha entrado en esta web: le he puesto delante esa pestaña. No "
                  "pruebes otros perfiles por tu cuenta ni escribas contraseñas: pregúntale en una frase si entra él "
                  "aquí o si esa cuenta está en otro perfil (trabajo, clase o personal), y espera a que te conteste.)")
# Una contraseña a la vista es una página de entrar aunque la dirección no lo diga (Instagram, TikTok…)
_PASSWORD = """(() => [...document.querySelectorAll('input[type=password]')]
  .some(el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; }))()"""


def _ext() -> bool:
    """¿Va por la extensión de Jarvis (el Chrome de la persona)? Si no está activada o conectada, su Chrome propio."""
    return cdp_ext.ready()


def _up() -> bool:
    return _ext() or bool(_port())


# ---------------------------------------------------------------- conexión
class _Conn:
    """Una conexión de DevTools (al navegador o a una pestaña): llamadas con su respuesta y los eventos que llegan."""

    def __init__(self, path: str) -> None:
        from websockets.sync.client import connect
        if not (port := _port()):
            raise RuntimeError("el Chrome de Jarvis no está abierto")
        try:  # proxy=None: sin él usaría el proxy del sistema también para 127.0.0.1
            self.ws = connect(f"ws://127.0.0.1:{port}{path}", proxy=None, compression=None, max_size=None,
                              open_timeout=5, ping_interval=None, close_timeout=1)
        except Exception as e:  # noqa: BLE001  (la pestaña ya no existe, Chrome se está cerrando…)
            raise RuntimeError(f"no puedo conectar con Chrome ({e})") from e
        self.n = 0
        self.events: list[dict[str, Any]] = []

    def __enter__(self) -> _Conn:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.ws.close()

    def _recv(self, end: float) -> dict[str, Any] | None:
        from websockets.exceptions import ConnectionClosed
        if (left := end - time.time()) <= 0:
            return None
        try:
            return json.loads(self.ws.recv(timeout=left))
        except TimeoutError:
            return None
        except ConnectionClosed as e:
            raise RuntimeError("Chrome ha cerrado la conexión (¿se ha cerrado la pestaña?)") from e

    def call(self, method: str, params: dict[str, Any] | None = None, timeout: float = 20) -> dict[str, Any]:
        self.n += 1
        self.ws.send(json.dumps({"id": self.n, "method": method, "params": params or {}}))
        end = time.time() + timeout
        while True:
            if (msg := self._recv(end)) is None:
                raise RuntimeError(f"Chrome no contesta ({method})")
            if msg.get("id") == self.n:
                if "error" in msg:
                    raise RuntimeError(msg["error"].get("message") or str(msg["error"]))
                return msg.get("result", {})
            if "method" in msg:
                self.events.append(msg)

    def event(self, name: str, timeout: float) -> dict[str, Any] | None:
        """Espera a ese evento (o lo coge si ya ha llegado); None si no llega a tiempo."""
        end = time.time() + timeout
        while True:
            for i, e in enumerate(self.events):
                if e["method"] == name:
                    return self.events.pop(i).get("params", {})
            if (msg := self._recv(end)) is None:
                return None
            if "method" in msg:
                self.events.append(msg)

    def eval(self, code: str, timeout: float = 20) -> str:
        """Como execute javascript de AppleScript: el resultado en texto ('' si no devuelve nada). userGesture: para
        la web es como si lo hubiera hecho la persona (un clic así abre menús, ventanas y el selector de archivos)."""
        r = self.call("Runtime.evaluate", {"expression": code, "returnByValue": True, "userGesture": True},
                      timeout=timeout)
        if d := r.get("exceptionDetails"):
            raise RuntimeError((d.get("exception") or {}).get("description") or d.get("text") or "error de JavaScript")
        v = r.get("result", {}).get("value")
        return "" if v is None else v if isinstance(v, str) else json.dumps(v)


def _port() -> int | None:
    """El puerto de DevTools del Chrome de Jarvis si está abierto (Chrome lo apunta en DevToolsActivePort)."""
    try:
        port = int((PROFILE / "DevToolsActivePort").read_text().split()[0])
        socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
        return port
    except (OSError, ValueError, IndexError):
        return None


def _browser() -> _Conn:
    if _ext():
        return cdp_ext.Browser()  # type: ignore[return-value]
    try:
        path = (PROFILE / "DevToolsActivePort").read_text().split()[1]
    except (OSError, IndexError) as e:
        raise RuntimeError("el Chrome de Jarvis no está abierto") from e
    return _Conn(path)


def _page(tab: Tab) -> _Conn:
    if _ext():
        return cdp_ext.Page(tab[1])  # type: ignore[return-value]
    return _Conn(f"/devtools/page/{tab[1]}")


def _pages(b: _Conn) -> list[dict[str, Any]]:
    return [t for t in b.call("Target.getTargets")["targetInfos"]
            if t.get("type") == "page" and not t.get("url", "").startswith(("devtools:", "chrome-extension:"))]


# ---------------------------------------------------------------- arrancar su Chrome
def _exe() -> str | None:
    if sys.platform == "darwin":  # solo para probarlo desde el Mac
        mac = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        return mac if Path(mac).exists() else None
    found: list[Path] = []
    for var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        if base := os.environ.get(var):
            found.append(Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe")
    with contextlib.suppress(ImportError):
        import winreg
        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            with contextlib.suppress(OSError):
                found.append(Path(winreg.QueryValue(root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe")))
    for var in ("PROGRAMFILES(X86)", "PROGRAMFILES"):  # sin Chrome, Edge (también es Chromium y viene con Windows)
        if base := os.environ.get(var):
            found.append(Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe")
    return next((str(p) for p in found if p.is_file()), None)


def _seed() -> None:
    """Ajustes del perfil nuevo: descargas a Descargas sin preguntar dónde (también varias seguidas)
    y sin la bienvenida de Chrome."""
    prefs = PROFILE / "Default" / "Preferences"
    if prefs.exists():
        return
    prefs.parent.mkdir(parents=True, exist_ok=True)
    prefs.write_text(json.dumps({
        "download": {"default_directory": str(DOWNLOADS), "prompt_for_download": False, "directory_upgrade": True},
        "profile": {"default_content_setting_values": {"automatic_downloads": 1}, "exit_type": "Normal"},
        "browser": {"has_seen_welcome_page": True}}), encoding="utf-8")


def _start() -> str | None:
    """Abre el Chrome de Jarvis minimizado, sin quitarle la ventana a nadie. None si va bien; si no, el error."""
    if _ext() or _port():  # con la extensión, el Chrome de la persona ya está abierto
        return None
    if cdp_ext.ENABLED and not cdp_ext.propio_pedido():  # el Chrome aparte (sin perfil), solo si lo pide el usuario
        return ("Error: no he podido abrir su Chrome con ninguno de sus perfiles (trabajo, clase, personal) y el "
                "Chrome aparte de Jarvis solo se abre si el usuario lo pide. Díselo en una frase; si quiere ese Chrome "
                "aparte, repite con perfil='jarvis'.")
    if not (exe := _exe()):
        return "Error: no encuentro Google Chrome en este PC (ni Microsoft Edge)."
    _seed()
    (PROFILE / "DevToolsActivePort").unlink(missing_ok=True)
    kw: dict[str, Any] = {}
    if sys.platform == "win32":
        si = subprocess.STARTUPINFO()  # type: ignore[attr-defined]
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW  # type: ignore[attr-defined]
        si.wShowWindow = 7  # SW_SHOWMINNOACTIVE: minimizada y sin ponerse delante
        kw = {"startupinfo": si,
              "creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}  # type: ignore[attr-defined]
    subprocess.Popen([exe, f"--user-data-dir={PROFILE}", *FLAGS, "about:blank"], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
    for _ in range(100):
        if _port():
            break
        time.sleep(0.2)
    else:
        return "Error: Chrome no ha arrancado (o no deja controlarlo)."
    with contextlib.suppress(Exception), _browser() as b:  # por si no ha hecho caso a lo de minimizada
        for t in _pages(b)[:1]:
            w = b.call("Browser.getWindowForTarget", {"targetId": t["targetId"]})["windowId"]
            b.call("Browser.setWindowBounds", {"windowId": w, "bounds": {"windowState": "minimized"}})
    return None


# ---------------------------------------------------------------- lo que en el Mac es AppleScript
def _running() -> bool:
    if not _up():
        return False
    with contextlib.suppress(Exception), _browser() as b:
        return bool(_pages(b))
    return False


def _front() -> tuple[str, int]:
    return "", 0  # su Chrome va aparte del de la persona: nunca le cambia lo que está viendo


def _give_back_focus(prev: tuple[str, int]) -> None:
    return None


def _ensure_window(prev: tuple[str, int]) -> str | None:
    return _start()


def _new_tab(behind: bool) -> Tab | None:
    """Una pestaña para trabajar: la vacía con la que arranca su Chrome o una nueva."""
    from . import chrome
    mine = chrome._holder().get(chrome.TAB_KEY)
    try:
        if _ext():  # en el Chrome de la persona, nunca su pestaña vacía: una nueva en el grupo de Jarvis del perfil
            return "cdp", cdp_ext.nueva(mine)
        with _browser() as b:
            for t in _pages(b):
                if t.get("url") in _BLANK and t["targetId"] != mine:
                    return "cdp", t["targetId"]
            return "cdp", b.call("Target.createTarget", {"url": "about:blank"})["targetId"]
    except RuntimeError:
        return None


def _locate(tid: str | None) -> Tab | None:
    if not tid or not _up():
        return None
    with contextlib.suppress(Exception), _browser() as b:
        return ("cdp", tid) if any(t["targetId"] == tid for t in _pages(b)) else None
    return None


def _active() -> Tab | None:
    """La pestaña a la vista del Chrome de Jarvis (con la ventana minimizada, la primera). Con la extensión, la que
    tiene delante la persona en su Chrome."""
    if _ext():
        with contextlib.suppress(RuntimeError):
            if t := cdp_ext.active():
                return "cdp", t["targetId"]
        return None
    if not _port():
        return None
    try:
        with _browser() as b:
            pages = _pages(b)
    except RuntimeError:
        return None
    for t in pages:
        with contextlib.suppress(Exception):
            if _js("document.visibilityState", ("cdp", t["targetId"]), timeout=3) == "visible":
                return "cdp", t["targetId"]
    return ("cdp", pages[0]["targetId"]) if pages else None


def _js(code: str, tab: Tab, timeout: int = 20) -> str:
    with _page(tab) as c:
        return c.eval(code, timeout=timeout)


def _url(tab: Tab) -> str:
    with contextlib.suppress(Exception), _browser() as b:
        return next((t.get("url", "") for t in _pages(b) if t["targetId"] == tab[1]), "")
    return ""


def _state(tab: Tab) -> tuple[bool, str]:
    """(cargando, URL) de esa pestaña."""
    try:
        ready, _, url = _js("document.readyState + '|' + location.href", tab, timeout=5).partition("|")
    except RuntimeError:  # a mitad de cambiar de página no contesta: sigue cargando
        return True, _url(tab)
    return ready != "complete", url


def _go(tab: Tab, url: str, prev: tuple[str, int], fresh: bool = False) -> str | None:
    try:
        with _page(tab) as c:
            err = c.call("Page.navigate", {"url": url}, timeout=30).get("errorText", "")
    except RuntimeError as e:
        return f"Error: no he podido abrir la dirección en Chrome ({e})."
    if err and err != "net::ERR_ABORTED":  # ERR_ABORTED: era una descarga (se baja igual)
        return f"Error: no he podido abrir {url} ({err})."
    return None


def _set_url(tab: Tab, url: str, prev: tuple[str, int]) -> str | None:
    return _go(tab, url, prev)


def _show(tab: Tab, prev: tuple[str, int]) -> str:
    """Si la página pide el correo o la contraseña, la ventana se pone delante para que entre la persona."""
    url = _state(tab)[1]
    try:
        if _LOGIN.search(url):
            asks = _js(_CREDENTIALS, tab, timeout=5) == "true"
        else:  # con la extensión, también si hay una contraseña a la vista en cualquier página
            asks = cdp_ext.ENABLED and _js(_PASSWORD, tab, timeout=5) == "true"
    except RuntimeError:
        asks = False
    if not asks:
        return ""
    _to_front(tab)
    if _ext():
        key = cdp_ext.key_of(tab[1]) or ""
        return LOGIN_NOTE_EXT.replace("le he puesto delante", f"está en su perfil «{cdp_ext.nombre(key)}»; le he "
                                      "puesto delante")
    return LOGIN_NOTE


def _to_front(tab: Tab) -> bool:
    """La ventana del Chrome de Jarvis delante (sin minimizar) con esa pestaña a la vista."""
    if _ext():  # en el Chrome de la persona: su ventana delante con la pestaña de Jarvis (solo para iniciar sesión)
        try:
            key, num = cdp_ext.split(tab[1])
            cdp_ext.request("front", key=key, tab=num)
            return True
        except RuntimeError:
            return False
    try:
        with _browser() as b:
            w = b.call("Browser.getWindowForTarget", {"targetId": tab[1]})["windowId"]
            b.call("Browser.setWindowBounds", {"windowId": w, "bounds": {"windowState": "normal"}})
            b.call("Target.activateTarget", {"targetId": tab[1]})
        return True
    except RuntimeError:
        return False


def _close_tab(tab: Tab) -> None:
    """Cierra una pestaña que ya no sirve (si es la única, la deja en blanco: cerrarla cerraría su Chrome)."""
    if _ext():  # en el Chrome de la persona solo se cierran las del grupo de Jarvis (la extensión lo comprueba)
        with contextlib.suppress(Exception):
            key, num = cdp_ext.split(tab[1])
            cdp_ext.request("close", key=key, tab=num)
        return
    with contextlib.suppress(Exception), _browser() as b:
        if len(_pages(b)) > 1:
            b.call("Target.closeTarget", {"targetId": tab[1]})
        else:
            _go(tab, "about:blank", ("", 0))


def envolver(g: dict[str, Any]) -> None:
    """Con la extensión y varios perfiles de Chrome: antes de 'abrir' se elige en qué perfil
    va esa web (cdp_ext.elegir). Si la pestaña de esta petición es de otro perfil, se abre una nueva. g: los globales
    de chrome.py (se llama desde chrome._use_cdp). También: 'leer' (y todo lo que devuelve la página) añade los
    campos donde se puede escribir, para chrome 'escribir'."""
    read = g["_read"]
    if not getattr(read, "_campos", False):
        def _read(tab: Tab) -> str:
            out = read(tab)
            return out if out.startswith("Error") else out + campos(tab)

        _read._campos = True  # type: ignore[attr-defined]
        g["_read"] = _read
    base = g["abrir"]
    if getattr(base, "_perfiles", False):
        return

    def abrir(url: str) -> str:
        if not cdp_ext.ENABLED or cdp_ext.propio_pedido():
            return base(url)
        # primero el perfil (por la web): si Chrome está cerrado, se abre ESE perfil, no el de por defecto
        key, why = cdp_ext.elegir(url.strip())
        if not cdp_ext.connected(key) and not cdp_ext._launch(key):
            return (f"Error: esta web va en el perfil «{cdp_ext.nombre(key)}» de Chrome ({why}), pero ese perfil no "
                    "está abierto y no he podido abrirlo. Pídele que abra Chrome con ese perfil, o elige otro con "
                    "`perfil`.")
        h = g["_holder"]()
        if cdp_ext.key_of(h.get(g["TAB_KEY"])) != key:
            h[g["REQ_KEY"]] = None  # su pestaña es de otro perfil: otra nueva en este
        out = base(url)
        return out if out.startswith("Error") else f"(Perfil de Chrome: «{cdp_ext.nombre(key)}», porque {why}.)\n{out}"

    abrir._perfiles = True  # type: ignore[attr-defined]
    abrir.__doc__ = base.__doc__
    g["abrir"] = abrir


def _history_files() -> list[Path]:
    """El historial de su Chrome de siempre (todos los perfiles) y el del Chrome de Jarvis."""
    return [*CHROME_DIR.glob("*/History"), *PROFILE.glob("*/History")]


# ---------------------------------------------------------------- clics y subidas
def _awake(c: _Conn) -> None:
    """Que la página se crea a la vista y con el foco aunque sea una pestaña de fondo. Sin esto, en el Chrome de la
    persona (con ventana) los clics de verdad no llegaban a una pestaña oculta: 0 de 2, y 2 de 2 con esto
    (22/11/2026). Por eso fallaban «Upload image» o «Add Video» de Meta, que solo abren el selector con un clic de
    verdad. Dura mientras la extensión sigue enganchada a la pestaña (la suelta a los 20 s sin órdenes)."""
    with contextlib.suppress(RuntimeError):
        c.call("Emulation.setFocusEmulationEnabled", {"enabled": True})


def _click(c: _Conn, x: float, y: float) -> None:
    c.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y, "button": "none"})
    for kind in ("mousePressed", "mouseReleased"):
        c.call("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": "left", "clickCount": 1})


def _real_click(tab: Tab, mark: str, c: _Conn | None = None) -> str | None:
    """Clic de verdad en el elemento marcado, enviado directo a la página: ni mueve el ratón ni trae Chrome delante.
    None si lo ha pulsado; si no, el motivo."""
    own = c is None
    conn = c or _page(tab)
    try:
        _awake(conn)
        raw = conn.eval(_POINT % json.dumps(mark))
        if not raw:
            return "el botón ya no está en la página"
        time.sleep(0.3)  # tras desplazarlo a la vista, otra medida ya quieta
        p = json.loads(conn.eval(_POINT % json.dumps(mark)) or raw)
        if not p["hit"]:
            return "hay algo encima del botón (un aviso o una ventana de la web) que lo tapa"
        _click(conn, float(p["x"]), float(p["y"]))
        return None
    finally:
        if own:
            conn.close()


def _intercept(c: _Conn) -> None:
    """Si la web abre el selector de archivos, que no salga en la pantalla: llega como evento (fileChooserOpened)."""
    c.call("Page.enable")
    c.call("Page.setInterceptFileChooserDialog", {"enabled": True})


def _upload_click(tab: Tab, mark: str, name: str) -> str:
    from .chrome import _UNMARK
    with contextlib.suppress(RuntimeError):
        _js(_UNMARK % json.dumps(mark), tab)
    return (f"«{name}» es un botón de subir archivos y no lo he pulsado: para subir, usa chrome 'subir' con las rutas "
            "en `archivos` (lo pulsa y le da los archivos a la web él solo).")


def _fallback_click(tab: Tab, objetivo: str) -> str:
    """Segundo intento con un clic de verdad cuando el de JavaScript no ha cambiado nada en la página."""
    from .chrome import _FIND, _UNMARK, _wait
    mark = secrets.token_hex(8)
    with _page(tab) as c:
        _intercept(c)
        if not c.eval(_FIND % (json.dumps(objetivo), json.dumps(mark))):
            return ""
        err = _real_click(tab, mark, c)
        c.eval(_UNMARK % json.dumps(mark))
        if err:
            return f"(El clic por JavaScript no hizo nada y el clic directo tampoco ha podido: {err}.)\n"
        if c.event("Page.fileChooserOpened", 2.0):
            return ("(Ese botón abre el selector de archivos: para subir algo, usa chrome 'subir' con las rutas en "
                    "`archivos`.)\n")
    _wait(tab)
    return "(El clic por JavaScript no hizo nada; lo he pulsado con un clic de verdad.)\n"


# El campo de archivos que vale para esos archivos: el único de la página o, si hay varios (Meta Business tiene uno
# para fotos y otro para vídeos), el único cuyo «accept» admite todos (por extensión o tipo: .mp4, video/*…)
_FILE_INPUT = """((exts) => {
  const all = [...document.querySelectorAll('input[type=file]')];
  if (all.length === 1) return all[0];
  const kind = {mp4: 'video', mov: 'video', webm: 'video', avi: 'video', mkv: 'video', jpg: 'image', jpeg: 'image',
                png: 'image', gif: 'image', webp: 'image', heic: 'image', mp3: 'audio', wav: 'audio', m4a: 'audio'};
  const ok = (f, e) => {
    const acc = (f.accept || '').toLowerCase().split(',').map(s => s.trim()).filter(Boolean);
    return !acc.length || acc.some(a => a === '.' + e || (kind[e] && (a === kind[e] + '/*' || a.startsWith(kind[e] + '/'))));
  };
  const fit = all.filter(f => !f.disabled && exts.every(e => ok(f, e)));
  const strict = fit.filter(f => (f.accept || '').trim());  // mejor uno que lo pide expresamente que uno «de todo»
  return strict.length === 1 ? strict[0] : fit.length === 1 ? fit[0] : null;
})(%s)"""


def _file_input(c: _Conn, paths: list[str] | None = None) -> dict[str, Any] | None:
    """El campo de archivos de la página que vale para esos archivos (para dárselos sin pulsar nada)."""
    exts = sorted({Path(p).suffix.lower().lstrip(".") for p in paths or [] if Path(p).suffix})
    r = c.call("Runtime.evaluate", {"expression": _FILE_INPUT % json.dumps(exts)})
    if not (obj := r.get("result", {}).get("objectId")):
        return None
    multiple = c.call("Runtime.callFunctionOn", {"objectId": obj, "functionDeclaration": "function() { return this.multiple; }",
                                                 "returnByValue": True}).get("result", {}).get("value")
    return {"objectId": obj, "mode": "selectMultiple" if multiple else "selectSingle"}


def subir(objetivo: str, archivos: list[str] | None) -> str:
    """Sube archivos del PC a la web de su pestaña: pulsa el botón de subir y, cuando la web pide los archivos,
    Chrome se los da (sin selector de archivos en la pantalla). Luego espera a que salgan y a que los procese."""
    from . import chrome as C
    paths = [str(Path(p).expanduser()) for p in (archivos or []) if str(p).strip()]
    if not paths:
        return "Error: dime en `archivos` las rutas de los archivos que hay que subir."
    if missing := [p for p in paths if not Path(p).is_file()]:
        return f"Error: estos no son archivos (o no existen): {', '.join(missing[:5])}."
    tab = C._current()
    if tab == C.GONE:
        return C.GONE
    if not tab:
        return C.NO_TAB if _running() else C.CLOSED
    name, chooser = "", None
    with _page(tab) as c:  # type: ignore[arg-type]
        _intercept(c)
        # Tres intentos: el botón pedido (o el de subir que se vea) y, si ese solo abría un diálogo o un menú
        # («Añadir fuentes»), el botón de subir que haya aparecido dentro
        for attempt in range(3):
            mark = secrets.token_hex(8)
            raw = ""
            if objetivo.strip() and attempt == 0:
                raw = c.eval(C._FIND % (json.dumps(objetivo), json.dumps(mark)))
                if raw and not json.loads(raw).get("upload"):
                    up = secrets.token_hex(8)  # ese no es de subir: si ya se ve el de subir, ese
                    if alt := c.eval(C._FIND_UPLOAD % json.dumps(up)):
                        c.eval(C._UNMARK % json.dumps(mark))
                        raw, mark = alt, up
            if not raw:
                raw = c.eval(C._FIND_UPLOAD % json.dumps(mark))
            if not raw:
                break
            found = json.loads(raw)
            again = attempt and found["text"] == name  # el mismo botón otra vez: ahora con un clic de verdad
            name = found["text"]
            if found.get("upload") or again:
                err = _real_click(tab, mark, c)  # type: ignore[arg-type]
            else:  # abre un diálogo o un menú: con JavaScript basta
                err = None if c.eval(C._CLICK % (json.dumps(mark), json.dumps(found["text"]),
                                                 json.dumps(found["href"]))) == "ok" else "ha cambiado en la página"
            c.eval(C._UNMARK % json.dumps(mark))
            if err:
                # TikTok Studio pone encima del botón una capa (a menudo el propio campo de archivos, invisible): si
                # la página tiene un campo que vale para estos archivos, se le dan a él sin pulsar nada
                if chooser := _file_input(c, paths):
                    break
                return f"Error: no he podido pulsar «{name}»: {err}."
            if chooser := c.event("Page.fileChooserOpened", 6.0 if found.get("upload") or again else 1.5):
                break
            time.sleep(1.5)  # que el diálogo termine de abrirse
        if not chooser:  # sin botón que lo abra: el campo de archivos de la página que vale para estos archivos
            chooser = _file_input(c, paths)
        if not chooser:
            what = f"«{name}»" if name else (f"el botón de subir «{objetivo}»" if objetivo.strip() else "el botón de subir")
            return (f"Error: {'he pulsado ' + what + ' pero la web no ha pedido archivos' if name else 'no veo ' + what}"
                    ". Usa 'leer' para ver qué hay (quizá hay que elegir antes una opción de subir desde el "
                    "ordenador) y vuelve a llamar a 'subir' con ese botón.")
        if chooser.get("mode") == "selectSingle" and len(paths) > 1:
            return ("Error: esta web solo acepta un archivo cada vez: llama a 'subir' una vez por archivo (no he "
                    "subido ninguno).")
        target = {"backendNodeId": chooser["backendNodeId"]} if "backendNodeId" in chooser else \
            {"objectId": chooser["objectId"]}
        c.call("DOM.setFileInputFiles", {"files": paths, **target})
    how = f"He pulsado «{name}» y le he dado" if name else "Le he dado a la web"
    return C._after_upload(tab, paths, f"{how} {len(paths)} archivos (sin abrir el selector).")  # type: ignore[arg-type]


# ---------------------------------------------------------------- escribir, teclas y ver (solo en Windows)
# Sin esto, para rellenar un campo de una web (la descripción de un vídeo en Instagram o TikTok, un buscador…)
# Claude pasaba a la pantalla: portapapeles, capturas y clics por coordenadas (22/11/2026). Todo va a la pestaña de
# Jarvis por DevTools, en segundo plano: el texto entra con Input.insertText, que la web recibe como si lo tecleara
# la persona (también los editores de React, Draft.js o Lexical, que no se fían de cambiar el valor por JavaScript).
_FIELDS_LIB = r"""
const T = s => (s || '').replace(/\s+/g, ' ').trim();
const N = s => T(s).normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase();
const SEL = 'input, textarea, [contenteditable], [role=textbox], [role=searchbox], [role=combobox]';
const TYPES = /^(|text|search|email|url|tel|number|date|time|datetime-local|month|week)$/;
function editable(el) {  // nunca contraseñas, códigos de un solo uso ni tarjetas
  if (el.tagName === 'INPUT') return TYPES.test((el.getAttribute('type') || '').toLowerCase()) &&
                                     !/^(one-time-code|cc-)/.test(el.getAttribute('autocomplete') || '');
  if (el.tagName === 'TEXTAREA') return true;
  return el.isContentEditable && !(el.parentElement && el.parentElement.isContentEditable);
}
function label(el) {
  const by = (el.getAttribute('aria-labelledby') || '').split(/\s+/).map(id => id && document.getElementById(id))
    .filter(Boolean).map(e => e.innerText).join(' ');
  const lab = el.labels && el.labels.length ? el.labels[0].innerText : '';
  const root = el.closest('.DraftEditor-root, [class*=ditor]');  // Draft.js (TikTok): el texto de ayuda va aparte
  const ph = root && root !== el && root.querySelector('[class*=laceholder]');
  return T(el.getAttribute('aria-label') || lab || by || el.getAttribute('placeholder') ||
           el.getAttribute('aria-placeholder') || (ph && ph.innerText) || el.title || el.name || '').slice(0, 80);
}
function value(el) { return el.matches('input, textarea') ? el.value : el.innerText; }
function fields() {
  const out = [];
  for (const el of document.querySelectorAll(SEL)) {
    if (!editable(el) || el.disabled || el.readOnly) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) continue;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none') continue;
    out.push({el, name: label(el), value: T(value(el)).slice(0, 60)});
    if (out.length >= 40) break;
  }
  return out;
}
function pickField(q) {
  const list = fields();
  q = String(q || '').trim();
  if (!q) {  // sin decir cuál: el que tiene el foco o, si solo hay uno, ese
    const a = document.activeElement;
    return list.find(f => f.el === a || f.el.contains(a)) || (list.length === 1 ? list[0] : null);
  }
  if (/^\[?c\d+\]?$/i.test(q)) return list[parseInt(q.replace(/\D/g, ''), 10)] || null;
  const n = N(q);
  let best = null, top = 0;
  for (const f of list) {
    const t = N(f.name);
    const s = !t ? 0 : t === n ? 3 : t.startsWith(n) ? 2 : (t.includes(n) || n.includes(t)) ? 1 : 0;
    if (s > top) { best = f; top = s; }
  }
  return best;
}
"""
_FIELDS_LIST = "(() => {" + _FIELDS_LIB + """
  return JSON.stringify(fields().map((f, i) => 'c' + i + ' «' + (f.name || '(sin nombre)') + '»' +
                                                 (f.value ? ' = «' + f.value + '»' : ' (vacío)')));
})()"""
_FIND_FIELD = "((q, mark) => {" + _FIELDS_LIB + """
  const f = pickField(q);
  if (!f) return '';
  f.el.setAttribute('data-jarvis-pick', mark);
  return JSON.stringify({name: f.name, kind: f.el.tagName === 'INPUT' ? 'input' : f.el.tagName === 'TEXTAREA' ?
                         'textarea' : 'editable'});
})(%s, %s)"""
# Foco en el campo marcado y todo su texto seleccionado (lo que se escriba lo sustituye)
_SELECT_FIELD = """((mark) => {
  const el = document.querySelector('[data-jarvis-pick="' + mark + '"]');
  if (!el) return '';
  if (!(el === document.activeElement || el.contains(document.activeElement))) el.focus();
  if (el.matches('input, textarea')) { try { el.select(); } catch (e) {} }
  else {
    const r = document.createRange(); r.selectNodeContents(el);
    const s = getSelection(); s.removeAllRanges(); s.addRange(r);
  }
  return 'ok';
})(%s)"""
_FIELD_VALUE = """((mark) => {
  const el = document.querySelector('[data-jarvis-pick="' + mark + '"]');
  return el ? (el.matches('input, textarea') ? el.value : el.innerText) : '';
})(%s)"""
# El campo con el foco, para saber si un Enter solo busca o puede enviar algo
_FOCUSED = """(() => {
  const el = document.activeElement;
  if (!el || el === document.body) return '';
  const words = [el.getAttribute('type'), el.getAttribute('role'), el.name, el.id, el.getAttribute('aria-label'),
                 el.getAttribute('placeholder')].join(' ').toLowerCase();
  const search = /\\b(search|searchbox|combobox|q|query|buscar|busca|bilatu|filtrar|filter)\\b/.test(words) ||
                 !!el.closest('form[role=search], [role=search]');
  return JSON.stringify({name: (el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.name ||
                                el.tagName).slice(0, 60), search});
})()"""

# Nombre de la tecla (como lo diría la persona o Claude) -> (key, code, código de Windows, texto)
_KEYS: dict[str, tuple[str, str, int, str]] = {}
for _names, _spec in (
        (("enter", "intro", "return"), ("Enter", "Enter", 13, "\r")),
        (("tab", "tabulador"), ("Tab", "Tab", 9, "")),
        (("escape", "esc"), ("Escape", "Escape", 27, "")),
        (("backspace", "retroceso", "borrar"), ("Backspace", "Backspace", 8, "")),
        (("delete", "supr", "suprimir"), ("Delete", "Delete", 46, "")),
        (("arrowup", "arriba", "flecha arriba"), ("ArrowUp", "ArrowUp", 38, "")),
        (("arrowdown", "abajo", "flecha abajo"), ("ArrowDown", "ArrowDown", 40, "")),
        (("arrowleft", "izquierda", "flecha izquierda"), ("ArrowLeft", "ArrowLeft", 37, "")),
        (("arrowright", "derecha", "flecha derecha"), ("ArrowRight", "ArrowRight", 39, "")),
        (("home", "inicio"), ("Home", "Home", 36, "")),
        (("end", "fin"), ("End", "End", 35, "")),
        (("pageup", "repag", "re pag"), ("PageUp", "PageUp", 33, "")),
        (("pagedown", "avpag", "av pag"), ("PageDown", "PageDown", 34, "")),
        (("space", "espacio"), (" ", "Space", 32, " "))):
    for _n in _names:
        _KEYS[_n] = _spec
_MODS = {"alt": 1, "ctrl": 2, "control": 2, "shift": 8, "mayus": 8, "mayús": 8}


def _key(c: _Conn, spec: tuple[str, str, int, str], mods: int = 0, commands: list[str] | None = None) -> None:
    key, code, vk, text = spec
    base = {"key": key, "code": code, "windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": vk, "modifiers": mods}
    c.call("Input.dispatchKeyEvent", {"type": "rawKeyDown", **base, **({"commands": commands} if commands else {})})
    if text and not mods & 3:  # con ctrl o alt no se escribe nada
        c.call("Input.dispatchKeyEvent", {"type": "char", **base, "text": text, "unmodifiedText": text})
    c.call("Input.dispatchKeyEvent", {"type": "keyUp", **base})


def _parse_key(name: str) -> tuple[tuple[str, str, int, str], int, list[str]] | None:
    """«ctrl+a», «Enter», «flecha abajo», «shift+tab»… -> (tecla, modificadores, órdenes de edición)."""
    parts = [p.strip() for p in name.lower().replace(" + ", "+").split("+") if p.strip()]
    if not parts:
        return None
    mods = 0
    for p in parts[:-1]:
        if p not in _MODS:
            return None
        mods |= _MODS[p]
    last = parts[-1]
    if last in _KEYS:
        return _KEYS[last], mods, []
    if len(last) == 1 and last.isalnum():
        spec = (last, f"Key{last.upper()}" if last.isalpha() else f"Digit{last}", ord(last.upper()), last)
        commands = {"a": ["selectAll"], "c": ["copy"], "x": ["cut"], "v": ["paste"], "z": ["undo"]}.get(last, []) \
            if mods & 2 else []
        return spec, mods, commands
    return None


def _tab_or_error() -> Tab | str:
    from . import chrome as C
    tab = C._current()  # solo su pestaña: nunca la que tiene delante el usuario
    if tab == C.GONE:
        return C.GONE
    if not tab:
        return C.NO_TAB if _running() else C.CLOSED
    return tab  # type: ignore[return-value]


def _same_text(a: str, b: str) -> bool:
    return re.sub(r"\s+", " ", a).strip() == re.sub(r"\s+", " ", b).strip()


def campos(tab: Tab) -> str:
    """Los campos donde se puede escribir de la página, para añadirlos a lo que devuelve 'leer'."""
    with contextlib.suppress(Exception):
        if items := json.loads(_js(_FIELDS_LIST, tab, timeout=5) or "[]"):
            return ("\n\nCampos para escribir (usa chrome 'escribir' con el número c<n> o su nombre en objetivo y el "
                    "texto en `texto`):\n" + "\n".join(items[:25]))
    return ""


def escribir(objetivo: str, texto: str | None) -> str:
    """Escribe `texto` en un campo de la página de su pestaña (sustituye lo que hubiera). objetivo: c<n> de 'leer',
    el nombre del campo o vacío (el que tiene el foco, o el único que haya)."""
    from . import chrome as C
    if texto is None:
        return "Error: dime en `texto` lo que hay que escribir (vacío \"\" para borrar el campo)."
    tab = _tab_or_error()
    if isinstance(tab, str):
        return tab
    mark = secrets.token_hex(8)
    with _page(tab) as c:
        if c.eval(_PASSWORD) == "true":
            return ("Error: esta página es para iniciar sesión, y eso lo hace él: tú nunca escribes correos de acceso ni "
                    "contraseñas. Pregúntale si entra él aquí o si la cuenta está en otro perfil.")
        raw = c.eval(_FIND_FIELD % (json.dumps(objetivo), json.dumps(mark)))
        if not raw:
            lista = campos(tab).split(":\n", 1)[-1] or "(ninguno)"
            return (f"Error: no veo ningún campo «{objetivo}» donde escribir"
                    f"{'' if objetivo.strip() else ' (dime cuál en objetivo)'}. Campos de la página:\n{lista}")
        field = json.loads(raw)
        try:
            _real_click(tab, mark, c)  # el foco como una persona (con _awake); si algo lo tapa, basta el de JavaScript
            c.eval(_SELECT_FIELD % json.dumps(mark))
            _key(c, ("a", "KeyA", 65, "a"), 2, ["selectAll"])  # ctrl+a: también donde select() no llega
            if texto == "":
                _key(c, _KEYS["delete"])
            elif field["kind"] == "editable":  # cada salto de línea, mayús+Enter (Enter solo enviaría en un chat)
                for i, line in enumerate(texto.replace("\r\n", "\n").split("\n")):
                    if i:
                        _key(c, _KEYS["enter"], 8)
                    if line:
                        c.call("Input.insertText", {"text": line})
            else:
                c.call("Input.insertText", {"text": texto if field["kind"] == "textarea" else
                                            " ".join(texto.splitlines())})
            time.sleep(0.4)  # que la web lo procese (contadores, sugerencias…)
            now = c.eval(_FIELD_VALUE % json.dumps(mark))
        finally:
            with contextlib.suppress(RuntimeError):
                c.eval(C._UNMARK % json.dumps(mark))
    name = field["name"] or (objetivo.strip() or "el campo")
    shown = now if len(now) <= 500 else now[:500] + "…"
    if texto and not _same_text(now, texto if field["kind"] != "input" else " ".join(texto.splitlines())):
        return (f"He escrito en «{name}», pero ahora pone: «{shown}». Puede que la web lo haya cambiado (sugerencias, "
                "límite de caracteres…): míralo con 'leer' o 'ver' antes de seguir.")
    return f"He escrito en «{name}». Ahora pone: «{shown}»." if texto else f"He borrado «{name}»."


def tecla(objetivo: str, texto: str | None = None) -> str:
    """Pulsa una tecla en su pestaña, donde esté el foco (Enter para buscar, Tab, Escape, flechas, ctrl+a…)."""
    from . import chrome as C
    from .config import CONFIG
    parsed = _parse_key(objetivo)
    if not parsed:
        return ("Error: no conozco esa tecla. Usa Enter, Tab, Escape, Retroceso, Supr, flechas (arriba, abajo, "
                "izquierda, derecha), Inicio, Fin, RePág, AvPág, Espacio o una letra con ctrl/shift/alt (ctrl+a).")
    spec, mods, commands = parsed
    tab = _tab_or_error()
    if isinstance(tab, str):
        return tab
    if spec[0] == "Enter" and not CONFIG.auto_approve:  # Enter en un chat o un formulario puede enviar o publicar
        focused = json.loads(_js(_FOCUSED, tab) or "{}")
        if not focused.get("search"):
            from .tools import STOPPED, ask_confirm, stop_requested
            host = re.sub(r"^https?://([^/]+).*", r"\1", _state(tab)[1]) or "la web"
            where = f" (en «{focused['name']}»)" if focused.get("name") else ""
            C._LOCK.release()  # mientras espera tu respuesta, otros pueden usar Chrome
            try:
                ok = ask_confirm(f"Jarvis quiere pulsar Enter en {host}{where}: puede enviar o publicar.\n¿Permitir?")
            finally:
                C._LOCK.acquire()
            if not ok:
                return "El usuario no lo ha permitido. No pulses Enter; pregúntale qué quiere."
            if stop_requested():
                return STOPPED
    with _page(tab) as c:
        _awake(c)
        _key(c, spec, mods, commands)
    C._wait(tab)
    time.sleep(0.5)
    return f"He pulsado {objetivo.strip()}.\n\n{C._read(tab)}{_show(tab, ('', 0))}"


# Para 'ver' un texto que no es enlace ni botón (un título, una sección): el elemento más pequeño que lo contiene
_SCROLL_TO_TEXT = """((q) => {
  const n = s => (s || '').normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').toLowerCase().replace(/\\s+/g, ' ');
  const want = n(q).trim();
  let best = null;
  for (const el of document.body.querySelectorAll('*')) {
    if (!el.offsetParent && el.tagName !== 'BODY') continue;
    if (n(el.innerText).includes(want) && (!best || best.contains(el))) best = el;
  }
  if (!best) return '';
  best.scrollIntoView({block: 'center'});
  return 'ok';
})(%s)"""


def _snap(c: _Conn) -> str:
    """La imagen (JPEG en base64) de lo que se ve en la pestaña, aunque esté de fondo. Page.captureScreenshot se
    queda esperando en una pestaña oculta que no se repinta (22/11/2026: 0 de 10 tras desplazar la página, también
    reintentando); el screencast de DevTools sí pide un fotograma nuevo (10 de 10). La captura normal, de reserva."""
    with contextlib.suppress(RuntimeError):
        c.call("Page.startScreencast", {"format": "jpeg", "quality": 75, "everyNthFrame": 1})
        try:
            if frame := c.event("Page.screencastFrame", 6.0):
                with contextlib.suppress(RuntimeError):
                    c.call("Page.screencastFrameAck", {"sessionId": frame.get("sessionId", 0)})
                if frame.get("data"):
                    return frame["data"]
        finally:
            with contextlib.suppress(RuntimeError):
                c.call("Page.stopScreencast")
    return c.call("Page.captureScreenshot", {"format": "jpeg", "quality": 75}, timeout=10).get("data", "")


def ver(objetivo: str = "", texto: str | None = None) -> list[dict[str, Any]] | str:
    """Una captura de SU pestaña (no de la pantalla), aunque esté de fondo: para mirar cómo se ve una web (miniaturas,
    un calendario, si algo está marcado…) sin tocar la pantalla. objetivo: vacío (lo que se ve ahora), 'abajo',
    'arriba', 'principio', 'activa' (la que tiene delante la persona) o un enlace/botón al que ir."""
    import base64
    import io
    from . import chrome as C
    q = objetivo.strip().lower()
    if q in C._ACTIVE:
        tab = C._active()
        if not tab:
            return C.CLOSED
    else:
        tab = C._current(fallback_active=True)  # type: ignore[assignment]
        if tab == C.GONE:
            return C.GONE
        if not tab:
            return C.CLOSED
    note = ""
    with _page(tab) as c:  # type: ignore[arg-type]
        _awake(c)  # «a la vista»: las webs cargan las imágenes y los vídeos que se ven
        if q in ("abajo", "baja", "mas abajo", "más abajo", "siguiente"):
            c.eval("window.scrollBy(0, Math.round(innerHeight * 0.85)); 'ok'")
        elif q in ("arriba", "sube", "mas arriba", "más arriba", "anterior"):
            c.eval("window.scrollBy(0, -Math.round(innerHeight * 0.85)); 'ok'")
        elif q in ("principio", "inicio", "arriba del todo"):
            c.eval("window.scrollTo(0, 0); 'ok'")
        elif q and q not in C._ACTIVE:
            mark = secrets.token_hex(8)
            if c.eval(C._FIND % (json.dumps(objetivo), json.dumps(mark))):
                c.eval(f"document.querySelector('[data-jarvis-pick=\"{mark}\"]').scrollIntoView({{block: 'center'}});"
                       " 'ok'")
                c.eval(C._UNMARK % json.dumps(mark))
            elif c.eval(_SCROLL_TO_TEXT % json.dumps(objetivo)) != "ok":
                note = f" (No he encontrado «{objetivo}»: es lo que se ve ahora.)"
        time.sleep(0.5)  # que se dibuje lo que entra al desplazar (las webs cargan las imágenes al verlas)
        info = json.loads(c.eval("JSON.stringify({url: location.href, title: document.title, y: Math.round(scrollY), "
                                 "h: document.documentElement.scrollHeight})") or "{}")
        data = _snap(c)
    if not data:
        return "Error: Chrome no me ha dado la captura de la pestaña."
    with contextlib.suppress(Exception):  # como take_screenshot: como mucho 1568 px de lado (ahorra tokens)
        from PIL import Image
        img = Image.open(io.BytesIO(base64.b64decode(data)))
        if max(img.size) > 1568:
            img.thumbnail((1568, 1568))
            buf = io.BytesIO()
            img.convert("RGB").save(buf, "JPEG", quality=80)
            data = base64.standard_b64encode(buf.getvalue()).decode()
    text = (f"Así se ve la pestaña «{info.get('title', '')}» ({info.get('url', '')}), desde {info.get('y', 0)} px de "
            f"{info.get('h', 0)} px de alto.{note} Es solo para mirar: para pulsar o escribir usa chrome 'pulsar' o "
            "'escribir' con el número o el texto de 'leer', nunca coordenadas ni click. Para ver más: 'ver' con "
            "objetivo 'abajo'.")
    return [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}},
            {"type": "text", "text": text}]


ACCIONES = {"escribir": escribir, "tecla": tecla, "ver": ver}  # tools.chrome las llama en Windows

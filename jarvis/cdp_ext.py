"""Chrome por la extensión de Jarvis (carpeta extension\\): el Chrome DE VERDAD de la persona, en segundo plano.

Es el prototipo para no abrir un Chrome aparte. Jarvis abre un servidor websocket en 127.0.0.1 y la extensión se
conecta a él; por ahí van las mismas órdenes de DevTools que cdp.py manda a su propio Chrome, pero Chrome las
ejecuta con chrome.debugger en una pestaña de la persona. Ventajas: sus sesiones ya iniciadas (Google, su correo…),
ningún Chrome más, y los clics llegan a la página sin mover el ratón ni traer nada delante. Las pestañas de Jarvis
van en un grupo «Jarvis» plegado.

Varios perfiles: cada perfil de Chrome con la extensión es una conexión aparte. La extensión dice la cuenta de
Google del perfil y aquí se busca en «Local State» de qué carpeta de perfil es («Default», «Profile 2»…). En
~/.jarvis/perfiles_chrome.json se dice para qué es cada uno (clase, trabajo, personal…) y qué webs van en él. Al
abrir una web, el perfil se elige así: el que pida Claude (`perfil`, por el tema de la petición), si no el de las
reglas de webs y, si no, el de por defecto (personal). Ya no se adivina por el historial: la persona quiere reglas
fijas («si no está claro, el personal, y si no consigue entrar, que pregunte»).
Una pestaña es ("cdp", "<carpeta del perfil>#<id de la pestaña>").

Solo se usa con JARVIS_CHROME_EXT=1 en .env. Si la extensión no está conectada, cdp.py sigue con su Chrome propio,
como siempre. Para volver atrás del todo: JARVIS_CHROME_EXT=0 (o quitar la línea) y quitar la extensión de Chrome.

Seguridad: solo acepta la conexión de la extensión de Jarvis (su id es fijo por la «key» del manifest y Chrome
manda el Origin; una web no puede falsearlo). Solo escucha en 127.0.0.1.
"""
from __future__ import annotations

import contextlib
import contextvars
import http
import itertools
import json
import os
import subprocess
import threading
import time
import unicodedata
import urllib.parse
from pathlib import Path
from typing import Any

from .config import DATA_DIR

ENABLED = os.environ.get("JARVIS_CHROME_EXT", "0").strip() == "1"
PORT = int(os.environ.get("JARVIS_CHROME_EXT_PORT", "47391"))
EXT_ID = "gbmaeojjdcejfnjbcneehacllcjkhopp"  # sale de la «key» de extension\manifest.json
ORIGIN = f"chrome-extension://{EXT_ID}"
SEEN = DATA_DIR / "extension_vista"  # se ha conectado alguna vez: vale la pena esperarla al arrancar
PERFILES = DATA_DIR / "perfiles_chrome.json"  # para qué es cada perfil de Chrome y qué webs van en él
USER_DATA = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Google" / "Chrome" / "User Data"
FILES_HINT = (" (Para subir archivos, en chrome://extensions → Jarvis → Detalles hay que activar «Permitir acceso a "
              "URLs de archivo».)")

_lock = threading.Lock()
_send_lock = threading.Lock()
_cv = threading.Condition()  # avisa de eventos nuevos a quien los espera
_conns: dict[str, Any] = {}  # perfil -> conexión de su extensión
_server: Any = None
_ids = itertools.count(1)
_pending: dict[int, tuple[threading.Event, list[dict[str, Any]]]] = {}
_subs: dict[str, list[list[dict[str, Any]]]] = {}  # pestaña («perfil#id») -> eventos de cada conexión abierta
_waited = False
_retry_at = 0.0
_pedido: contextvars.ContextVar[str] = contextvars.ContextVar("chrome_perfil_pedido", default="")
_deseado: contextvars.ContextVar[str] = contextvars.ContextVar("chrome_perfil_deseado", default="")
_lanzados: dict[str, float] = {}  # perfil -> cuándo lo abrió Jarvis con su ventana (su pestaña en blanco es para él)
LAUNCH_WAIT = 45.0  # con Chrome abierto, la extensión dormida tarda hasta 30 s en despertarse (alarma de 30 s)


# ---------------------------------------------------------------- perfiles
def _local_state() -> dict[str, dict[str, Any]]:
    """Los perfiles de Chrome: carpeta -> {name, user_name (correo)…}."""
    try:
        return json.loads((USER_DATA / "Local State").read_text(encoding="utf-8"))["profile"]["info_cache"]
    except (OSError, ValueError, KeyError):
        return {}


def _key_for(email: str, ext_id: str) -> str:
    """La carpeta del perfil que tiene esa cuenta; sin cuenta (o sin encontrarla), «id:<id de la extensión>»."""
    if email:
        for folder, info in _local_state().items():
            if (info.get("user_name") or "").lower() == email.lower():
                return folder
    return f"id:{ext_id or 'desconocido'}"


def _norm(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower().strip()


def config() -> dict[str, Any]:
    """~/.jarvis/perfiles_chrome.json: {"por_defecto": rol, "perfiles": {rol: {"chrome": carpeta, "para": texto,
    "webs": [dominios]}}}. Sin archivo, un rol por perfil conectado, con su nombre de Chrome.
    El archivo se comparte con el Mac (compartido.py) y allí las carpetas de los perfiles pueden llamarse distinto:
    si un perfil trae "chrome_windows", en Windows manda ese."""
    with contextlib.suppress(OSError, ValueError):
        data = json.loads(PERFILES.read_text(encoding="utf-8"))
        if isinstance(data.get("perfiles"), dict) and data["perfiles"]:
            for p in data["perfiles"].values():
                if isinstance(p, dict) and p.get("chrome_windows"):
                    p["chrome"] = p["chrome_windows"]
            return data
    names = _local_state()
    roles = {_norm(names.get(k, {}).get("name") or k): {"chrome": k, "para": "", "webs": []} for k in list(_conns)}
    return {"por_defecto": next(iter(roles), ""), "perfiles": roles}


def nombre(key: str) -> str:
    """Cómo llamar a ese perfil: su rol en la configuración (o su nombre en Chrome)."""
    for rol, p in config()["perfiles"].items():
        if p.get("chrome") == key:
            return rol
    return _local_state().get(key, {}).get("name") or key


def resolver(texto: str) -> str | None:
    """La carpeta del perfil que nombra `texto`: un rol («clase»), su nombre en Chrome o la carpeta."""
    t = _norm(texto)
    if not t:
        return None
    cfg = config()["perfiles"]
    for rol, p in cfg.items():
        if t == _norm(rol):
            return p.get("chrome")
    for folder, info in _local_state().items():
        if t in (_norm(folder), _norm(info.get("name") or ""), _norm(info.get("user_name") or "")):
            return folder
    for rol, p in cfg.items():  # aproximado: «el de clase», «el del trabajo»
        if t in _norm(rol) or _norm(rol) in t or t in _norm(p.get("para", "")):
            return p.get("chrome")
    return None


def _host(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").lower()


def elegir(url: str = "") -> tuple[str, str]:
    """(carpeta del perfil, por qué) para abrir esa web, y queda apuntado para la pestaña nueva de esta orden.
    Por orden: el que pide Claude, el de las reglas de webs y, si no está claro, el de por defecto (personal). El
    historial ya no decide: con él YouTube o el Gmail personal acababan en el de trabajo."""
    cfg = config()
    perfiles = cfg["perfiles"]
    key, why = None, ""
    if pedido := _pedido.get():
        key, why = resolver(pedido), f"lo has pedido ({pedido})"
    if not key and (host := _host(url)):
        for rol, p in perfiles.items():
            if any(host == w.lower() or host.endswith("." + w.lower().lstrip(".")) for w in p.get("webs", [])):
                key, why = p.get("chrome"), f"{host} va en el perfil de {rol}"
                break
    if not key:
        rol = cfg.get("por_defecto") or next(iter(perfiles), "")
        key, why = (perfiles.get(rol) or {}).get("chrome") or next(iter(_conns), ""), "no está claro y va el de por defecto"
    _deseado.set(key)
    return key, why


PROPIO = ("jarvis", "propio", "sin perfil", "aparte")  # `perfil` que pide el Chrome aparte de Jarvis, sin perfil


def propio_pedido() -> bool:
    """¿Ha pedido el usuario (por `perfil`) el Chrome propio de Jarvis? Es lo único que lo abre, aparte de no poder
    abrir ninguno de sus perfiles."""
    t = _norm(_pedido.get())
    return bool(t) and any(w in t for w in PROPIO)


def pedir(perfil: str) -> contextvars.Token[str]:
    """El perfil que ha pedido Claude para esta orden (tools.chrome); se deshace con _pedido.reset(token)."""
    return _pedido.set(perfil or "")


def soltar(token: contextvars.Token[str]) -> None:
    _pedido.reset(token)
    _deseado.set("")


def describir() -> str:
    """Los perfiles para la descripción de la herramienta chrome."""
    cfg = config()
    parts = [f"«{rol}»: {p.get('para') or 'perfil ' + str(p.get('chrome'))}" for rol, p in cfg["perfiles"].items()]
    return "; ".join(parts) + (f". Por defecto, «{cfg['por_defecto']}»" if cfg.get("por_defecto") else "")


# ---------------------------------------------------------------- servidor
def start() -> None:
    """Abre el servidor (una vez). Se llama al arrancar Jarvis para que las extensiones ya estén conectadas cuando
    haga falta: dormidas, Chrome las despierta cada 30 s."""
    global _server
    if _server is not None or not ENABLED:
        return
    from websockets.sync.server import serve
    try:
        _server = serve(_handler, "127.0.0.1", PORT, process_request=_check_origin, compression=None,
                        max_size=None, ping_interval=None)
    except OSError as e:  # el puerto está cogido (¿otro Jarvis abierto?): sigue con su Chrome propio
        print(f"[chrome-ext] no puedo abrir el puerto {PORT}: {e}")
        _server = False
        return
    threading.Thread(target=_server.serve_forever, daemon=True, name="jarvis-chrome-ext").start()


def _check_origin(conn: Any, request: Any) -> Any:
    if request.headers.get("Origin") != ORIGIN:
        return conn.respond(http.HTTPStatus.FORBIDDEN, "solo la extensión de Jarvis\n")
    return None


def _handler(conn: Any) -> None:
    key = None
    try:
        hello = json.loads(conn.recv(timeout=10))  # lo primero que manda: de qué perfil es
        key = _key_for(hello.get("email", ""), hello.get("id", ""))
        with _lock:
            old, _conns[key] = _conns.get(key), conn
        if old is not None:  # el mismo perfil otra vez (la extensión se ha recargado): la vieja sobra
            with contextlib.suppress(Exception):
                old.close()
        print(f"[chrome-ext] conectado el perfil {key}")
        with contextlib.suppress(OSError):
            SEEN.touch()
        for raw in conn:
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if "id" in msg:
                if waiter := _pending.pop(msg["id"], None):
                    waiter[1].append(msg)
                    waiter[0].set()
            elif "event" in msg:
                with _cv:
                    for box in _subs.get(f"{key}#{msg.get('tab')}", []):
                        box.append({"method": msg["event"], "params": msg.get("params") or {}})
                    _cv.notify_all()
            elif msg.get("op") == "ping":
                with contextlib.suppress(Exception), _send_lock:
                    conn.send('{"op": "pong"}')
    except Exception:  # noqa: BLE001  (Chrome se ha cerrado, la extensión se ha recargado…)
        pass
    finally:
        with _lock:
            if key and _conns.get(key) is conn:
                del _conns[key]
        for rid in list(_pending):  # lo que esperaba respuesta de este perfil ya no la tendrá
            waiter = _pending.get(rid)
            if waiter and getattr(waiter[0], "conn", None) is conn and _pending.pop(rid, None):
                waiter[1].append({"error": "la extensión de Jarvis se ha desconectado"})
                waiter[0].set()


def connected(key: str | None = None) -> bool:
    return key in _conns if key else bool(_conns)


def conectados() -> list[str]:
    return list(_conns)


def _chrome_abierto() -> bool:
    """¿Hay algún chrome.exe en marcha? (Con todo cerrado no tiene sentido esperar a que se conecte nadie.)"""
    kw: dict[str, Any] = {}
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        kw["creationflags"] = subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq chrome.exe", "/NH"], capture_output=True, text=True,
                             timeout=5, **kw).stdout
    except (OSError, subprocess.SubprocessError):
        return True
    return "chrome.exe" in out.lower()


def ready() -> bool:
    """¿Usar la extensión (el Chrome de la persona, con sus perfiles)? Siempre que esté activada, salvo que el usuario
    haya pedido el Chrome propio de Jarvis. Si no hay ningún perfil conectado (p. ej. Chrome cerrado del todo), abre
    el perfil que toca para esta orden (el elegido por la web, o el de por defecto), con su ventana, en vez de irse
    al Chrome aparte.
    Con Chrome ya abierto, antes espera un poco a que la extensión se despierte (35 s la primera vez, luego 3 s)."""
    global _waited, _retry_at
    if not ENABLED or propio_pedido():
        return False
    start()
    if connected():
        return True
    if time.time() < _retry_at:  # acaba de fallar: no esperar en cada paso de la misma acción
        return False
    if _chrome_abierto():
        wait = 35.0 if not _waited and SEEN.exists() else 3.0
        end = time.time() + wait
        while time.time() < end:
            if connected():
                _waited = True
                return True
            time.sleep(0.2)
    _waited = True
    key = _deseado.get() or elegir()[0]
    if key and _launch(key):
        return True
    _retry_at = time.time() + 60
    return False


def _popen_chrome(key: str, url: str) -> bool:
    """Abre ese perfil de Chrome con una ventana en `url` (si Chrome ya está abierto, en una pestaña nueva de ese
    perfil). False si no se encuentra Chrome o el perfil."""
    if key.startswith("id:") or not (USER_DATA / key).is_dir():
        return False
    from .cdp import _exe
    if not (exe := _exe()):
        return False
    kw: dict[str, Any] = {}
    if hasattr(subprocess, "DETACHED_PROCESS"):
        kw["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
    try:
        subprocess.Popen([exe, f"--profile-directory={key}", url], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
    except OSError:
        return False
    return True


def _launch(key: str) -> bool:
    """Abre ese perfil de Chrome CON ventana (en about:blank) y espera a que su extensión se conecte (hasta 45 s).
    Antes iba con --no-startup-window, pero con Chrome cerrado del todo así Chrome se cierra al momento (no tiene
    ninguna ventana ni app de fondo que lo mantenga): se comprobó el 22/11/2026, 0 procesos tras lanzarlo. La
    pestaña en blanco de esa ventana es para Jarvis (nueva() la usa), así la persona ve la web en la ventana."""
    if connected(key):
        return True
    if not _popen_chrome(key, "about:blank"):
        return False
    _lanzados[key] = time.time()
    end = time.time() + LAUNCH_WAIT
    while time.time() < end:
        if connected(key):
            return True
        time.sleep(0.3)
    return False


def abrir_visible(url: str, key: str) -> bool:
    """Para la herramienta open: la web delante, en una pestaña del perfil que toca (no en el último que usó)."""
    return _popen_chrome(key, url)


def request(op: str, timeout: float = 20, key: str | None = None, **kw: Any) -> Any:
    """Una orden a la extensión de ese perfil (sin perfil, a la única o la primera conectada)."""
    conn = _conns.get(key) if key else next(iter(_conns.values()), None)
    if conn is None:
        who = f" del perfil «{nombre(key)}»" if key else ""
        raise RuntimeError(f"la extensión de Jarvis{who} en Chrome no está conectada")
    rid = next(_ids)
    done, box = threading.Event(), []
    done.conn = conn  # type: ignore[attr-defined]
    _pending[rid] = (done, box)
    try:
        with _send_lock:
            conn.send(json.dumps({"id": rid, "op": op, **kw}))
    except Exception as e:  # noqa: BLE001
        _pending.pop(rid, None)
        raise RuntimeError(f"no puedo hablar con la extensión de Jarvis ({e})") from e
    if not done.wait(timeout):
        _pending.pop(rid, None)
        raise RuntimeError(f"Chrome no contesta ({kw.get('method', op)})")
    if "error" in (msg := box[0]):
        raise RuntimeError(str(msg["error"]))
    return msg.get("result")


def split(tid: str) -> tuple[str, int]:
    """«perfil#id» -> (perfil, id). Las de antes (Chrome propio de Jarvis) no valen: RuntimeError."""
    key, sep, num = str(tid).rpartition("#")
    if not sep or not num.isdigit():
        raise RuntimeError("esa pestaña ya no está")
    return key, int(num)


def key_of(tid: str | None) -> str | None:
    with contextlib.suppress(RuntimeError):
        return split(tid or "")[0]
    return None


# ---------------------------------------------------------------- lo que cdp.py usa como conexión
def tabs() -> list[dict[str, Any]]:
    """Las pestañas de todos los perfiles conectados, con su id «perfil#id»."""
    out = []
    for key in conectados():
        with contextlib.suppress(RuntimeError):
            for t in request("tabs", key=key) or []:
                out.append({**t, "targetId": f"{key}#{t['targetId']}", "perfil": key})
    return out


def active() -> dict[str, Any] | None:
    """La pestaña que tiene delante la persona: la de la ventana con el foco (si no, la del perfil de esta orden)."""
    found = []
    for key in conectados():
        with contextlib.suppress(RuntimeError):
            if t := request("active", key=key):
                found.append({**t, "targetId": f"{key}#{t['targetId']}", "perfil": key})
    want = _deseado.get()
    return (next((t for t in found if t.get("focused")), None) or next((t for t in found if t["perfil"] == want), None)
            or next(iter(found), None))


def nueva(mine: str | None) -> str:
    """Abre una pestaña de Jarvis en el perfil de esta orden (o en el de su pestaña de ahora). Devuelve su id."""
    key = _deseado.get() or key_of(mine) or ""
    if not key:
        key = elegir()[0]
    if not connected(key) and not _launch(key):
        raise RuntimeError(f"el perfil «{nombre(key)}» de Chrome no está abierto y no he podido abrirlo")
    if time.time() - _lanzados.pop(key, 0.0) < 120:  # Jarvis acaba de abrir esta ventana: su pestaña en blanco
        with contextlib.suppress(RuntimeError):
            blank = [t for t in request("tabs", key=key) or [] if t.get("url") == "about:blank" and not t.get("jarvis")]
            if blank:
                return f"{key}#{(next((t for t in blank if t.get('active')), blank[0]))['targetId']}"
    return f"{key}#{request('create', key=key, url='about:blank')['targetId']}"


class Browser:
    """Hace de conexión «al navegador» de cdp.py: solo lo que este usa (pestañas, abrir y cerrar)."""

    def __enter__(self) -> Browser:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def close(self) -> None:
        return None

    def call(self, method: str, params: dict[str, Any] | None = None, timeout: float = 20) -> dict[str, Any]:
        p = params or {}
        if method == "Target.getTargets":
            return {"targetInfos": tabs()}
        if method == "Target.createTarget":
            return {"targetId": nueva(None)}
        if method in ("Target.closeTarget", "Target.activateTarget"):
            key, num = split(p["targetId"])
            request("close" if method == "Target.closeTarget" else "front", timeout, key=key, tab=num)
            return {}
        raise RuntimeError(f"{method} no se puede con la extensión")


# Órdenes que se pueden repetir sin hacer nada dos veces en la página (navegar otra vez a la misma dirección, mirar…)
_RETRY_SAFE = {"Page.navigate", "Page.captureScreenshot", "Page.enable", "Page.getLayoutMetrics",
               "Page.setInterceptFileChooserDialog", "Emulation.setFocusEmulationEnabled",
               "Page.startScreencast", "Page.stopScreencast"}


class Page:
    """Hace de conexión de DevTools a una pestaña (como cdp._Conn): call, event y eval."""

    def __init__(self, tid: str) -> None:
        self.key, self.tab = split(tid)
        if not connected(self.key):
            raise RuntimeError(f"la extensión de Jarvis del perfil «{nombre(self.key)}» no está conectada")
        self.tid = f"{self.key}#{self.tab}"
        self.events: list[dict[str, Any]] = []
        with _cv:
            _subs.setdefault(self.tid, []).append(self.events)

    def __enter__(self) -> Page:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        with _cv:
            boxes = _subs.get(self.tid, [])
            with contextlib.suppress(ValueError):
                boxes.remove(self.events)
            if not boxes:
                _subs.pop(self.tid, None)

    def call(self, method: str, params: dict[str, Any] | None = None, timeout: float = 20) -> dict[str, Any]:
        for attempt in (0, 1):
            try:
                return request("cdp", timeout, key=self.key, tab=self.tab, method=method, params=params or {}) or {}
            except RuntimeError as e:
                # Chrome a veces suelta el depurador a mitad de cambiar de página («Detached while handling
                # command», muy a menudo en Meta Business y TikTok Studio). Lo que no repite nada en la página se
                # vuelve a mandar una vez: la extensión se engancha otra vez sola.
                if attempt == 0 and method in _RETRY_SAFE and "etached" in str(e):
                    time.sleep(1.0)
                    continue
                if method == "DOM.setFileInputFiles":
                    raise RuntimeError(f"{e}{FILES_HINT}") from e
                raise
        return {}

    def event(self, name: str, timeout: float) -> dict[str, Any] | None:
        end = time.time() + timeout
        with _cv:
            while True:
                for i, e in enumerate(self.events):
                    if e["method"] == name:
                        return self.events.pop(i).get("params", {})
                if (left := end - time.time()) <= 0:
                    return None
                _cv.wait(left)

    def eval(self, code: str, timeout: float = 20) -> str:
        from .cdp import _Conn
        return _Conn.eval(self, code, timeout)  # type: ignore[arg-type]

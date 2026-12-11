"""Tu Chrome de verdad, con tus sesiones abiertas (Google, tu correo…): abrir webs, leerlas, pulsar y descargar.

Todo en segundo plano: ni trae Chrome al frente ni te cambia la pestaña que estás mirando. Jarvis trabaja en SU
pestaña (la recuerda por su id) y navega con JavaScript, porque `set URL` (y `make new tab` con URL) hacen que
Chrome se ponga delante. Al acabar, si no estás en Chrome, deja su pestaña como la activa de esa ventana: cuando
vayas a Chrome, la ves; si estás usando Chrome, la deja detrás para no cambiarte lo que ves.
Para leer, pulsar y navegar, Chrome ejecuta un poco de JavaScript en la pestaña: hay que permitirlo una vez en
Chrome, menú Ver › Opciones para desarrolladores › Permitir JavaScript de eventos de Apple. Sin eso, abrir una
dirección (con Chrome delante un momento), descargar un enlace y el historial siguen funcionando.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.parse
from pathlib import Path

from .config import CONFIG, WORK_DIR

CHROME_DIR = Path.home() / "Library/Application Support/Google/Chrome"
CHROME_ID = "com.google.Chrome"
DOWNLOADS = Path.home() / "Downloads"
NO_JS = ("Error: Chrome no me deja leer ni pulsar en la página. Dile al usuario que lo active una vez: en Chrome, "
         "menú Ver › Opciones para desarrolladores › Permitir JavaScript de eventos de Apple. Mientras tanto puedes "
         "abrir y descargar direcciones; si no ha pedido hacerlo en segundo plano, también take_screenshot y click.")
CLOSED = "Error: Chrome no tiene ninguna ventana abierta. Usa action='abrir' con la dirección."
GONE = ("Error: la pestaña en la que trabajabas ya no está (la habrá cerrado el usuario). Usa action='abrir' con la "
        "dirección, o 'leer' con objetivo 'activa' para la pestaña que tiene delante el usuario.")
NO_TAB = ("Error: no tengo pestaña propia (Jarvis se ha reiniciado o aún no has abierto ninguna). Usa action='abrir' "
          "con la dirección, o 'leer' con objetivo 'activa' si quiere que trabaje en la que tiene delante.")
# Botones que envían, borran, pagan o aceptan: se pregunta antes de pulsarlos
DANGER = re.compile(r"\b(enviar|envia|bidali|entregar|submit|send|publicar|publish|post|borrar|eliminar|ezabatu|"
                    r"delete|remove|pagar|pay|comprar|buy|confirmar|confirm|aceptar|accept|onartu|gorde|guardar|"
                    r"save|darse de baja|unsubscribe)\b")
TEXT_MAX, LINKS_MAX = 3500, 150
WIN_KEY = "chrome_win"  # trabajadores del equipo: su propia ventana
_WORKER_WINDOWS = Path.home() / ".jarvis" / "ventanas_agentes.json"  # nº de trabajador → su ventana
TAB_KEY, REQ_KEY = "chrome_tab", "chrome_req"  # en el estado del cerebro: su pestaña y la petición que la abrió
_ACTIVE = ("activa", "actual", "la activa", "la actual", "la que veo", "la que tengo abierta", "delante")

# La ventana, Telegram y las tareas programadas comparten el mismo Chrome: sus acciones van de una en una.
_LOCK = threading.RLock()
_FALLBACK: dict = {}  # backends sin estado por petición (API, OpenAI): la pestaña se recuerda aquí

# ---------------------------------------------------------------- JavaScript que corre en la pestaña
# Se inyecta entero en cada llamada (no se reutiliza nada guardado en la página, que podría manipularlo).
# La lista de enlaces y botones visibles sale siempre igual para la misma página: el número [n] de 'leer'
# vale para 'pulsar' y 'descargar'.
_LIB = r"""
const T = s => (s || '').replace(/\s+/g, ' ').trim();
const N = s => T(s).normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
function items(limit) {
  const sel = 'a[href], button, input[type=submit], input[type=button], [role=button], [role=link], ' +
              '[role=menuitem], [role=tab], [role=option], summary';
  const out = [], keys = new Set();
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) continue;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none') continue;
    const img = el.querySelector && el.querySelector('img');
    const text = T(el.innerText || el.value || el.getAttribute('aria-label') || el.title || (img && img.alt)).slice(0, 90);
    const href = typeof el.href === 'string' && /^https?:/.test(el.href) ? el.href : '';
    if (!text && !href) continue;
    const key = text + '|' + href;
    if (keys.has(key)) continue;
    keys.add(key);
    out.push({el, text, href});
    if (out.length >= limit) break;
  }
  return out;
}
const UPLOAD_WORDS = /\b(subir|sube|upload|cargar|examinar|browse|adjuntar|attach|igo|kargatu|elegir archivos?|seleccionar archivos?|choose files?|select files?|a[nñ]adir archivos?)\b/;
function isUpload(el) {  // botones de subir archivos: solo abren el selector con un clic de verdad
  return (el.tagName === 'INPUT' && el.type === 'file') || !!el.querySelector('input[type=file]') ||
         /upload/i.test([...el.attributes].map(a => a.name + ' ' + (a.name === 'class' ? a.value : '')).join(' ')) ||
         UPLOAD_WORDS.test(N(el.innerText || el.value || el.getAttribute('aria-label') || el.title));
}
function pick(q) {
  const list = items(600);
  q = String(q).trim();
  if (/^\[?\d+\]?$/.test(q)) return list[parseInt(q.replace(/\D/g, ''), 10)] || null;
  if (/^https?:\/\//.test(q)) return list.find(it => it.href === q) || null;
  const n = N(q);
  let best = null, top = 0;
  for (const it of list) {
    const t = N(it.text);
    const s = t === n ? 3 : t.startsWith(n) ? 2 : t.includes(n) ? 1 : 0;
    if (s > top || (s && s === top && it.text.length < best.text.length)) { best = it; top = s; }
  }
  return best;
}
"""
_READ = "(() => {" + _LIB + """
  const list = items(%d).map((it, i) => '[' + i + '] ' + (it.text || '(sin texto)') +
    (it.href ? ' → ' + (it.href.length > 160 ? it.href.slice(0, 160) + '…' : it.href) : ''));
  // La zona principal con más texto: en Gemini Notebook el primer [role=main] es un selector de emojis oculto
  const mains = [...document.querySelectorAll('#region-main, main, [role=main]')];
  const best = mains.sort((a, b) => (b.innerText || '').length - (a.innerText || '').length)[0];
  const main = best && (best.innerText || '').length > 0.3 * (document.body.innerText || '').length ? best : document.body;
  const text = (main.innerText || '').replace(/[ \\t]+/g, ' ').replace(/\\n\\s*\\n+/g, '\\n').trim();
  return JSON.stringify({title: document.title, url: location.href, text: text.slice(0, %d), links: list});
})()""" % (LINKS_MAX, TEXT_MAX)
# _FIND marca el elemento elegido con una señal de un solo uso; _CLICK pulsa ESE elemento (no vuelve a buscar),
# y solo si sigue en la página con el mismo texto y enlace: lo que se pulsa es lo que se ha comprobado.
_FIND = "((q, mark) => {" + _LIB + """
  const it = pick(q);
  if (!it) return '';
  if (mark) it.el.setAttribute('data-jarvis-pick', mark);
  const el = it.el;
  return JSON.stringify({text: it.text, href: it.href, tag: el.tagName, type: el.type || '',
                         role: el.getAttribute('role') || '', upload: !it.href && isUpload(el)});
})(%s, %s)"""
# Botón de subir archivos de la página (sin objetivo en 'subir'): el del uploader o el que lo dice en su texto
_FIND_UPLOAD = "((mark) => {" + _LIB + """
  const list = items(600).filter(it => !it.href);
  const it = list.find(it => /upload/i.test([...it.el.attributes].map(a => a.name).join(' '))) ||
             list.find(it => isUpload(it.el));
  if (!it) return '';
  it.el.setAttribute('data-jarvis-pick', mark);
  return JSON.stringify({text: it.text, href: it.href, tag: it.el.tagName, type: it.el.type || '', role: ''});
})(%s)"""
# Dónde está en la pantalla (en puntos, con la y desde arriba) el elemento marcado, para un clic de verdad. Va con
# el zoom de la página y la altura de las barras de Chrome; hit: lo que hay en ese punto es él (nada lo tapa).
_POINT = """((mark) => {
  const el = document.querySelector('[data-jarvis-pick="' + mark + '"]');
  if (!el) return '';
  el.scrollIntoView({block: 'center', inline: 'center'});
  const r = el.getBoundingClientRect();
  const z = window.outerWidth / window.innerWidth;
  const x = r.left + r.width / 2, y = r.top + r.height / 2;
  const top = document.elementFromPoint(x, y);
  return JSON.stringify({sx: window.screenX + x * z, sy: window.screenY + window.outerHeight - window.innerHeight * z + y * z,
                         hit: !!top && (top === el || el.contains(top)), visible: document.visibilityState === 'visible'});
})(%s)"""
_UNMARK = "(m => { const el = document.querySelector('[data-jarvis-pick=\"' + m + '\"]'); " \
          "if (el) el.removeAttribute('data-jarvis-pick'); return 'ok'; })(%s)"
# Huella de la página: si no cambia tras pulsar por JavaScript, la web no ha hecho caso (pasa con lo que solo
# acepta gestos de verdad, como el botón de subir archivos de NotebookLM / Gemini Notebook o de Google Drive)
_PRINT = ("(() => location.href + '|' + document.querySelectorAll('*').length + '|' + "
          "document.documentElement.outerHTML.length)()")
# Cuántas ruedas o barras de «cargando» visibles hay (la web sigue procesando lo subido)
_BUSY = """(() => {
  const sel = '[role=progressbar], mat-spinner, mat-progress-spinner, mat-progress-bar, .mat-mdc-progress-spinner, ' +
              '.mdc-circular-progress, .spinner, .loading';
  let n = 0;
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect();
    if (r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden') n++;
  }
  for (const el of document.querySelectorAll('mat-icon, .material-icons, .google-symbols'))
    if (/^(progress_activity|autorenew|hourglass)/.test((el.textContent || '').trim()) && el.getBoundingClientRect().width > 0) n++;
  return String(n);
})()"""
# Cuántos de estos nombres de archivo salen ya en la página (para saber cuándo ha terminado de subirlos)
_SEEN = """((names) => {
  const t = (document.body.innerText || '').normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').toLowerCase();
  return String(names.filter(n => t.includes(n)).length);
})(%s)"""
_CLICK = "((mark, text, href) => {" + _LIB + """
  const el = document.querySelector('[data-jarvis-pick="' + mark + '"]');
  if (!el) return '';
  el.removeAttribute('data-jarvis-pick');
  const now = T(el.innerText || el.value || el.getAttribute('aria-label') || el.title ||
                (el.querySelector && el.querySelector('img') && el.querySelector('img').alt)).slice(0, 90);
  const link = typeof el.href === 'string' && /^https?:/.test(el.href) ? el.href : '';
  if (!el.isConnected || now !== text || link !== href) return 'changed';
  el.scrollIntoView({block: 'center'});
  // Enlaces que se abrirían en otra pestaña: en esta, para seguir leyéndolos aquí
  if (el.tagName === 'A' && link && el.target && el.target !== '_self') location.href = link;
  else el.click();
  return 'ok';
})(%s, %s, %s)"""
_DOWNLOAD = """((u) => {
  const a = document.createElement('a');
  a.href = u; a.download = ''; a.style.display = 'none';
  document.body.appendChild(a); a.click(); a.remove();
  return 'ok';
})(%s)"""
_GO = "location.href = %s; 'ok'"  # navegar desde la página: no trae Chrome delante (set URL sí)


# ---------------------------------------------------------------- AppleScript
# Una pestaña se señala por (id de ventana, id de pestaña), en texto. El id de la pestaña no cambia al navegar
# ni al arrastrarla a otra ventana; el de la ventana sí, por eso se busca cada vez (_locate).
Tab = tuple[str, str]
_IN_TAB = 'tell application "Google Chrome" to tell tab id (item 2 of argv) of window id (item 1 of argv) to '
_IF_RUNNING = 'if application "Google Chrome" is not running then return ""\n'  # nunca abrir Chrome al preguntar


def _osa(script: str, *args: str, timeout: int = 20) -> tuple[bool, str]:
    try:
        r = subprocess.run(["osascript", "-e", script, *args], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, "Chrome no responde."
    return r.returncode == 0, (r.stdout if r.returncode == 0 else r.stderr).strip()


def _windows() -> int:
    ok, out = _osa('if application "Google Chrome" is running then\n'
                   'tell application "Google Chrome" to return count of windows\nend if\nreturn 0', timeout=10)
    return int(out) if ok and out.isdigit() else 0


def _normal_windows() -> int:
    """Ventanas normales (no de incógnito: ahí no están sus sesiones y Jarvis no abre pestañas en ellas)."""
    ok, out = _osa('if application "Google Chrome" is running then\ntell application "Google Chrome"\n'
                   'set n to 0\nrepeat with c in windows\nif mode of c is "normal" then set n to n + 1\nend repeat\n'
                   'return n\nend tell\nend if\nreturn 0', timeout=10)
    return int(out) if ok and out.isdigit() else 0


def _running() -> bool:
    """¿Chrome abierto y con alguna ventana? (sin abrirlo si está cerrado)"""
    return _windows() > 0


def _front() -> tuple[str, int]:
    """(bundle id, pid) de la app que tiene delante el usuario. lsappinfo no pide permisos ni molesta a nadie."""
    try:
        asn = subprocess.run(["lsappinfo", "front"], capture_output=True, text=True, timeout=5).stdout.strip()
        out = subprocess.run(["lsappinfo", "info", "-only", "bundleid", "-only", "pid", asn],
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return "", 0
    bundle = re.search(r'"CFBundleIdentifier"="([^"]*)"', out)
    pid = re.search(r'"pid"\s*=\s*(\d+)', out)
    return (bundle.group(1) if bundle else ""), (int(pid.group(1)) if pid else 0)


def _give_back_focus(prev: tuple[str, int]) -> None:
    """Si Chrome se ha puesto delante (solo pasa al crear su primera ventana o sin JavaScript), le devuelve al
    usuario la app en la que estaba."""
    bundle, pid = prev
    if not pid or bundle == CHROME_ID:
        return
    end = time.time() + 0.8  # Chrome tarda un poco en ponerse delante: si se mira solo una vez, a veces se escapa
    while _front()[0] != CHROME_ID:
        if time.time() > end:
            return
        time.sleep(0.08)
    try:
        from AppKit import NSRunningApplication
        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if app is not None:
            app.activateWithOptions_(0)
            time.sleep(0.3)
    except Exception:  # noqa: BLE001
        pass
    if _front()[0] == CHROME_ID and bundle:
        subprocess.run(["open", "-b", bundle], capture_output=True)


def _ensure_window(prev: tuple[str, int]) -> str | None:
    """Chrome abierto y con alguna ventana, sin ponerlo delante. None si va bien; si no, el error."""
    if subprocess.run(["pgrep", "-xq", "Google Chrome"]).returncode != 0:
        subprocess.run(["open", "-g", "-j", "-a", "Google Chrome"], capture_output=True)  # oculto y detrás
        for _ in range(40):
            if _normal_windows():
                break
            time.sleep(0.25)
    if not _normal_windows():
        # Sin ventanas normales solo se puede crear una, y eso pone Chrome delante: se le devuelve la app enseguida
        ok, out = _osa('tell application "Google Chrome" to make new window')
        _give_back_focus(prev)
        if not ok:
            return f"Error: no he podido abrir Chrome ({out})."
    return None


def _worker_tab() -> Tab | None:
    """Los trabajadores del equipo (equipo.py) usan cada uno su propia ventana de Chrome, detrás de lo tuyo: no
    te llenan la ventana de pestañas y el botón de pantallas de la isla puede ponerlas en mosaico para verlos
    trabajar en directo. La ventana se crea una vez por trabajador y se reutiliza."""
    from . import tools
    h = _holder()
    slot = tools.worker_slot.get()
    saved = _worker_windows()
    if not h.get(WIN_KEY) and slot is not None:  # tras reiniciar Jarvis: la ventana que ya tenía
        h[WIN_KEY] = saved.get(str(slot.num))
    if wid := h.get(WIN_KEY):
        # Pestaña nueva en su ventana; como mucho 5 (las más viejas se cierran: no se acumulan)
        ok, out = _osa('on run argv\n' + _IF_RUNNING + 'tell application "Google Chrome"\n'
                       'repeat with w in windows\nif ((id of w) as text) is (item 1 of argv) then\n'
                       'set t to make new tab at end of tabs of w\n'
                       'repeat while (count of tabs of w) > 5\nclose tab 1 of w\nend repeat\n'
                       'return ((id of w) as text) & "|" & ((id of t) as text)\nend if\nend repeat\n'
                       'end tell\nreturn ""\nend run', str(wid), timeout=10)
        if ok and "|" in out:
            wid, tid = out.split("|", 1)
            return wid, tid
    # Una ventana nueva sale delante: la tuya vuelve enseguida a su sitio (y tu app, si no estabas en Chrome). Entre
    # dos teclas o clics de Jarvis, nunca en medio (tools.input_lock), para no quedarse con lo que esté escribiendo.
    with tools.input_lock:
        return _create_worker_window(h, slot, saved)


def _create_worker_window(h: dict, slot, saved: dict) -> Tab | None:
    prev = _front()
    ok, out = _osa(_IF_RUNNING + 'tell application "Google Chrome"\n'
                   'set prevW to missing value\n'
                   'repeat with c in windows\nif mode of c is "normal" and minimized of c is false then\n'
                   'set prevW to c\nexit repeat\nend if\nend repeat\n'
                   'set w to make new window\n'
                   'if prevW is not missing value then set index of prevW to 1\n'
                   'return ((id of w) as text) & "|" & ((id of active tab of w) as text)\nend tell')
    _give_back_focus(prev)
    if not ok or "|" not in out:
        return None
    wid, tid = out.split("|", 1)
    h[WIN_KEY] = wid
    if slot is not None:
        saved[str(slot.num)] = wid
        try:
            _WORKER_WINDOWS.write_text(json.dumps(saved))
        except OSError:
            pass
        threading.Timer(0.5, slot.equipo.cambio).start()  # la isla y la vista de pantallas: ya tiene ventana
    return wid, tid


def _worker_windows() -> dict[str, str]:
    try:
        return json.loads(_WORKER_WINDOWS.read_text())
    except (OSError, ValueError):
        return {}


def worker_window(state: dict) -> Tab | None:
    """(ventana, pestaña) donde trabaja ese trabajador ahora mismo, si su ventana sigue abierta."""
    wid, tid = state.get(WIN_KEY), state.get(TAB_KEY)
    if not wid:
        return None
    ok, out = _osa('on run argv\n' + _IF_RUNNING + 'tell application "Google Chrome"\n'
                   'repeat with w in windows\nif ((id of w) as text) is (item 1 of argv) then\n'
                   'return (id of w) as text\nend if\nend repeat\nend tell\nreturn ""\nend run',
                   str(wid), timeout=10)
    return (str(wid), str(tid or "")) if ok and out else None


def _new_tab(behind: bool) -> Tab | None:
    """Pestaña nueva en la ventana normal de delante (no incógnito ni minimizada si hay otra). Sin URL: con URL,
    Chrome se pondría delante. behind=True: el usuario está en Chrome, así que se le deja la pestaña que veía."""
    from . import tools
    if tools.worker_slot.get() is not None:
        return _worker_tab()
    ok, out = _osa('on run argv\n' + _IF_RUNNING + 'tell application "Google Chrome"\n'
                   'set w to missing value\n'
                   'repeat with c in windows\n'
                   'if mode of c is "normal" and minimized of c is false then\nset w to c\nexit repeat\nend if\n'
                   'end repeat\n'
                   'if w is missing value then\nrepeat with c in windows\n'
                   'if mode of c is "normal" then\nset w to c\nexit repeat\nend if\nend repeat\nend if\n'
                   'if w is missing value then return ""\n'
                   'set prevIdx to active tab index of w\n'
                   'set t to make new tab at end of tabs of w\n'
                   'if (item 1 of argv) is "detras" then set active tab index of w to prevIdx\n'
                   'return ((id of w) as text) & "|" & ((id of t) as text)\n'
                   'end tell\nend run', "detras" if behind else "delante")
    if not ok or "|" not in out:
        return None
    wid, tid = out.split("|", 1)
    return wid, tid


def _locate(tid: str | None) -> Tab | None:
    """(ventana, pestaña) de la pestaña con ese id, esté donde esté; None si ya no existe."""
    if not tid:
        return None
    ok, out = _osa('on run argv\n' + _IF_RUNNING + 'tell application "Google Chrome"\n'
                   'repeat with w in windows\nset ids to id of tabs of w\n'
                   'repeat with i from 1 to count of ids\n'
                   'if ((item i of ids) as text) is (item 1 of argv) then return ((id of w) as text) & "|" & (item 1 of argv)\n'
                   'end repeat\nend repeat\nend tell\nreturn ""\nend run', tid, timeout=10)
    if not ok or "|" not in out:
        return None
    wid, tid = out.split("|", 1)
    return wid, tid


def _active() -> Tab | None:
    """La pestaña que el usuario tiene delante (la activa de la ventana de delante)."""
    ok, out = _osa(_IF_RUNNING + 'tell application "Google Chrome"\nif (count of windows) = 0 then return ""\n'
                   'return ((id of front window) as text) & "|" & ((id of active tab of front window) as text)\n'
                   'end tell', timeout=10)
    if not ok or "|" not in out:
        return None
    wid, tid = out.split("|", 1)
    return wid, tid


def url_activa() -> str:
    """La dirección de la pestaña que el usuario tiene delante ('' si Chrome está cerrado o sin ventanas)."""
    tab = _active()
    return _state(tab)[1] if tab else ""


def _holder() -> dict:
    """Dónde se recuerda la pestaña de Jarvis: en el estado de cada cerebro (ventana, Telegram, tareas
    programadas: cada uno la suya, así no se pisan), o aquí si el backend no tiene."""
    from . import guard
    st = guard.turn_state.get()
    return st if st is not None else _FALLBACK


def _remember(tab: Tab, own: bool = False) -> None:
    """Esta es ahora la pestaña en la que se trabaja. own: la ha abierto Jarvis en esta petición, así que 'abrir'
    puede reutilizarla; una del usuario (leer 'activa') nunca, para no llevársela a otra web."""
    h = _holder()
    if own:
        h[REQ_KEY] = h.get("req")
    elif h.get(TAB_KEY) != tab[1]:
        h[REQ_KEY] = None
    h[TAB_KEY] = tab[1]


def new_request() -> None:
    """Para los backends sin estado por petición (API, OpenAI): marca que empieza otra petición."""
    _FALLBACK["req"] = time.time()


def _current(fallback_active: bool = False) -> Tab | None | str:
    """La pestaña en la que trabajar: la de Jarvis. GONE si la tenía y el usuario la ha cerrado; sin ninguna,
    None (o, si fallback_active, la que tiene delante el usuario: solo para leer, nunca para pulsar)."""
    tid = _holder().get(TAB_KEY)
    if tid:
        return _locate(tid) or GONE
    return _active() if fallback_active else None


class _NoJS(Exception):
    pass


def _js(code: str, tab: Tab, timeout: int = 20) -> str:
    ok, out = _osa('on run argv\nwith timeout of 15 seconds\n' + _IN_TAB + 'return execute javascript (item 3 of argv)\n'
                   'end timeout\nend run', *tab, code, timeout=timeout)
    if not ok:
        if "JavaScript" in out and "Apple" in out:
            raise _NoJS
        raise RuntimeError(out)
    return "" if out == "missing value" else out


def _state(tab: Tab) -> tuple[bool, str]:
    """(cargando, URL) de esa pestaña. Chrome lo sabe aunque la pestaña esté detrás o la ventana tapada."""
    ok, out = _osa('on run argv\n' + _IN_TAB + 'return (loading as text) & "|" & URL\nend run', *tab, timeout=10)
    loading, _, url = out.partition("|")
    return (not ok or loading == "true"), url


def _wait(tab: Tab, timeout: float = 25) -> None:
    """Hasta que la página termina de cargar y deja de redirigir (los inicios de sesión saltan varias veces)."""
    time.sleep(0.5)
    end, last = time.time() + timeout, None
    while time.time() < end:
        loading, url = _state(tab)
        if not loading and url == last:
            break
        last = None if loading else url
        time.sleep(0.4)


def _set_url(tab: Tab, url: str, prev: tuple[str, int]) -> str | None:
    """Sin JavaScript solo se puede navegar con set URL, que pone Chrome delante: se le devuelve la app enseguida.
    Nunca en medio de las teclas o clics de Jarvis (tools.input_lock): si no, lo que escribía acababa en Chrome."""
    from . import tools
    with tools.input_lock:
        now = _front()
        prev = now if now[0] != CHROME_ID else prev  # la app que está delante justo ahora
        ok, out = _osa('on run argv\ntell application "Google Chrome" to set URL of tab id (item 2 of argv) of window '
                       'id (item 1 of argv) to (item 3 of argv)\nend run', *tab, url)
        _give_back_focus(prev)
    return None if ok else f"Error: no he podido abrir la dirección en Chrome ({out})."


def _go(tab: Tab, url: str, prev: tuple[str, int], fresh: bool = False) -> str | None:
    """Lleva la pestaña a esa dirección. fresh: pestaña recién creada (si su página de inicio no deja usar
    JavaScript, set URL); en una ya usada, el RuntimeError sube para abrir otra."""
    try:
        _js(_GO % json.dumps(url), tab)
    except _NoJS:
        return _set_url(tab, url, prev)
    except RuntimeError:
        if not fresh:
            raise
        return _set_url(tab, url, prev)
    return None


def _close_tab(tab: Tab) -> None:
    _osa('on run argv\n' + _IF_RUNNING + _IN_TAB + 'close\nend run', *tab, timeout=10)


def _history_files() -> list[Path]:
    """El historial de cada perfil de Chrome."""
    return list(CHROME_DIR.glob("*/History"))


def _show(tab: Tab, prev: tuple[str, int]) -> str:
    """Si el usuario no está en Chrome, la pestaña de Jarvis pasa a ser la activa de su ventana (sin traer Chrome
    delante): cuando vaya a Chrome, la ve. Si está usando Chrome, se queda detrás para no cambiarle lo que ve."""
    if CHROME_ID in (prev[0], _front()[0]):
        return "\n(El usuario está usando Chrome: esta página está en otra pestaña, sin cambiarle la que ve.)"
    _osa('on run argv\n' + _IF_RUNNING + 'tell application "Google Chrome"\nset w to window id (item 1 of argv)\n'
         'set ids to id of tabs of w\nrepeat with i from 1 to count of ids\n'
         'if ((item i of ids) as text) is (item 2 of argv) then\nset active tab index of w to i\nreturn "ok"\nend if\n'
         'end repeat\nend tell\nreturn ""\nend run', *tab, timeout=10)
    return ""


# ---------------------------------------------------------------- acciones
def _read(tab: Tab) -> str:
    try:
        raw = _js(_READ, tab)
    except _NoJS:
        return f"{NO_JS}\nLa pestaña está en {_state(tab)[1]}."
    if not raw:  # a mitad de cargar la página aún no responde
        _wait(tab, timeout=8)
        raw = _js(_READ, tab)
    if not raw:
        return f"Error: la página aún no responde; la pestaña está en {_state(tab)[1]}. Prueba 'leer' otra vez."
    page = json.loads(raw)
    links = "\n".join(page["links"]) or "(ninguno)"
    return (f"Página: {page['title']}\nURL: {page['url']}\n\n{page['text'] or '(sin texto)'}\n\n"
            f"Enlaces y botones (usa el número con pulsar o descargar):\n{links}")


def leer(objetivo: str = "") -> str:
    """La pestaña de Jarvis; con objetivo 'activa', la que tiene delante el usuario (y pasa a ser la de Jarvis)."""
    if objetivo.strip().lower() in _ACTIVE:
        if not (tab := _active()):
            return CLOSED
        _remember(tab)
    else:
        tab = _current(fallback_active=True)  # sin pestaña propia, leer la que tiene delante no cambia nada
        if tab == GONE:
            return GONE
        if not tab:
            return CLOSED
    return _read(tab)  # type: ignore[arg-type]


def abrir(url: str) -> str:
    """En la pestaña de Jarvis si ya abrió una en esta petición (no se acumulan); si no, en una nueva."""
    url = url.strip()
    if not re.match(r"^https?://", url, re.I):
        return "Error: para abrir dame una dirección que empiece por http:// o https://."
    prev = _front()
    if err := _ensure_window(prev):
        return err
    h = _holder()
    same_request = h.get(TAB_KEY) and h.get("req") is not None and h.get(REQ_KEY) == h.get("req")
    tab = _locate(h.get(TAB_KEY)) if same_request else None
    if tab:
        try:
            if err := _go(tab, url, prev):
                return err
        except RuntimeError:  # está en una página que no deja usar JavaScript (un PDF…): en otra nueva
            tab = None
    if not tab:
        if not (tab := _new_tab(behind=prev[0] == CHROME_ID)):
            return "Error: Chrome no tiene ninguna ventana donde abrir una pestaña."
        if err := _go(tab, url, prev, fresh=True):
            return err
    _remember(tab, own=True)
    _wait(tab)
    note = _show(tab, prev)
    return _read(tab) + note


def _norm(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()


def _chrome_pid() -> int:
    out = subprocess.run(["pgrep", "-x", "Google Chrome"], capture_output=True, text=True).stdout.split()
    return int(out[0]) if out else 0


def _to_front(tab: Tab) -> bool:
    """Chrome delante con la pestaña de Jarvis a la vista (para un clic de verdad hace falta verla). Es usar la
    pantalla: va por turnos con Jarvis y los agentes (equipo.coger_pantalla)."""
    from . import tools
    if (slot := tools.worker_slot.get()) is not None:
        if not slot.coger_pantalla():
            return False
    elif tools.equipo_actual is not None and not tools.equipo_actual.coger_pantalla(tools.equipo_actual.turno_principal):
        return False
    _osa('on run argv\ntell application "Google Chrome"\nset w to window id (item 1 of argv)\n'
         'set ids to id of tabs of w\nrepeat with i from 1 to count of ids\n'
         'if ((item i of ids) as text) is (item 2 of argv) then set active tab index of w to i\nend repeat\n'
         'if minimized of w then set minimized of w to false\nset index of w to 1\nactivate\nend tell\nend run',
         *tab, timeout=10)
    end = time.time() + 4
    while time.time() < end:
        if _front()[0] == CHROME_ID:
            time.sleep(0.4)  # que acabe de dibujarse antes de medir
            return True
        time.sleep(0.15)
    return False


def _real_click(tab: Tab, mark: str) -> str | None:
    """Clic de verdad con el ratón en el elemento marcado, sin capturas: su sitio en la pantalla sale de la propia
    página. Trae Chrome delante con la pestaña a la vista. None si lo ha pulsado; si no, el motivo."""
    from . import tools
    if tools._background():
        return ("el usuario ha pedido segundo plano y esta web solo hace caso a un clic de verdad (con Chrome "
                "delante); díselo en una frase")
    if not _to_front(tab):
        return "no he podido traer Chrome delante"
    raw = _js(_POINT % json.dumps(mark), tab)
    if not raw:
        return "el botón ya no está en la página"
    time.sleep(0.3)  # tras desplazarlo a la vista, otra medida ya quieta
    p = json.loads(_js(_POINT % json.dumps(mark), tab) or raw)
    if not p["visible"]:
        return "la pestaña no se ve en la pantalla"
    if not p["hit"]:
        return "hay algo encima del botón (un aviso o una ventana de la web) que lo tapa"
    return tools.click_at(float(p["sx"]), float(p["sy"]))


def _opened_panel(wait: float) -> bool:
    from . import tools
    pid = _chrome_pid()
    return bool(pid and tools._wait_for(lambda: tools._find_open_panel([pid]), wait))


_TOGGLES = ("checkbox", "radio", "switch")  # pulsarlos dos veces los dejaría como estaban


def pulsar(objetivo: str) -> str:
    if not objetivo.strip():
        return "Error: dime qué pulsar: el número [n] de 'leer' o el texto del enlace o botón."
    tab = _current()  # solo en su pestaña: nunca en la del usuario sin que haya pedido trabajar en ella
    if tab == GONE:
        return GONE
    if not tab:
        return NO_TAB if _running() else CLOSED
    prev, mark = _front(), secrets.token_hex(8)
    try:
        raw = _js(_FIND % (json.dumps(objetivo), json.dumps(mark)), tab)  # type: ignore[arg-type]
        if not raw:
            return f"Error: no veo ningún enlace ni botón «{objetivo}» en la página. Usa 'leer' para ver cuáles hay."
        target = json.loads(raw)
        name = target["text"] or target["href"]
        if DANGER.search(_norm(name)) and not CONFIG.auto_approve:
            from .tools import STOPPED, ask_confirm, stop_requested
            host = urllib.parse.urlparse(_state(tab)[1]).netloc or "la web"  # type: ignore[arg-type]
            _LOCK.release()  # mientras espera tu respuesta, Telegram o una tarea programada pueden usar Chrome
            try:
                ok = ask_confirm(f"Jarvis quiere pulsar «{name}» en {host}.\n¿Permitir?")
            finally:
                _LOCK.acquire()
            if not ok:
                return "El usuario no lo ha permitido. No lo pulses; pregúntale qué quiere."
            if stop_requested():
                return STOPPED
        if target.get("upload"):
            # Un botón de subir archivos no abre el selector con el clic de JavaScript: con el ratón de verdad
            return f"{_upload_click(tab, mark, name)}\n\n{_read(tab)}"  # type: ignore[arg-type]
        before = _files()
        print_before = _js(_PRINT, tab)  # type: ignore[arg-type]
        clicked = _js(_CLICK % (json.dumps(mark), json.dumps(target["text"]), json.dumps(target["href"])),
                      tab)  # type: ignore[arg-type]
        if clicked != "ok":
            return (f"Error: el enlace «{objetivo}» ha cambiado o desaparecido de la página; no lo he pulsado. Usa "
                    "'leer' otra vez.")
        _wait(tab)  # type: ignore[arg-type]
        time.sleep(0.8)
        note = ""
        toggle = target.get("type", "").lower() in _TOGGLES or target.get("role", "").lower() in _TOGGLES
        if not toggle and not set(_files()) - set(before) and _js(_PRINT, tab) == print_before:  # type: ignore[arg-type]
            # La web no ha hecho caso al clic por JavaScript (solo acepta gestos de verdad): con el ratón
            note = _fallback_click(tab, objetivo)  # type: ignore[arg-type]
    except _NoJS:
        return NO_JS
    got = _new_download(before, wait=2)
    if got:
        note += f"(Al pulsarlo se ha descargado {got}.)\n"
    return f"He pulsado «{name}».\n{note}\n{_read(tab)}{_show(tab, prev)}"  # type: ignore[arg-type]


def _upload_click(tab: Tab, mark: str, name: str) -> str:
    err = _real_click(tab, mark)
    _js(_UNMARK % json.dumps(mark), tab)
    if err:
        return f"Error: «{name}» es un botón de subir archivos y no he podido pulsarlo con el ratón: {err}."
    if _opened_panel(6.0):
        return (f"He pulsado «{name}» con el ratón de verdad y se ha abierto el selector de archivos «Abrir»: llama "
                "ya a choose_files con las rutas (la próxima vez, chrome 'subir' con `archivos` lo hace todo junto).")
    return (f"He pulsado «{name}» con el ratón de verdad, pero no se ha abierto el selector de archivos (quizá abre "
            "un menú: mira la página y elige ahí la opción de subir desde el ordenador con chrome 'subir').")


def _fallback_click(tab: Tab, objetivo: str) -> str:
    """Segundo intento con un clic de verdad cuando el de JavaScript no ha cambiado nada en la página."""
    mark = secrets.token_hex(8)
    if not _js(_FIND % (json.dumps(objetivo), json.dumps(mark)), tab):
        return ""
    err = _real_click(tab, mark)
    if err:
        _js(_UNMARK % json.dumps(mark), tab)
        return f"(El clic por JavaScript no hizo nada y con el ratón tampoco he podido: {err}.)\n"
    _js(_UNMARK % json.dumps(mark), tab)
    if _opened_panel(3.0):
        return ("(El clic por JavaScript no hizo nada; lo he pulsado con el ratón de verdad y se ha abierto el "
                "selector de archivos «Abrir»: llama ya a choose_files con las rutas.)\n")
    _wait(tab)
    return "(El clic por JavaScript no hizo nada; lo he pulsado con el ratón de verdad.)\n"


def subir(objetivo: str, archivos: list[str] | None) -> str:
    """Sube archivos del Mac a la web de su pestaña: pulsa con el ratón de verdad el botón de subir (las webs no
    abren el selector con un clic de JavaScript, ni aceptan archivos soltados por JavaScript: lo comprobé el
    19/10/2026 en NotebookLM), elige los archivos con choose_files y espera a que salgan en la página."""
    from . import tools
    paths = [str(Path(p).expanduser()) for p in (archivos or []) if str(p).strip()]
    if not paths:
        return "Error: dime en `archivos` las rutas de los archivos que hay que subir."
    if missing := [p for p in paths if not Path(p).is_file()]:
        return f"Error: estos no son archivos (o no existen): {', '.join(missing[:5])}."
    tab = _current()
    if tab == GONE:
        return GONE
    if not tab:
        return NO_TAB if _running() else CLOSED
    try:
        if _opened_panel(0):
            return tools.PANEL_BLIND
        name = ""
        # Dos intentos: el botón pedido (o el de subir que se vea) y, si ese solo abría un diálogo o un menú
        # («Añadir fuentes»), el botón de subir que haya aparecido dentro
        for attempt in range(3):
            if attempt and _opened_panel(0):  # el clic anterior lo abrió tarde
                break
            mark = secrets.token_hex(8)
            raw = ""
            if objetivo.strip() and attempt == 0:
                raw = _js(_FIND % (json.dumps(objetivo), json.dumps(mark)), tab)  # type: ignore[arg-type]
                if raw and not json.loads(raw).get("upload"):
                    up = secrets.token_hex(8)  # ese no es de subir: si ya se ve el de subir, ese
                    if alt := _js(_FIND_UPLOAD % json.dumps(up), tab):  # type: ignore[arg-type]
                        _js(_UNMARK % json.dumps(mark), tab)  # type: ignore[arg-type]
                        raw, mark = alt, up
            if not raw:
                raw = _js(_FIND_UPLOAD % json.dumps(mark), tab)  # type: ignore[arg-type]
            if not raw:
                if attempt:
                    break
                return (f"Error: no veo el botón de subir{f' «{objetivo}»' if objetivo.strip() else ''} en la "
                        "página. Usa 'leer' para ver los botones.")
            found = json.loads(raw)
            again = attempt and found["text"] == name  # el mismo botón otra vez: ahora con el ratón de verdad
            name = found["text"]
            if found.get("upload") or again:
                err = _real_click(tab, mark)  # type: ignore[arg-type]
            else:  # abre un diálogo o un menú: con JavaScript basta, sin traer Chrome delante
                err = None if _js(_CLICK % (json.dumps(mark), json.dumps(found["text"]), json.dumps(found["href"])),
                                  tab) == "ok" else "ha cambiado en la página"  # type: ignore[arg-type]
            _js(_UNMARK % json.dumps(mark), tab)  # type: ignore[arg-type]
            if err:
                return f"Error: no he podido pulsar «{name}»: {err}."
            if _opened_panel(6.0 if found.get("upload") or again else 1.5):
                break
            time.sleep(1.5)  # que el diálogo termine de abrirse: un clic a mitad de la animación no cuenta
    except _NoJS:
        return NO_JS
    if not _opened_panel(0.5):
        return (f"Error: he pulsado «{name}» pero no se ha abierto el selector de archivos. Usa 'leer' para ver qué "
                "ha pasado (quizá hay que elegir antes una opción de subir desde el ordenador) y vuelve a llamar a "
                "'subir' con ese botón.")
    chosen = tools.choose_files(paths)
    if chosen.startswith("Error"):
        return chosen
    return _after_upload(tab, paths, f"He pulsado «{name}» con el ratón y he elegido {len(paths)} archivos en el "
                                     "selector.")  # type: ignore[arg-type]


def _after_upload(tab: Tab, paths: list[str], done: str) -> str:
    """Tras darle los archivos a la web: espera a que salgan en la página y a que termine de procesarlos."""
    from . import tools
    # Espera a que la web muestre los archivos (cada uno por su nombre, con o sin extensión)
    stems = list({_norm(Path(p).stem)[:40] for p in paths})
    seen, last, still, end = 0, -1, 0, time.time() + min(60 + 10 * len(paths), 300)
    while time.time() < end and not tools.stop_requested():
        try:
            seen = int(_js(_SEEN % json.dumps(stems), tab) or 0)  # type: ignore[arg-type]
        except (RuntimeError, ValueError):
            seen = 0
        if seen >= len(stems):
            break
        still = still + 1 if seen == last else 0
        if seen and still >= 20:  # 20 s sin que salga ninguno más
            break
        last = seen
        time.sleep(1)
    # Y a que deje de procesarlos (ruedas de «cargando»): generar algo con fuentes a medio procesar (un resumen de
    # NotebookLM…) las dejaría fuera. El 19/10/2026 el vídeo se lanzó con 2 de 17 fuentes listas.
    busy, quiet, end = 0, 0, time.time() + min(90 + 8 * len(paths), 420)
    while time.time() < end and not tools.stop_requested():
        try:
            busy = int(_js(_BUSY, tab) or 0)  # type: ignore[arg-type]
        except (RuntimeError, ValueError):
            busy = 0
        quiet = quiet + 1 if busy == 0 else 0
        if quiet >= 4:
            break
        time.sleep(1)
    state = ("y la web ya ha terminado de procesarlos" if busy == 0 else
             f"pero la web aún muestra {busy} indicadores de «cargando»: espera (chrome 'leer' dentro de un rato) "
             "antes de generar nada con ellos")
    return (f"{done} En la página ya salen {seen} de {len(stems)} por su nombre (algunas webs los renombran), "
            f"{state}.\n\n{_read(tab)}")


def _files() -> dict[str, float]:
    try:
        return {p.name: p.stat().st_mtime for p in DOWNLOADS.iterdir()}
    except OSError:
        return {}


def _new_download(before: dict[str, float], wait: float) -> str | None:
    """Ruta del archivo nuevo de Descargas, ya terminado; None si no aparece ninguno en `wait` segundos
    (si hay una descarga en curso, espera a que acabe: hasta 3 minutos)."""
    from .tools import stop_requested
    start, sizes = time.time(), {}
    while True:
        now = _files()
        new = [n for n in now if not n.startswith(".") and n not in before]  # solo archivos nuevos, no tocados
        partial = [n for n in new if n.endswith((".crdownload", ".download", ".part", ".tmp"))]
        done = [n for n in new if n not in partial]
        limit = 180 if partial else max(wait, 20) if done else wait  # siempre acaba, aunque un archivo no pare
        if time.time() - start > limit or stop_requested():
            return None
        if done and not partial:
            path = DOWNLOADS / max(done, key=lambda n: now[n])
            size = path.stat().st_size if path.exists() else -1
            if sizes.get(path) == size:  # tamaño estable: terminado
                return str(path)
            sizes[path] = size
        time.sleep(0.5)


def descargar(objetivo: str) -> str:
    objetivo = objetivo.strip()
    if not objetivo:
        return "Error: dime qué descargar: el número [n] de 'leer', el texto del enlace o su dirección."
    url = objetivo if re.match(r"^https?://", objetivo, re.I) else ""
    tab = _current()
    if not url:
        if tab == GONE:
            return GONE
        if not tab:
            return NO_TAB if _running() else CLOSED
        try:
            raw = _js(_FIND % (json.dumps(objetivo), "null"), tab)  # type: ignore[arg-type]
        except _NoJS:
            return NO_JS
        if not raw or not json.loads(raw)["href"]:
            return f"Error: no veo ningún enlace «{objetivo}» con un archivo. Usa 'leer' para ver cuáles hay."
        url = json.loads(raw)["href"]
    before, prev = _files(), _front()
    side: Tab | None = None
    try:
        if not isinstance(tab, tuple):
            raise _NoJS
        if urllib.parse.urlparse(_state(tab)[1]).netloc != urllib.parse.urlparse(url).netloc:
            raise _NoJS
        _js(_DOWNLOAD % json.dumps(url), tab)  # con tu sesión de esa web, sin moverse de la página
    except (_NoJS, RuntimeError):
        # En una pestaña aparte, detrás: si no resulta ser una descarga, no se pierde la página que había
        if err := _ensure_window(prev):
            return err
        if not (side := _new_tab(behind=True)):
            return "Error: Chrome no tiene ninguna ventana donde abrir una pestaña."
        if err := _go(side, url, prev, fresh=True):
            return err
    got = _new_download(before, wait=15)
    if got:
        if side:  # la pestaña aparte se ha quedado vacía: fuera
            _close_tab(side)
        size = Path(got).stat().st_size
        human = f"{size / 1e6:.1f} MB" if size >= 1e6 else f"{max(1, size // 1000)} KB"
        return f"Descargado en {got} ({human})."
    where = side or (tab if isinstance(tab, tuple) else None)
    if side:
        _remember(side, own=True)  # no era una descarga sino una página: ahora es la pestaña en la que se trabaja
    now = _state(where)[1] if where else "?"
    how = " (la he abierto en una pestaña)" if side else ""
    return (f"Error: no ha empezado ninguna descarga{how}; la pestaña está en {now}. Usa 'leer' para ver si es una "
            "página con el enlace al archivo.")


def historial(texto: str) -> str:
    """Webs visitadas en Chrome (todos los perfiles) que contienen todas las palabras, las recientes primero."""
    words = [w for w in re.findall(r"\w+", texto.lower()) if len(w) > 1][:6]
    if not words:
        return "Error: dime qué buscar en el historial (p. ej. «banco», «campus virtual»)."
    where = " AND ".join("(lower(url) LIKE ? OR lower(title) LIKE ?)" for _ in words)
    params = [p for w in words for p in (f"%{w}%", f"%{w}%")]
    rows: list[tuple[str, str, int, int]] = []
    for db in _history_files():
        tmp = WORK_DIR / f"chrome-historial-{db.parent.name}.db"  # Chrome lo tiene bloqueado: una copia
        try:
            shutil.copy2(db, tmp)
            con = sqlite3.connect(f"file:{tmp}?mode=ro", uri=True)
            rows += con.execute(f"SELECT url, title, visit_count, last_visit_time FROM urls WHERE {where} "
                                "AND length(url) < 300 ORDER BY last_visit_time DESC LIMIT 60", params).fetchall()
            con.close()
        except (OSError, sqlite3.Error):
            continue
        finally:
            tmp.unlink(missing_ok=True)
    noise = re.compile(r"oauth|callback|login\.microsoftonline|accounts\.google|[?&](code|state|token)=", re.I)
    seen, out = set(), []
    for url, title, visits, last in sorted(rows, key=lambda r: -r[3]):
        key = url.split("#")[0]
        if key in seen or noise.search(url):
            continue
        seen.add(key)
        when = dt.datetime(1601, 1, 1) + dt.timedelta(microseconds=last)
        out.append(f"- {title or '(sin título)'} — {key} ({visits} visitas, última el {when:%d/%m/%Y})")
        if len(out) >= 12:
            break
    return "\n".join(out) if out else f"No encuentro «{texto}» en el historial de Chrome."


def run(action: str, objetivo: str = "", archivos: list[str] | None = None) -> str:
    a = (action or "").lower().strip()
    with _LOCK:
        from .tools import STOPPED, stop_requested
        if stop_requested():  # «para» mientras esperaba su turno
            return STOPPED
        if a == "abrir":
            return abrir(objetivo)
        if a == "leer":
            return leer(objetivo)
        if a == "pulsar":
            return pulsar(objetivo)
        if a == "descargar":
            return descargar(objetivo)
        if a == "historial":
            return historial(objetivo)
        if a == "subir":
            return subir(objetivo, archivos)
    return "Error: acciones válidas: abrir, leer, pulsar, subir, descargar, historial."


def _use_cdp() -> None:
    """Windows: lo que habla con Chrome pasa a ser lo de cdp.py (DevTools, con su propio Chrome); la lógica de leer,
    pulsar, descargar y el historial de aquí sigue igual."""
    from . import cdp
    globals().update({name: getattr(cdp, name) for name in cdp.OVERRIDES})
    cdp.envolver(globals())  # con la extensión de Jarvis: 'abrir' elige el perfil de Chrome de cada web


if sys.platform == "win32":
    _use_cdp()

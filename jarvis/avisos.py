"""Avisos: Jarvis te escribe (Telegram), te notifica y te lo dice en voz alta a la hora indicada.

En Windows, con un iPhone dado de alta en la web móvil, los avisos van SOLO ahí y solo los importantes (sin «en
15 min…» ni el resumen del día): ver solo_movil y avisar_importante.

- Avisos programados: «avísame mañana a las 9 de que envíe el trabajo» → ~/.jarvis/avisos.json.
- Tareas programadas (kind «tarea»): a la hora indicada Jarvis HACE la orden él solo («todos los días a
  las 8 dime el tiempo») y te cuenta el resultado por el mismo camino.
- Una tarea puede llevar documentos de base (`files`: PDF, Word, texto…): su contenido va con la orden cada vez
  que toca, así Jarvis trabaja siempre con ese material delante.
- El Mac y Windows comparten este archivo (compartido.py). Cada aviso o tarea puede ser de un sistema
  (`sistema`: "mac" o "windows", lo que solo se puede hacer allí) o de cualquiera (sin `sistema`): lo hace el
  Jarvis que esté encendido. Los de otro sistema aquí ni se tocan: los hará aquel cuando se encienda.
- Unos y otros pueden repetirse: diario, laborables, fines de semana, semanal, mensual o cada X minutos.
- Vigilante del calendario: unos minutos antes de cada evento (incluidos los que se repiten)
  te avisa por el mismo camino.

Solo un proceso de Jarvis hace de «avisador» a la vez (candado en ~/.jarvis/avisador.lock), así
no llegan mensajes repetidos aunque tengas abiertas la ventana y el bot de Telegram.
"""
from __future__ import annotations

import calendar
import datetime as dt
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from typing import Any, Callable

from rich.console import Console

from . import idiomas
from .config import CONFIG, DATA_DIR, leer_texto

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

console = Console()
FILE = DATA_DIR / "avisos.json"
_FILE_LOCK = DATA_DIR / "avisos.json.lock"
_OWNER_LOCK = DATA_DIR / "avisador.lock"
CALENDAR_LEAD_MIN = 15      # cuántos minutos antes de un evento avisa
CALENDAR_EVERY_S = 120      # cada cuánto mira el calendario
LATE_LIMIT = dt.timedelta(hours=12)  # un aviso que se pasó con Jarvis cerrado aún llega si no es muy viejo
TASK_LATE_LIMIT = dt.timedelta(hours=1)  # una tarea, no: «pon música a las 7» a mediodía ya no tiene sentido
MIN_EVERY = 1  # «cada X minutos»: el que quieras (1 min como poco: el bucle mira cada 15 s)

WEEKDAYS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
REPEATS = {"": "", "diario": "todos los días", "laborables": "de lunes a viernes",
           "fines_de_semana": "los fines de semana", "semanal": "cada semana", "mensual": "cada mes",
           "intervalo": "cada {every} min"}
_REPEAT_DAYS = {"diario": list(range(7)), "laborables": [0, 1, 2, 3, 4], "fines_de_semana": [5, 6]}
_DAY_LETTERS = {"l": 0, "m": 1, "x": 2, "j": 3, "v": 4, "s": 5, "d": 6}

# Este sistema, para los avisos y tareas que solo se pueden hacer en uno (`sistema` del aviso)
SISTEMA = "windows" if sys.platform == "win32" else "mac" if sys.platform == "darwin" else sys.platform
SISTEMAS = {"mac": "el Mac", "windows": "Windows"}

# Las tareas programadas que manejan la pantalla van de una en una: si coinciden, una espera a la otra (dos
# Claudes haciendo clic a la vez se pisan, y una grabación de pantalla saldría con otra app delante).
TASK_LOCK = threading.Lock()

# Lo que recibe Claude cuando toca una tarea programada (tú puedes no estar delante)
TASK_PROMPT = ("(Tarea programada: el usuario te dejó encargado esto para ahora y puede que no esté delante. "
               "Hazlo sin hacerle preguntas y al final cuéntale el resultado en una o dos frases.)\n{text}")

FILES_MAX = 60_000       # caracteres de documentos que van enteros con la orden
FILE_MAX = 40_000        # y de cada uno; los más largos se dejan en un .txt para que los lea con read_file


def files_context(files: list[str] | None) -> str:
    """El contenido de los documentos de base de una tarea (PDF, Word, Markdown, texto…), para ir con la orden.
    Los cortos van enteros; de los largos va el principio y la ruta de su texto completo."""
    if not files:
        return ""
    from pathlib import Path

    from . import proyectos
    from .config import WORK_DIR
    parts, used = [], 0
    for raw in files:
        path = Path(raw).expanduser()
        if not path.exists():
            parts.append(f"### {path.name}\n(No encuentro este documento en {path}.)")
            continue
        try:
            text = (proyectos._extraer(path) or "").strip()
        except Exception as e:  # noqa: BLE001  un documento ilegible no tumba la tarea
            text = ""
            console.print(f"[yellow]No pude leer {path.name}: {e}[/]")
        if not text:
            parts.append(f"### {path.name}\n(No tiene texto que se pueda leer —¿escaneado o una imagen?—. Está en {path}.)")
            continue
        room = min(FILE_MAX, FILES_MAX - used)
        if len(text) <= room:
            parts.append(f"### {path.name}\n{text}")
            used += len(text)
        else:
            full = WORK_DIR / f"tarea-{path.stem}.txt"
            full.write_text(text, encoding="utf-8")
            head = text[:max(0, min(room, 6000))]
            used += len(head)
            parts.append(f"### {path.name}\n(Documento largo: aquí va solo el principio. El texto completo está en "
                         f"{full}: léelo con read_file antes de trabajar.)\n{head}")
    return ("\n\nDOCUMENTOS DE BASE DE ESTA TAREA (te los dejó el usuario con la tarea; trabaja a partir de ellos):\n\n"
            + "\n\n".join(parts))


def task_prompt(text: str, model: str = "", files: list[str] | None = None) -> str:
    """Lo que recibe Claude; si la tarea tiene su modelo, va en la cabecera (modelos.pedido lo lee); si tiene
    documentos de base, su contenido va detrás de la orden."""
    prompt = TASK_PROMPT.format(text=text) + files_context(files)
    return prompt.replace("(Tarea programada", f"(Tarea programada con el modelo {model}", 1) if model else prompt


def de_aqui(a: dict[str, Any]) -> bool:
    """¿Lo hace este Jarvis? Los de cualquier sistema, sí; los marcados para el otro, no."""
    return not a.get("sistema") or a["sistema"] == SISTEMA


# ---------------------------------------------------------------- almacén
def _lock(f: Any, wait: bool = True) -> None:
    """Candado de archivo entre procesos de Jarvis. Sin `wait`, OSError si ya lo tiene otro."""
    if sys.platform == "win32":
        f.seek(0)  # en Windows se bloquea un byte del archivo
        msvcrt.locking(f.fileno(), msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
    else:
        fcntl.flock(f, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(f: Any) -> None:
    if sys.platform == "win32":
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(f, fcntl.LOCK_UN)


class _Store:
    """Lee y escribe avisos.json con candado de archivo (varios procesos de Jarvis pueden tocarlo)."""

    def __enter__(self) -> dict[str, Any]:
        self._lock = open(_FILE_LOCK, "w")
        _lock(self._lock)
        try:
            self.data = json.loads(leer_texto(FILE)) if FILE.exists() else {}
        except ValueError:
            self.data = {}
        self.data.setdefault("avisos", [])
        self.data.setdefault("anunciados", [])
        return self.data

    def __exit__(self, *exc: Any) -> None:
        if exc[0] is None:
            tmp = FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, FILE)
        _unlock(self._lock)
        self._lock.close()


def parse_days(days: str | list[int] | None) -> list[int]:
    """«lunes, jueves» o «L,X» → [0, 2]; vacío → []."""
    if isinstance(days, list):
        return sorted({int(d) % 7 for d in days})
    out = set()
    for word in (days or "").replace(" y ", ",").replace(";", ",").split(","):
        w = word.strip().lower().replace("miercoles", "miércoles").replace("sabado", "sábado")
        if not w:
            continue
        i = _DAY_LETTERS.get(w, next((n for n, name in enumerate(WEEKDAYS) if name.startswith(w)), None))
        if i is None:
            raise ValueError(f"no entiendo el día «{word.strip()}»")
        out.add(i)
    return sorted(out)


def _next(a: dict[str, Any], after: dt.datetime) -> dt.datetime | None:
    """Siguiente vez que toca un aviso que se repite, estrictamente después de `after` (None = no se repite)."""
    rep = a.get("repeat") or ""
    if not rep:
        return None
    t = dt.datetime.fromisoformat(a["when"])
    if rep == "intervalo":
        step = dt.timedelta(minutes=max(MIN_EVERY, int(a.get("every_minutes") or 60)))
        return t + step * max(1, (after - t) // step + 1)
    if rep == "mensual":
        day, y, m = int(a.get("day") or t.day), t.year, t.month  # el día 31 vuelve a ser 31 tras un mes corto
        while True:
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
            cand = t.replace(year=y, month=m, day=min(day, calendar.monthrange(y, m)[1]))
            if cand > after:
                return cand
    days = _REPEAT_DAYS.get(rep) or a.get("days") or [t.weekday()]
    cand = max(t, dt.datetime.combine(after.date(), t.time()) - dt.timedelta(days=1)) + dt.timedelta(days=1)
    while cand <= after or cand.weekday() not in days:
        cand += dt.timedelta(days=1)
    return cand


def add(when: dt.datetime, text: str, source: str = "usuario", kind: str = "aviso", repeat: str = "",
        days: list[int] | None = None, every_minutes: int = 0, model: str = "",
        files: list[str] | None = None, sistema: str = "") -> dict[str, Any]:
    """sistema: "mac" o "windows" si solo se puede hacer en ese (vacío = el Jarvis que esté encendido)."""
    item: dict[str, Any] = {"id": uuid.uuid4().hex[:8], "when": when.isoformat(timespec="minutes"),
                            "text": text.strip(), "source": source, "done": False}
    if model:
        item["model"] = model  # una tarea que se hace siempre con ese modelo (si no, el predeterminado)
    if files:
        item["files"] = [str(f) for f in files]  # documentos de base: su contenido va con la orden cada vez
    if sistema:
        item["sistema"] = sistema
    if kind != "aviso":
        item["kind"] = kind
    if repeat:
        item["repeat"] = repeat
        if repeat == "semanal":
            item["days"] = days or [when.weekday()]
        if repeat == "mensual":
            item["day"] = when.day
        if repeat == "intervalo":
            item["every_minutes"] = max(MIN_EVERY, every_minutes or 60)
        # La primera vez cae en un día que no toca (o ya ha pasado): se mueve a la primera que sí
        allowed = _REPEAT_DAYS.get(repeat) or item.get("days")
        if when <= dt.datetime.now() or (allowed and when.weekday() not in allowed):
            item["when"] = _next(item, max(dt.datetime.now(), when - dt.timedelta(minutes=1))).isoformat(timespec="minutes")  # type: ignore[union-attr]
    with _Store() as data:
        data["avisos"].append(item)
    return item


def describe_repeat(a: dict[str, Any]) -> str:
    rep = a.get("repeat") or ""
    if rep == "semanal":
        return "cada " + " y ".join(WEEKDAYS[d] for d in a.get("days", []))
    return REPEATS.get(rep, rep).format(every=a.get("every_minutes", 60))


def pending() -> list[dict[str, Any]]:
    with _Store() as data:
        return sorted((a for a in data["avisos"] if not a["done"]), key=lambda a: a["when"])


def cancel(text: str) -> int:
    """Cancela los pendientes cuyo texto contenga `text` (o cuyo id sea `text`)."""
    t = text.strip().lower()
    with _Store() as data:
        before = len(data["avisos"])
        data["avisos"] = [a for a in data["avisos"] if a["done"] or (t not in a["text"].lower() and t != a["id"])]
        return before - len(data["avisos"])


def set_model(text: str, model: str) -> list[str]:
    """Cambia el modelo de las tareas pendientes cuyo texto contenga `text` (o cuyo id sea `text`).
    model vacío = vuelven al predeterminado. Devuelve los textos de las que ha cambiado."""
    t = text.strip().lower()
    changed = []
    with _Store() as data:
        for a in data["avisos"]:
            if a["done"] or a.get("kind") != "tarea" or (t not in a["text"].lower() and t != a["id"]):
                continue
            if model:
                a["model"] = model
            else:
                a.pop("model", None)
            changed.append(a["text"])
    return changed


def remove(item_id: str) -> bool:
    """Quita el aviso o tarea con ese id (el × del panel «Programado» de la ventana)."""
    with _Store() as data:
        before = len(data["avisos"])
        data["avisos"] = [a for a in data["avisos"] if a["id"] != item_id]
        return len(data["avisos"]) < before


def _claim_due(now: dt.datetime) -> list[dict[str, Any]]:
    """Devuelve los avisos que tocan ya y los marca como hechos o, si se repiten, los pasa a la siguiente vez
    (en una sola operación, sin duplicados)."""
    due = []
    with _Store() as data:
        for a in data["avisos"]:
            if a["done"] or not de_aqui(a) or (when := dt.datetime.fromisoformat(a["when"])) > now:
                continue  # los del otro sistema los hará (o los dará por pasados) aquel al encenderse
            if now - when <= (TASK_LATE_LIMIT if a.get("kind") == "tarea" else LATE_LIMIT):
                due.append(dict(a))
            if nxt := _next(a, now):
                a["when"] = nxt.isoformat(timespec="minutes")
            else:
                a["done"] = True
        cutoff = (now - dt.timedelta(days=7)).isoformat()  # limpieza: fuera lo hecho hace más de una semana
        data["avisos"] = [a for a in data["avisos"] if not a["done"] or a["when"] >= cutoff]
        data["anunciados"] = data["anunciados"][-300:]
    return due


# ---------------------------------------------------------------- calendario (EventKit)
class _Calendar:
    """Eventos próximos de todos tus calendarios (iCloud, Google…) vía EventKit, que sí expande
    los eventos repetidos. La primera vez macOS pide permiso de Calendarios."""

    def __init__(self) -> None:
        import EventKit
        self.ek = EventKit
        self.store = EventKit.EKEventStore.alloc().init()
        self.ok = self._authorize()

    def _authorize(self) -> bool:
        ek = self.ek
        status = ek.EKEventStore.authorizationStatusForEntityType_(ek.EKEntityTypeEvent)
        if status == 3:  # acceso completo (o «autorizado» en macOS anteriores)
            return True
        if status in (1, 2):  # restringido o denegado: no insistimos
            return False
        # 0 = sin decidir, 4 = solo escritura (no deja leer eventos): pedimos acceso completo
        done, granted = threading.Event(), [False]

        def cb(ok, _err):
            granted[0] = bool(ok)
            done.set()

        if hasattr(self.store, "requestFullAccessToEventsWithCompletion_"):
            self.store.requestFullAccessToEventsWithCompletion_(cb)
        else:
            self.store.requestAccessToEntityType_completion_(ek.EKEntityTypeEvent, cb)
        done.wait(120)
        return granted[0]

    def upcoming(self, minutes: int) -> list[tuple[dt.datetime, str]]:
        from Foundation import NSDate
        now = NSDate.date()
        pred = self.store.predicateForEventsWithStartDate_endDate_calendars_(
            now, now.dateByAddingTimeInterval_(minutes * 60), None)
        out = []
        for e in self.store.eventsMatchingPredicate_(pred) or []:
            if e.isAllDay():
                continue
            start = dt.datetime.fromtimestamp(e.startDate().timeIntervalSince1970())
            if start >= dt.datetime.now() - dt.timedelta(minutes=1):  # los ya empezados no
                out.append((start, str(e.title() or "Evento")))
        return out


# ---------------------------------------------------------------- avisador
def _notify(title: str, text: str) -> None:
    # También al iPhone, si la app está enlazada y hay clave de notificaciones (mando.py, apns.py)
    try:
        from . import mando
        if mando.ACTIVO is not None:
            mando.ACTIVO.avisar(title, text, "avisos")
    except Exception:  # noqa: BLE001 - que un fallo del iPhone no se lleve el aviso del ordenador
        pass
    if sys.platform == "win32":
        from .tools import notify
        notify(title, text)
        return
    t, m = title.replace('"', "'"), text.replace('"', "'")
    subprocess.run(["osascript", "-e", f'display notification "{m}" with title "{t}" sound name "Glass"'],
                   capture_output=True)


def solo_movil() -> bool:
    """Windows: los avisos van SOLO a la web móvil del iPhone, si hay alguno dado de
    alta. Si no, se sigue como antes (Telegram y notificación) para que no se pierdan."""
    if sys.platform != "win32":
        return False
    try:
        from . import movil
        return movil.activa()
    except Exception:  # noqa: BLE001
        return False


def avisar_importante(texto: str, urgente: bool = False, titulo: str = "Jarvis", origen: str = "jarvis") -> str:
    """Un aviso que importa (necesito tu confirmación, algo ha fallado…): a la web móvil y, sin ella, a Telegram y
    a la notificación de siempre. Devuelve '' si ha llegado a algún sitio o el motivo si no."""
    if solo_movil():
        from . import movil
        motivo = movil.avisar(texto, urgente=urgente, titulo=titulo, origen=origen)
        if not motivo:
            return ""
        console.print(f"[yellow]La web móvil no ha guardado el aviso ({motivo}); va por Telegram.[/]")
    enviado = False
    if CONFIG.telegram_token and CONFIG.telegram_chat_id:
        from .telegram_bot import send_message
        try:
            send_message(f"🔔 {texto}")
            enviado = True
        except Exception as e:  # noqa: BLE001
            console.print(f"[yellow]No pude enviar el aviso por Telegram: {e}[/]")
    _notify(titulo, texto[:220])
    return "" if enviado else "sin web móvil ni Telegram: solo la notificación del PC"


_PIDE_AVISO = re.compile(r"\bav[ií]s(?:a|e|ame|adme|arme)\b|\bnotif[ií]ca(?:me)?\b|\bd[ií]melo\b|\bescr[ií]beme\b", re.I)
_SI_FALLA = re.compile(r"fall|error|problema|atasc|ayuda|no (?:puedes|puedas|sale|funciona)|bloque", re.I)
_CANALES = (("telegram", re.compile(r"telegram", re.I)),
            ("voz", re.compile(r"\baudio\b|en voz alta|altavo|habl[aá]ndo|\bvoz\b", re.I)),
            ("movil", re.compile(r"m[oó]vil|iphone|\bapp\b|aplicaci[oó]n|\bweb\b", re.I)))


def canal_si_falla(texto: str) -> str | None:
    """«Si falla algo, avísame por Telegram» → 'telegram' ('voz', 'movil'). None si no ha pedido que le avisen de
    los fallos. Para cuando el fallo es tan gordo que Claude ni puede usar sus herramientas (error con la API)."""
    if not (_PIDE_AVISO.search(texto or "") and _SI_FALLA.search(texto)):
        return None
    return next((c for c, rx in _CANALES if rx.search(texto)), "movil")


def avisar_fallo(canal: str, texto: str) -> None:
    """El aviso de fallo por el canal pedido. La voz, solo si la ventana está abierta (tools.on_speak)."""
    if canal == "voz":
        from . import tools
        if tools.on_speak is not None:
            tools.on_speak(texto)
            return
    if canal == "telegram" and CONFIG.telegram_token and CONFIG.telegram_chat_id:
        from .telegram_bot import send_message
        try:
            send_message(f"⚠️ {texto}")
            return
        except Exception as e:  # noqa: BLE001
            console.print(f"[yellow]No pude avisar por Telegram: {e}[/]")
    avisar_importante(texto, titulo="Jarvis · algo ha fallado", origen="fallo")


class Avisador:
    def __init__(self, speak: Callable[[str], None] | None = None,
                 run_task: Callable[..., str] | None = None) -> None:
        self.speak = speak
        self.run_task = run_task  # la ventana: hace la tarea como un turno normal (isla, voz y chat) y da la respuesta
        self._agent = None        # sin ventana (solo Telegram): un cerebro propio para las tareas
        self._task_lock = TASK_LOCK  # dos tareas a la misma hora: una detrás de otra
        self._in_flight: set[str] = set()  # ids de tareas en marcha o en cola (una «cada 1 min» lenta no se apila)
        self._in_flight_lock = threading.Lock()
        self._owner_fd = None
        self.calendar: _Calendar | None = None
        self._last_calendar = 0.0

    def start(self) -> bool:
        """Arranca si ningún otro proceso de Jarvis es ya el avisador."""
        fd = open(_OWNER_LOCK, "w")
        try:
            _lock(fd, wait=False)
        except OSError:
            fd.close()
            return False
        self._owner_fd = fd  # se mantiene abierto (y bloqueado) mientras viva el proceso
        threading.Thread(target=self._loop, daemon=True, name="avisador").start()
        return True

    def _init_calendar(self) -> None:
        # Aparte del bucle: si macOS está esperando a que aceptes el permiso, los avisos no se retrasan.
        try:
            cal = _Calendar()
            if not cal.ok:
                console.print("[yellow]Sin permiso de Calendarios: no avisaré de tus eventos "
                              "(Ajustes del Sistema › Privacidad y seguridad › Calendarios).[/]")
            self.calendar = cal
        except Exception as e:  # noqa: BLE001
            console.print(f"[yellow]No puedo leer el calendario ({e}); sigo solo con los avisos programados.[/]")

    def _loop(self) -> None:
        if sys.platform == "darwin":  # el calendario es el del Mac (EventKit)
            threading.Thread(target=self._init_calendar, daemon=True).start()
        while True:
            try:
                if time.time() - self._last_calendar > CALENDAR_EVERY_S:
                    self._last_calendar = time.time()
                    self._check_calendar()
                for a in _claim_due(dt.datetime.now()):
                    self._deliver(a)
            except Exception as e:  # noqa: BLE001
                console.print(f"[yellow]Avisador: {e}[/]")
            time.sleep(15)

    def _upcoming(self) -> list[tuple[dt.datetime, str]]:
        """Eventos de los próximos minutos del Calendario del Mac (iCloud, Google… lo que tenga añadido)."""
        return self.calendar.upcoming(CALENDAR_LEAD_MIN + 1) if self.calendar and self.calendar.ok else []

    def _check_calendar(self) -> None:
        events = self._upcoming()
        if not events:
            return
        with _Store() as data:
            for start, title in events:
                key = f"{start.isoformat(timespec='minutes')}|{title.strip().lower()}"
                if key in data["anunciados"]:
                    continue
                data["anunciados"].append(key)
                mins = max(1, round((start - dt.datetime.now()).total_seconds() / 60))
                data["avisos"].append({"id": uuid.uuid4().hex[:8], "when": dt.datetime.now().isoformat(timespec="minutes"),
                                       "text": f"En {mins} min: {title} ({start:%H:%M})", "source": "calendario",
                                       "title": title, "done": False})

    def _run_task(self, a: dict[str, Any]) -> None:
        """Hace una tarea programada y te cuenta el resultado (notificación y Telegram; la voz, la ventana)."""
        console.print(f"[cyan]🗓 Tarea programada: {a['text']}[/]")
        try:
            with self._task_lock:
                try:
                    if self.run_task:  # con su modelo y sus documentos de base, si los tiene
                        answer = self.run_task(a["text"], a.get("model") or "", a.get("files"))
                    else:
                        if self._agent is None:
                            from .backend import make_agent
                            self._agent = make_agent()
                        answer = self._agent.ask(task_prompt(a["text"], a.get("model") or "", a.get("files")))
                except Exception as e:  # noqa: BLE001
                    answer = f"No he podido hacerla: {e}"
        finally:
            with self._in_flight_lock:
                self._in_flight.discard(a.get("id", ""))
        answer = idiomas.strip_tags(answer or "").strip() or "Hecho."
        if solo_movil():
            from . import movil
            if not movil.avisar(f"🗓 {a['text']}\n\n{answer}", titulo="Jarvis · tarea programada", origen="tarea"):
                return
        _notify("Jarvis · tarea programada", answer[:220])
        if CONFIG.telegram_token and CONFIG.telegram_chat_id:
            from .telegram_bot import send_message
            try:
                send_message(f"🗓 {a['text']}\n\n{answer}")
            except Exception as e:  # noqa: BLE001
                console.print(f"[yellow]No pude enviar el resultado por Telegram: {e}[/]")

    def _deliver(self, a: dict[str, Any]) -> None:
        if a.get("kind") == "tarea":  # aparte: una tarea puede tardar minutos y los avisos no deben esperar
            with self._in_flight_lock:
                if a.get("id") in self._in_flight:  # la vez anterior aún no ha acabado: esta se salta
                    console.print(f"[yellow]🗓 Me salto «{a['text']}»: la vez anterior aún no ha terminado.[/]")
                    return
                self._in_flight.add(a.get("id", ""))
            threading.Thread(target=self._run_task, args=(a,), daemon=True, name="tarea").start()
            return
        cal = a.get("source") == "calendario"  # no son «te recuerdo»: se dicen con «Oye, …»
        spoken = a["text"]
        if a.get("title"):  # el título, en su idioma (puede no ser el de Jarvis)
            spoken = spoken.replace(a["title"], idiomas.tag(a["title"]), 1)
        text = idiomas.strip_tags(spoken)
        console.print(f"[cyan]⏰ Aviso: {text}[/]")
        if solo_movil():  # Windows con iPhone dado de alta: solo ahí (ni Telegram, ni notificación, ni voz)
            from . import movil
            motivo = movil.avisar(("📅 " if cal else "⏰ ") + text, origen=a.get("source") or "aviso",
                                  titulo="Jarvis")
            if not motivo:
                return
            console.print(f"[yellow]La web móvil no ha guardado el aviso ({motivo}); va por los caminos de antes.[/]")
        _notify("Jarvis · calendario" if cal else "Jarvis", text)
        if CONFIG.telegram_token and CONFIG.telegram_chat_id:
            from .telegram_bot import send_message
            try:
                send_message(("📅 " if cal else "⏰ ") + text)
            except Exception as e:  # noqa: BLE001
                console.print(f"[yellow]No pude enviar el aviso por Telegram: {e}[/]")
        if self.speak:
            self.speak(f"Oye, {spoken[0].lower() + spoken[1:]}" if cal else f"Te recuerdo: {spoken}")

"""Mandar cosas por WhatsApp: al propio usuario (su chat consigo mismo, «Tú») o a un contacto suyo. Texto, capturas y archivos.

El chat se abre con whatsapp://send?phone=<número>, que sale de la base de datos local de WhatsApp (la sesión
cuyo nombre es «Tú», o la del contacto por su nombre), así que no hace falta guardar números en ningún sitio.
Imágenes y archivos se pegan con ⌘V en el chat (WhatsApp abre su vista previa) y se envían con Intro (pulsar Enviar por accesibilidad no hace nada). Se
confirma contando los mensajes de ese chat en la base de datos antes y después. Al acabar se deja el
portapapeles como estaba y se vuelve a la app que el usuario tenía delante.
"""
from __future__ import annotations

import sqlite3
import subprocess
import time
import unicodedata
from pathlib import Path
from typing import Any, Callable

from .config import CONFIG, PERMISSIONS_APP

APP = "net.whatsapp.WhatsApp"
DB = Path.home() / "Library/Group Containers/group.net.whatsapp.WhatsApp.shared/ChatStorage.sqlite"
IMAGES = {".png", ".jpg", ".jpeg", ".gif", ".heic", ".tiff", ".tif", ".bmp", ".webp"}
LRM = "‎"  # WhatsApp mete marcas de dirección en los nombres («‎Tú»)
ME = {"tu", "yo", "mi", "mi mismo", "mi misma", "mismo", "misma"}


def _norm(name: str) -> str:
    """«‎Tú» → «tu»: sin marcas de dirección, tildes ni mayúsculas, para comparar nombres."""
    name = "".join(c for c in unicodedata.normalize("NFKD", name or "")
                   if not unicodedata.combining(c) and unicodedata.category(c) != "Cf")
    return " ".join(name.casefold().split())


# ---------------------------------------------------------------- base de datos (solo lectura)

def _db() -> sqlite3.Connection:
    return sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=3)


def _chats() -> list[tuple[int, str, str]]:
    """(clave, nombre, número) de los chats individuales, del más reciente al más antiguo. Los chats nuevos
    llevan un identificador anónimo (…@lid): su número sale de la agenda de WhatsApp (ContactsV2)."""
    with _db() as con:
        rows = con.execute("SELECT Z_PK, ZPARTNERNAME, ZCONTACTJID FROM ZWACHATSESSION "
                           "WHERE (ZCONTACTJID LIKE '%@s.whatsapp.net' OR ZCONTACTJID LIKE '%@lid') "
                           "AND ZPARTNERNAME IS NOT NULL ORDER BY ZLASTMESSAGEDATE DESC").fetchall()
    lids: dict[str, str] = {}
    try:
        book = sqlite3.connect(f"file:{DB.with_name('ContactsV2.sqlite')}?mode=ro", uri=True, timeout=3)
        with book:
            lids = dict(book.execute("SELECT ZLID, ZWHATSAPPID FROM ZWAADDRESSBOOKCONTACT "
                                     "WHERE ZLID LIKE '%@lid' AND ZWHATSAPPID LIKE '%@s.whatsapp.net'"))
    except sqlite3.Error:
        pass
    out = []
    for pk, name, jid in rows:
        jid = lids.get(jid, jid)
        if jid.endswith("@s.whatsapp.net"):
            out.append((pk, name, jid.split("@")[0]))
    return out


def _chat(contacto: str) -> tuple[int, str, str] | str:
    """(clave del chat, número, nombre normalizado) del chat con ese contacto (o consigo mismo), o un error.

    Por orden: nombre exacto (si se repite, el chat más reciente), una palabra entera del nombre, el principio
    de una palabra. Si en ese paso encaja más de un contacto, no adivina: devuelve los candidatos."""
    want = _norm(contacto)
    if want in ME:
        want = "tu"
    try:
        rows = _chats()
    except sqlite3.Error:
        return "Error: no puedo leer los chats de WhatsApp."
    steps = (lambda n: n == want,
             lambda n: f" {want} " in f" {n} ",
             lambda n: any(w.startswith(want) for w in n.split()))
    for match in steps:
        hits = [r for r in rows if match(_norm(r[1]))]
        names = list(dict.fromkeys(r[1].replace(LRM, "").strip() for r in hits))
        if len(names) > 1 and match is not steps[0]:
            return f"Error: hay varios contactos que encajan con «{contacto}»: {', '.join(names[:6])}. ¿A cuál?"
        if hits:
            pk, name, number = hits[0]
            return pk, number, _norm(name)
    return (f"Error: no encuentro a «{contacto}» entre tus chats de WhatsApp (los grupos aún no se pueden). "
            "Dime su nombre tal como sale en WhatsApp.")


def _count(pk: int) -> int:
    try:
        with _db() as con:
            return con.execute("SELECT COUNT(*) FROM ZWAMESSAGE WHERE ZCHATSESSION = ?", (pk,)).fetchone()[0]
    except sqlite3.Error:
        return -1


# ---------------------------------------------------------------- accesibilidad

def _ax(el: Any, attr: str) -> Any:
    import HIServices
    err, value = HIServices.AXUIElementCopyAttributeValue(el, attr, None)
    return value if err == 0 else None


def _find(el: Any, ident: str, depth: int = 0) -> Any:
    if _ax(el, "AXIdentifier") == ident:
        return el
    if depth > 12:
        return None
    for child in _ax(el, "AXChildren") or ():
        if (hit := _find(child, ident, depth + 1)) is not None:
            return hit
    return None


def _app() -> Any:
    import AppKit
    import HIServices
    apps = AppKit.NSRunningApplication.runningApplicationsWithBundleIdentifier_(APP)
    if not apps:
        return None
    app = HIServices.AXUIElementCreateApplication(apps[0].processIdentifier())
    HIServices.AXUIElementSetMessagingTimeout(app, 1.0)
    return app


def _front_bundle() -> str:
    """La app de delante según lsappinfo (NSWorkspace no se entera sin bucle de eventos)."""
    out = subprocess.run("lsappinfo info -only bundleid \"$(lsappinfo front)\"", shell=True,
                         capture_output=True, text=True, timeout=5).stdout
    return out.split("=")[-1].strip().strip('"')


def _window(ident: str) -> Any:
    """El elemento con ese identificador en alguna ventana de WhatsApp."""
    app = _app()
    for win in (_ax(app, "AXWindows") or ()) if app is not None else ():
        if (hit := _find(win, ident)) is not None:
            return hit
    return None


def _in_chat(name: str) -> bool:
    """¿Está abierto el chat con ese contacto (nombre normalizado) y su caja de escribir?

    La lista de mensajes se llama «Mensajes en el chat con <nombre>»."""
    table = _window("ChatMessagesTableView")
    desc = _norm(str(_ax(table, "AXDescription") or "")) if table is not None else ""
    return desc.endswith(" " + name) and _window("ChatBar_ComposerTextView") is not None


def _wait(check: Callable[[], Any], seconds: float) -> Any:
    end = time.time() + seconds
    while True:
        if (value := check()) or time.time() > end:
            return value
        time.sleep(0.15)


# ---------------------------------------------------------------- portapapeles

def _save_clipboard() -> list[dict[str, bytes]]:
    import AppKit
    saved = []
    for item in AppKit.NSPasteboard.generalPasteboard().pasteboardItems() or ():
        saved.append({str(t): bytes(d) for t in item.types() if (d := item.dataForType_(t)) is not None})
    return saved


def _restore_clipboard(saved: list[dict[str, bytes]]) -> None:
    import AppKit
    pb = AppKit.NSPasteboard.generalPasteboard()
    pb.clearContents()
    items = []
    for types in saved:
        item = AppKit.NSPasteboardItem.alloc().init()
        for t, data in types.items():
            item.setData_forType_(AppKit.NSData.dataWithBytes_length_(data, len(data)), t)
        items.append(item)
    if items:
        pb.writeObjects_(items)


def _put_text(text: str) -> None:
    import AppKit
    pb = AppKit.NSPasteboard.generalPasteboard()
    pb.clearContents()
    pb.setString_forType_(text, AppKit.NSPasteboardTypeString)


def _put_file(path: Path) -> bool:
    """Una imagen va como imagen (llega como foto); el resto, como archivo (llega como documento)."""
    import AppKit
    pb = AppKit.NSPasteboard.generalPasteboard()
    pb.clearContents()
    if path.suffix.lower() in IMAGES:
        img = AppKit.NSImage.alloc().initWithContentsOfFile_(str(path))
        if img is not None:
            return bool(pb.writeObjects_([img]))
    return bool(pb.writeObjects_([AppKit.NSURL.fileURLWithPath_(str(path))]))


# ---------------------------------------------------------------- envío

def _screenshot() -> Path | str:
    """Lo que hay en pantalla ahora mismo (antes de traer WhatsApp delante)."""
    from .maintenance import prune_screenshots
    prune_screenshots()
    path = CONFIG.screenshots_dir / f"whatsapp_{int(time.time())}.png"
    subprocess.run(["screencapture", "-x", "-t", "png", str(path)], capture_output=True, timeout=20)
    if not path.exists():
        return ("Error: no se pudo hacer la captura. Revisa Ajustes > Privacidad > Grabación de pantalla "
                f"para {PERMISSIONS_APP}.")
    return path


def _open_chat(number: str, name: str) -> bool:
    """Abre el chat y deja WhatsApp delante con la caja de escribir enfocada."""
    import AppKit
    import HIServices
    _cancel_preview()  # una vista previa que se quedó abierta tapa la caja de escribir
    subprocess.run(["open", f"whatsapp://send?phone={number}"], capture_output=True, timeout=15)
    if not _wait(lambda: _in_chat(name), 10.0):
        return False
    # whatsapp:// abre el chat detrás: hay que traerlo delante para que le lleguen las teclas
    for app in AppKit.NSRunningApplication.runningApplicationsWithBundleIdentifier_(APP):
        app.activateWithOptions_(AppKit.NSApplicationActivateIgnoringOtherApps)
    if not _wait(lambda: _front_bundle() == APP, 4.0):
        return False
    if (box := _window("ChatBar_ComposerTextView")) is not None:
        HIServices.AXUIElementSetAttributeValue(box, "AXFocused", True)
    time.sleep(0.3)
    return True


def _paste(name: str) -> bool:
    from .tools import _KEYCODES, _post_key
    import Quartz
    if _front_bundle() != APP or not _in_chat(name):
        return False  # el usuario ha cambiado de ventana o de chat: no pegamos en otra parte
    _post_key(_KEYCODES["v"], Quartz.kCGEventFlagMaskCommand)
    return True


def _send_file(pk: int, name: str, path: Path) -> bool:
    """Pega el archivo (WhatsApp abre su vista previa) y lo envía si el destinatario es el que toca."""
    from .tools import _KEYCODES, _post_key
    before = _count(pk)
    if not _put_file(path) or not _paste(name):
        return False
    send = _wait(lambda: _window("WAMultiSendBottomBarView_SendButton"), 6.0)
    audience = _audience()
    who = (_ax(audience, "AXTitle") or _ax(audience, "AXDescription") or "") if audience is not None else ""
    if send is None or _norm(who) != name:
        _cancel_preview()  # mejor no enviar que enviar a otro
        return False
    # AXPress en Enviar no hace nada en esta app (Catalyst): Intro sí, con la vista previa delante
    if _front_bundle() != APP:
        _cancel_preview()
        return False
    _post_key(_KEYCODES["enter"])
    if _wait(lambda: _count(pk) > before, 15.0):
        return True
    _cancel_preview()  # que no quede una vista previa abierta que bloquee el siguiente envío
    return False


def _cancel_preview() -> None:
    import HIServices
    for _ in range(4):  # a veces la primera pulsación no llega
        if (back := _window("MultiSend_BackButton")) is None:
            return
        HIServices.AXUIElementPerformAction(back, "AXPress")
        time.sleep(0.6)


def _audience() -> Any:
    """El botón con el destinatario en la vista previa (su identificador viene recortado)."""
    def walk(el: Any, depth: int = 0) -> Any:
        if str(_ax(el, "AXIdentifier") or "").startswith("WAMultiSendBottomBarView_AudienceSelector"):
            return el
        if depth > 12:
            return None
        for child in _ax(el, "AXChildren") or ():
            if (hit := walk(child, depth + 1)) is not None:
                return hit
        return None
    app = _app()
    for win in (_ax(app, "AXWindows") or ()) if app is not None else ():
        if (hit := walk(win)) is not None:
            return hit
    return None


def _send_text(pk: int, name: str, text: str) -> bool:
    """Pega el texto en la caja de escribir y, cuando está dentro, Intro."""
    from .tools import _KEYCODES, _post_key
    import HIServices
    before = _count(pk)
    _put_text(text)
    want = text.strip()[:20]

    def in_box() -> bool:
        box = _window("ChatBar_ComposerTextView")
        return box is not None and want in str(_ax(box, "AXValue") or "")

    for _ in range(3):  # justo después de mandar una foto, el primer ⌘V a veces no llega a la caja
        _wait(lambda: _in_chat(name), 3.0)
        if (box := _window("ChatBar_ComposerTextView")) is not None:
            HIServices.AXUIElementSetAttributeValue(box, "AXFocused", True)
        time.sleep(0.4)
        if not _paste(name):
            return False
        if _wait(in_box, 2.0):
            break
    else:
        return False
    if _front_bundle() != APP:
        return False
    _post_key(_KEYCODES["enter"])
    return bool(_wait(lambda: _count(pk) > before, 10.0))


def send_me(texto: str = "", captura: bool = False, archivos: list[str] | None = None) -> str:
    return send("Tú", texto, captura, archivos)


def send(contacto: str, texto: str = "", captura: bool = False, archivos: list[str] | None = None) -> str:
    if not (texto.strip() or captura or archivos):
        return "Error: dime qué mandar (texto, captura o archivos)."
    if not DB.exists():
        return "Error: no encuentro WhatsApp para Mac (o no ha iniciado sesión)."
    chat = _chat(contacto or "Tú")
    if isinstance(chat, str):
        return chat
    pk, number, name = chat
    dest = "tu WhatsApp" if name == "tu" else f"{contacto.strip()} por WhatsApp"

    files: list[Path] = []
    if captura:
        shot = _screenshot()
        if isinstance(shot, str):
            return shot
        files.append(shot)
    for f in archivos or ():
        p = Path(f).expanduser()
        if not p.is_file():
            return f"Error: no existe el archivo {f}."
        files.append(p)

    import AppKit
    front = _front_bundle()
    saved = _save_clipboard()
    sent: list[str] = []
    try:
        if not _open_chat(number, name):
            return f"Error: no he podido abrir el chat de {dest} (¿WhatsApp está abierto y con sesión iniciada?)."
        for p in files:
            if not _send_file(pk, name, p):
                return _partial(sent, f"no se ha enviado {p.name}", dest)
            sent.append("la captura" if captura and p == files[0] else p.name)
        if texto.strip():
            if not _send_text(pk, name, texto.strip()):
                return _partial(sent, "no se ha enviado el texto", dest)
            sent.append("el mensaje")
    finally:
        time.sleep(0.3)
        _restore_clipboard(saved)
        if front and front != APP:
            for app in AppKit.NSRunningApplication.runningApplicationsWithBundleIdentifier_(front)[:1]:
                app.activateWithOptions_(AppKit.NSApplicationActivateIgnoringOtherApps)
    return f"Enviado a {dest} ({', '.join(sent)})."


def _partial(sent: list[str], problem: str, dest: str) -> str:
    done = f" Sí he enviado: {', '.join(sent)}." if sent else ""
    return f"Error: {problem} a {dest}.{done}"


# ---------------------------------------------------------------- ubicaciones (solo lectura)

_HACE_2001 = 978307200  # las fechas de WhatsApp cuentan desde el 1-1-2001
_YO = ME | {"me he", "a mi", "a mi mismo", "a mi misma", "conmigo"}


def _al_dia(espera: float = 12) -> None:
    """Las ubicaciones se leen de la base de datos del WhatsApp del Mac, que solo se pone al día con la app abierta
    (con ella cerrada, lo último que había era de hacía horas). Si está cerrada, se abre sin traerla delante y se
    espera a que dejen de entrar mensajes (máx. `espera` s)."""
    abierta = subprocess.run(["pgrep", "-f", "WhatsApp.app/Contents/MacOS/WhatsApp"], capture_output=True).returncode == 0
    if abierta:
        return
    subprocess.run(["open", "-g", "-j", "-b", APP], capture_output=True)
    fin, ultimo, quieto = time.monotonic() + espera, None, 0.0
    while time.monotonic() < fin:
        time.sleep(1)
        try:
            with _db() as con:
                ahora = con.execute("SELECT MAX(ZMESSAGEDATE) FROM ZWAMESSAGE").fetchone()[0]
        except sqlite3.Error:
            continue
        quieto = quieto + 1 if ahora == ultimo else 0
        ultimo = ahora
        if quieto >= 3 and time.monotonic() > fin - espera + 4:
            return


def ultima_ubicacion(de: str = "", sincronizar: bool = True) -> dict[str, Any] | str:
    """El último sitio que te han mandado por WhatsApp (de `de`, si lo dices), para ir con Waze desde el iPhone
    («llévame a la ubicación que me ha mandado Ane»: mando.py /ubicacion). Vale una ubicación de WhatsApp, un enlace
    de Google Maps / Apple Maps / Waze (también los cortos), unas coordenadas escritas o una dirección
    (ubicaciones.de_mensaje). Cuentan los mensajes de los demás y los que te mandas a ti mismo («Tú»).

    `de`: quien la mandó (también dentro de un grupo, donde llegan casi todas) o el nombre del chat; «yo» / «mí
    mismo» = tu chat contigo. Mismo orden que _chat: nombre exacto, una palabra entera, el principio de una
    palabra; si en ese paso encajan varias personas, no adivina. Devuelve {lat, lon} o {q} (sin coordenadas
    exactas: el iPhone lo busca), más {de, hace (segundos), fuente, nombre?}; o un error."""
    from . import ubicaciones
    if sincronizar:
        _al_dia()
    yo = _chat("tu")
    mio = yo[0] if isinstance(yo, tuple) else -1
    try:
        with _db() as con:
            filas = con.execute(
                "SELECT m.ZMESSAGEDATE, m.ZTEXT, i.ZLATITUDE, i.ZLONGITUDE, m.ZMESSAGETYPE, m.ZCHATSESSION, "
                "s.ZPARTNERNAME, s.ZCONTACTJID, m.ZPUSHNAME, g.ZCONTACTNAME, g.ZFIRSTNAME FROM ZWAMESSAGE m "
                "LEFT JOIN ZWAMEDIAITEM i ON i.ZMESSAGE = m.Z_PK LEFT JOIN ZWACHATSESSION s ON s.Z_PK = m.ZCHATSESSION "
                "LEFT JOIN ZWAGROUPMEMBER g ON g.Z_PK = m.ZGROUPMEMBER "
                "WHERE (m.ZISFROMME = 0 OR m.ZCHATSESSION = ?) AND (m.ZMESSAGETYPE = 5 OR (m.ZMESSAGETYPE IN (0, 7) "
                "AND m.ZTEXT IS NOT NULL AND m.ZTEXT GLOB '*[0-9]*')) "
                "ORDER BY m.ZMESSAGEDATE DESC LIMIT 4000", (mio,)).fetchall()
    except sqlite3.Error:
        return "Error: no puedo leer WhatsApp en el Mac."
    want = _norm(de)
    solo_yo = want in _YO
    pasos = (lambda n: n == want, lambda n: f" {want} " in f" {n} ", lambda n: any(w.startswith(want) for w in n.split()))
    candidatos = []
    for fecha, texto, lat, lon, tipo, chat_pk, chat, jid, push, contacto, nombre in filas:
        propio = chat_pk == mio
        if solo_yo and not propio:
            continue
        grupo = str(jid or "").endswith("@g.us")
        quien = "ti" if propio else next(
            (str(n).replace(LRM, "").strip() for n in ((contacto, nombre, push) if grupo else (chat, push)) if n), "alguien")
        candidatos.append({"fecha": fecha, "texto": texto or "", "lat": lat if tipo == 5 else None,
                           "lon": lon if tipo == 5 else None, "de": quien,
                           "chat": str(chat or "").replace(LRM, "").strip()})
    if want and not solo_yo and want not in ("alguien", "nadie", "quien sea"):
        elegidos = None
        for encaja in pasos:
            for campo in ("de", "chat"):  # primero quien la mandó; si nadie, el nombre del chat (p. ej. el grupo)
                hits = [c for c in candidatos if encaja(_norm(c[campo]))]
                nombres = list(dict.fromkeys(c[campo] for c in hits))
                if len(nombres) > 1 and encaja is not pasos[0]:
                    return f"Error: hay varias personas que encajan con «{de}»: {', '.join(nombres[:6])}. ¿Cuál?"
                if hits:
                    elegidos = hits
                    break
            if elegidos:
                break
        if not elegidos:
            return f"Error: no encuentro mensajes de «{de}» en tu WhatsApp."
        candidatos = elegidos
    enlaces = 0
    for c in candidatos:  # del más nuevo al más viejo: el primero que sea un sitio
        tiene_enlace = "http" in c["texto"]
        if tiene_enlace:
            enlaces += 1
            if enlaces > 8:  # cada enlace corto es una petición: no más de 8 por búsqueda
                continue
        # Una dirección escrita a secas solo cuenta si es de esa persona o tuya (de cualquiera, demasiados falsos)
        sitio = ubicaciones.de_mensaje(c["texto"], c["lat"], c["lon"], direcciones=bool(want) or c["de"] == "ti")
        if sitio:
            return {**sitio, "de": c["de"], "hace": max(0, int(time.time() - (float(c["fecha"]) + _HACE_2001)))}
    quien = f" de «{de}»" if want and not solo_yo else (" tuya" if solo_yo else "")
    return f"Error: no encuentro ninguna ubicación{quien} en tu WhatsApp (ni ubicación, ni enlace de mapas, ni dirección)."

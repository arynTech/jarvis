"""Memoria compartida entre el Jarvis del Mac y el de Windows (el mismo PC con arranque dual).

Los dos sistemas nunca están encendidos a la vez, así que no hace falta ningún servidor: se pasan el testigo por la
partición COMPARTIDO (exFAT, la leen y escriben los dos). Cada Jarvis trabaja en su ~/.jarvis de siempre (rápido y
seguro) y:
- al arrancar, si en COMPARTIDO hay una instantánea más nueva que la última que vio, la trae (`traer`);
- mientras funciona (cada pocos minutos) y al cerrarse, si algo ha cambiado, deja allí una instantánea nueva
  (`llevar`).

Por qué así y no trabajando directamente en COMPARTIDO: exFAT no tiene diario (un apagado a medio escribir puede
romper un archivo), los candados de SQLite no se fían de él y macOS siembra archivos «._*». Por eso:
- nunca se escribe encima de nada: cada instantánea se escribe en una carpeta temporal que al final se renombra (o
  está entera o no está), y `actual.json`, que dice cuál vale, se cambia también con temporal + renombrar;
- manda un contador de generación, no las fechas (exFAT las guarda de 2 en 2 s y cada sistema tiene su reloj);
- se guardan las 5 últimas instantáneas y, antes de pisar algo de ~/.jarvis, una copia en ~/.jarvis/respaldos;
- si los dos lados cambiaron lo mismo (p. ej. Windows se apagó de golpe antes de llevar lo último), se mezcla: la
  memoria y las lecciones por líneas, los avisos por id, los recuerdos por turno, las playlists por canción; en lo
  demás gana el del otro sistema, que es lo más reciente (se encendió después).
  Ojo: al mezclar, lo que se borró en un lado vuelve a salir si el otro aún lo tenía.

Qué se comparte: ITEMS. Lo que es de cada sistema (el Chrome de Jarvis, los chats de Claude Code,
los registros) no.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from rich.console import Console

from .config import DATA_DIR, leer_texto

console = Console()

SISTEMA = "windows" if sys.platform == "win32" else "mac" if sys.platform == "darwin" else sys.platform
ETIQUETA = "COMPARTIDO"           # nombre de la partición (Windows: su etiqueta; Mac: /Volumes/COMPARTIDO)
SUBCARPETA = ("Jarvis", "datos")  # dentro de ella
ESTADO = DATA_DIR / "compartido.json"   # la última generación vista y cómo estaba entonces cada cosa
RESPALDOS = DATA_DIR / "respaldos"
GUARDAR_INSTANTANEAS = 5
GUARDAR_RESPALDOS = 10
CADA = 120  # segundos entre comprobaciones mientras Jarvis está abierto (solo escribe si algo ha cambiado)
_BASURA = {".DS_Store", "desktop.ini", "Thumbs.db"}
_NO_EN_CARPETAS = {"activo.json"}  # proyectos/activo.json: en qué proyecto está cada sistema, no se comparte

# archivo o carpeta de ~/.jarvis → cómo se mezcla si cambió en los dos lados
ITEMS: dict[str, str] = {
    "memory.md": "lineas",           # lo que recuerda (remember)
    "lecciones.md": "lineas",        # lo que ha aprendido (aprender)
    "avisos.json": "avisos",         # avisos y tareas programadas (con su `sistema`)
    "recuerdos.db": "sqlite",        # lo hablado en otros chats (recuerdos.py)
    "playlists.json": "playlists",   # las playlists de Jarvis (winmusic.py)
    "perfiles_chrome.json": "nuevo",  # para qué es cada perfil de Chrome y qué webs van en él
    "modelo.json": "nuevo",          # el modelo «de ahora en adelante» (modelos.py)
    "telegram_chat_id": "nuevo",     # el chat de Telegram vinculado (el bot es el mismo en los dos)
    "proyectos": "carpeta",          # los Proyectos: instrucciones, documentos y notas
}

_lock = threading.RLock()


# ---------------------------------------------------------------- dónde está COMPARTIDO
def _volumen_windows() -> Path | None:
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    mascara = k32.GetLogicalDrives()
    for i in range(26):
        if not mascara & (1 << i):
            continue
        raiz = f"{chr(65 + i)}:\\"
        nombre = ctypes.create_unicode_buffer(261)
        if k32.GetVolumeInformationW(raiz, nombre, 261, None, None, None, None, 0) and \
                nombre.value.upper() == ETIQUETA:
            return Path(raiz)
    return None


def raiz() -> Path | None:
    """La carpeta compartida (…/COMPARTIDO/Jarvis/datos), o None si no está o está desactivada.
    JARVIS_COMPARTIDO: una ruta para usar otra carpeta, o «no» para no compartir nada."""
    elegido = (os.environ.get("JARVIS_COMPARTIDO") or "").strip()
    if elegido.lower() in ("no", "none", "0", "off"):
        return None
    if elegido:
        base = Path(elegido).expanduser()
    elif sys.platform == "win32":
        base = _volumen_windows()  # type: ignore[assignment]
    elif sys.platform == "darwin":
        base = Path("/Volumes") / ETIQUETA
    else:
        return None
    if base is None or not base.is_dir():
        return None
    carpeta = base.joinpath(*SUBCARPETA) if not elegido else base
    try:
        carpeta.mkdir(parents=True, exist_ok=True)
        if not elegido:  # que Spotlight no indexe (ni bloquee) la partición
            with contextlib.suppress(OSError):
                (base / ".metadata_never_index").touch()
    except OSError:
        return None
    return carpeta


# ---------------------------------------------------------------- huellas
def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:20]


def _archivos(carpeta: Path) -> list[Path]:
    return sorted(p for p in carpeta.rglob("*") if p.is_file() and p.name not in _BASURA
                  and not p.name.startswith("._") and p.name not in _NO_EN_CARPETAS)


def huella(ruta: Path, modo: str) -> str | None:
    """Cómo está algo, igual se mire desde el Mac o desde Windows (por contenido, no por fechas). None = no existe."""
    if not ruta.exists():
        return None
    if modo == "carpeta":
        h = hashlib.sha256()
        for p in _archivos(ruta):
            h.update(p.relative_to(ruta).as_posix().encode() + b"\0" + _sha(p.read_bytes()).encode())
        return h.hexdigest()[:20]
    if modo == "sqlite":  # el archivo cambia aunque no cambie nada (WAL): se mira lo que tiene dentro
        try:
            con = sqlite3.connect(f"file:{ruta}?mode=ro", uri=True, timeout=10)
            try:
                filas = con.execute("SELECT count(*), coalesce(max(rowid), 0), coalesce(sum(length(respuesta)), 0) "
                                    "FROM turnos").fetchone()
            finally:
                con.close()
            return _sha(repr(filas).encode())
        except sqlite3.Error:
            return _sha(ruta.read_bytes())
    return _sha(ruta.read_bytes())


def _huellas() -> dict[str, str | None]:
    return {item: huella(DATA_DIR / item, modo) for item, modo in ITEMS.items()}


def _estado() -> dict[str, Any]:
    try:
        return json.loads(ESTADO.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"gen": 0, "huellas": {}}


def _guardar_estado(gen: int, huellas: dict[str, str | None]) -> None:
    tmp = ESTADO.with_suffix(".tmp")
    tmp.write_text(json.dumps({"gen": gen, "huellas": huellas, "sistema": SISTEMA}, indent=1), encoding="utf-8")
    os.replace(tmp, ESTADO)


def _actual(base: Path) -> dict[str, Any] | None:
    """Qué instantánea vale ahora mismo en COMPARTIDO (None si aún no hay ninguna o no se puede leer)."""
    try:
        act = json.loads((base / "actual.json").read_text(encoding="utf-8"))
        return act if (base / act["carpeta"] / "manifiesto.json").exists() else None
    except (OSError, ValueError, KeyError):
        return None


# ---------------------------------------------------------------- copiar con cuidado
def _sync(ruta: Path) -> None:
    """Que llegue de verdad al disco antes de dar nada por hecho (exFAT no tiene diario)."""
    with contextlib.suppress(OSError):
        fd = os.open(ruta, os.O_RDONLY | getattr(os, "O_BINARY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _copiar_sqlite(origen: Path, destino: Path) -> None:
    """Una copia coherente aunque la base esté abierta (la API de copia de SQLite, no copiar el archivo)."""
    src = sqlite3.connect(f"file:{origen}?mode=ro", uri=True, timeout=10)
    dst = sqlite3.connect(destino)
    try:
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")  # un solo archivo, sin -wal al lado
    finally:
        dst.close()
        src.close()


def _copiar(origen: Path, destino: Path, modo: str) -> None:
    """origen → destino (archivo o carpeta), escribiendo antes a un temporal y renombrando al final."""
    tmp = destino.with_name(f".{destino.name}.{uuid.uuid4().hex[:6]}.tmp")
    if modo == "carpeta":
        tmp.mkdir()
        for p in _archivos(origen):
            q = tmp / p.relative_to(origen)
            q.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, q)
            _sync(q)
        if destino.exists():
            viejo = destino.with_name(f".{destino.name}.{uuid.uuid4().hex[:6]}.viejo")
            os.replace(destino, viejo)
            os.replace(tmp, destino)
            shutil.rmtree(viejo, ignore_errors=True)
        else:
            os.replace(tmp, destino)
        return
    if modo == "sqlite":
        _copiar_sqlite(origen, tmp)
    else:
        shutil.copy2(origen, tmp)
    _sync(tmp)
    os.replace(tmp, destino)


def _respaldar(items: list[str]) -> None:
    """Antes de pisar algo de ~/.jarvis con lo del otro sistema: copia en ~/.jarvis/respaldos/<fecha> (las 10 últimas)."""
    destino = RESPALDOS / dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    for item in items:
        origen = DATA_DIR / item
        if origen.exists():
            destino.mkdir(parents=True, exist_ok=True)
            with contextlib.suppress(OSError, sqlite3.Error):
                _copiar(origen, destino / item, ITEMS[item])
    viejos = sorted(p for p in RESPALDOS.glob("*") if p.is_dir())[:-GUARDAR_RESPALDOS] if RESPALDOS.exists() else []
    for p in viejos:
        shutil.rmtree(p, ignore_errors=True)


# ---------------------------------------------------------------- mezclar (cambió en los dos lados)
def _mezclar_lineas(local: Path, otro: Path) -> None:
    mias = leer_texto(local).splitlines()
    vistas = set(mias)
    nuevas = [l for l in leer_texto(otro).splitlines() if l.strip() and l not in vistas]
    if nuevas:
        tmp = local.with_suffix(".mezcla")
        tmp.write_text("\n".join(mias + nuevas) + "\n", encoding="utf-8")
        os.replace(tmp, local)


def _mezclar_avisos(otro: Path) -> None:
    from . import avisos
    suyos = json.loads(leer_texto(otro))
    with avisos._Store() as data:  # con el candado de avisos: el Avisador puede estar mirándolo
        por_id = {a["id"]: a for a in data["avisos"]}
        for a in suyos.get("avisos", []):
            mio = por_id.get(a["id"])
            if mio is None:
                data["avisos"].append(a)
            elif a.get("done") and not mio.get("done"):
                mio.update(a)  # hecho en el otro: hecho aquí
            elif not mio.get("done") and a.get("when", "") > mio.get("when", ""):
                mio.update(a)  # uno que se repite y el otro ya pasó a la siguiente vez
        vistos = set(data["anunciados"])
        data["anunciados"] += [k for k in suyos.get("anunciados", []) if k not in vistos]


def _mezclar_sqlite(local: Path, otro: Path) -> None:
    con = sqlite3.connect(local, timeout=30)
    try:
        con.execute("ATTACH DATABASE ? AS otro", (str(otro),))
        con.execute("INSERT INTO turnos (pedido, pasos, respuesta, session, ts, origen) "
                    "SELECT pedido, pasos, respuesta, session, ts, origen FROM otro.turnos AS o WHERE NOT EXISTS "
                    "(SELECT 1 FROM turnos AS t WHERE t.session = o.session AND t.ts = o.ts AND t.pedido = o.pedido)")
        con.execute("INSERT OR IGNORE INTO archivos SELECT * FROM otro.archivos")
        con.commit()
        con.execute("DETACH DATABASE otro")
    finally:
        con.close()


def _mezclar_playlists(local: Path, otro: Path) -> None:
    mias = json.loads(local.read_text(encoding="utf-8"))
    for nombre, canciones in json.loads(otro.read_text(encoding="utf-8")).items():
        lista = mias.setdefault(nombre, [])
        claves = {json.dumps(c, sort_keys=True, ensure_ascii=False) for c in lista}
        lista += [c for c in canciones if json.dumps(c, sort_keys=True, ensure_ascii=False) not in claves]
    tmp = local.with_suffix(".mezcla")
    tmp.write_text(json.dumps(mias, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, local)


def _mezclar_carpeta(local: Path, otro: Path) -> None:
    for p in _archivos(otro):  # lo de los dos; si un archivo está en los dos, el del otro (más reciente)
        q = local / p.relative_to(otro)
        q.parent.mkdir(parents=True, exist_ok=True)
        _copiar(p, q, "archivo")


def _mezclar(item: str, otro: Path) -> None:
    local, modo = DATA_DIR / item, ITEMS[item]
    if modo == "lineas":
        _mezclar_lineas(local, otro)
    elif modo == "avisos":
        _mezclar_avisos(otro)
    elif modo == "sqlite":
        _mezclar_sqlite(local, otro)
    elif modo == "playlists":
        _mezclar_playlists(local, otro)
    elif modo == "carpeta":
        _mezclar_carpeta(local, otro)
    else:  # «nuevo»: gana el del otro sistema, que se encendió después
        _copiar(otro, local, modo)


def _poner(item: str, otro: Path) -> None:
    """Lo del otro sistema pasa a ~/.jarvis tal cual (aquí no había cambiado nada desde la última vez)."""
    if ITEMS[item] == "avisos":  # con el candado de avisos
        from . import avisos
        suyos = json.loads(leer_texto(otro))
        with avisos._Store() as data:
            data.clear()
            data.update(suyos)
            data.setdefault("avisos", [])
            data.setdefault("anunciados", [])
        return
    if ITEMS[item] == "sqlite":  # sin los -wal/-shm de antes, que serían de la base vieja
        for extra in ("-wal", "-shm"):
            Path(f"{DATA_DIR / item}{extra}").unlink(missing_ok=True)
    _copiar(otro, DATA_DIR / item, ITEMS[item])


# ---------------------------------------------------------------- traer y llevar
def traer() -> str:
    """Al arrancar: si el otro sistema dejó algo más nuevo en COMPARTIDO, a ~/.jarvis (mezclando si hace falta)."""
    with _lock:
        base = raiz()
        if base is None:
            return "COMPARTIDO no está: sigo con lo de este sistema."
        act = _actual(base)
        estado = _estado()
        if act is None or act["gen"] <= estado.get("gen", 0):
            return "Al día."
        snap = base / act["carpeta"]
        suyas: dict[str, str | None] = json.loads((snap / "manifiesto.json").read_text(encoding="utf-8"))["huellas"]
        antes, ahora = estado.get("huellas", {}), _huellas()
        cambios = [i for i in ITEMS if suyas.get(i) is not None and suyas[i] != ahora[i] and (snap / i).exists()]
        _respaldar(cambios)
        hechos = []
        for item in cambios:
            try:
                if ahora[item] is not None and ahora[item] != antes.get(item):
                    _mezclar(item, snap / item)  # cambió aquí también (no se llegó a llevar): se mezcla
                    hechos.append(f"{item} (mezclado)")
                else:
                    _poner(item, snap / item)
                    hechos.append(item)
            except Exception as e:  # noqa: BLE001  un archivo que falla no impide traer los demás
                console.print(f"[red]Compartido: no he podido traer {item}: {e}[/]")
        # Lo que hay en COMPARTIDO es la referencia: si aquí ha quedado distinto (mezclado), se llevará después
        _guardar_estado(act["gen"], {i: suyas.get(i) for i in ITEMS})
        quien = {"mac": "del Mac", "windows": "de Windows"}.get(act.get("sistema", ""), "del otro sistema")
        return f"Traído {quien} (generación {act['gen']}): {', '.join(hechos) or 'nada nuevo'}."


def llevar() -> str:
    """Si algo ha cambiado desde la última vez, una instantánea nueva en COMPARTIDO para el otro sistema."""
    with _lock:
        base = raiz()
        if base is None:
            return "COMPARTIDO no está."
        act = _actual(base)
        if act is not None and act["gen"] > _estado().get("gen", 0):
            console.print(f"[yellow]Compartido: {traer()}[/]")  # el otro dejó algo después: primero eso
        estado = _estado()
        ahora = _huellas()
        if all(ahora[i] == estado.get("huellas", {}).get(i) for i in ITEMS):
            return "Nada que llevar."
        gen = max(estado.get("gen", 0), act["gen"] if act else 0) + 1
        carpeta = f"instantanea-{gen:06d}-{SISTEMA}"
        tmp = base / f".tmp-{uuid.uuid4().hex[:8]}"
        tmp.mkdir()
        try:
            for item, modo in ITEMS.items():
                if (DATA_DIR / item).exists():
                    _copiar(DATA_DIR / item, tmp / item, modo)
            manifiesto = tmp / "manifiesto.json"
            manifiesto.write_text(json.dumps({"gen": gen, "sistema": SISTEMA, "fecha": dt.datetime.now().isoformat(
                timespec="seconds"), "huellas": ahora}, indent=1), encoding="utf-8")
            _sync(manifiesto)
            os.replace(tmp, base / carpeta)
        except Exception:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
        nuevo = base / ".actual.json.tmp"
        nuevo.write_text(json.dumps({"gen": gen, "carpeta": carpeta, "sistema": SISTEMA,
                                     "fecha": dt.datetime.now().isoformat(timespec="seconds")}), encoding="utf-8")
        _sync(nuevo)
        os.replace(nuevo, base / "actual.json")
        _guardar_estado(gen, ahora)
        _limpiar(base)
        return f"Llevado a COMPARTIDO (generación {gen})."


def _limpiar(base: Path) -> None:
    """Fuera las instantáneas viejas (se quedan las 5 últimas) y los temporales de un apagado a medias."""
    snaps = sorted(p for p in base.glob("instantanea-*") if p.is_dir())
    for p in snaps[:-GUARDAR_INSTANTANEAS]:
        shutil.rmtree(p, ignore_errors=True)
    for p in base.glob(".tmp-*"):
        with contextlib.suppress(OSError):
            if time.time() - p.stat().st_mtime > 3600:
                shutil.rmtree(p, ignore_errors=True)
    for p in base.glob("._*"):  # los que deja macOS en exFAT
        with contextlib.suppress(OSError):
            p.unlink()


def vigilar() -> None:
    """Hilo de fondo: cada CADA s, si algo ha cambiado, lo lleva. Así, si el sistema se apaga de golpe (reiniciar para
    cambiar al otro), como mucho se pierden los últimos minutos (y no se pierden: se mezclan la próxima vez)."""
    while True:
        time.sleep(CADA)
        try:
            msg = llevar()
            if msg.startswith("Llevado"):
                console.print(f"[dim]🔁 {msg}[/]")
        except Exception as e:  # noqa: BLE001
            console.print(f"[yellow]Compartido: {e}[/]")


def arrancar() -> None:
    """Lo que hace Jarvis al abrirse: traer lo del otro sistema y luego vigilar los cambios para llevarlos."""
    try:
        console.print(f"[dim]🔁 {traer()}[/]")
    except Exception as e:  # noqa: BLE001  sin compartir, Jarvis funciona igual
        console.print(f"[yellow]Compartido: no he podido traer lo del otro sistema: {e}[/]")
    threading.Thread(target=vigilar, daemon=True, name="compartido").start()


def cerrar() -> None:
    """Al cerrar Jarvis: lo último, al otro sistema."""
    try:
        console.print(f"[dim]🔁 {llevar()}[/]")
    except Exception as e:  # noqa: BLE001
        console.print(f"[yellow]Compartido: no he podido llevar lo último: {e}[/]")


if __name__ == "__main__":  # python -m jarvis.compartido [traer|llevar|estado]
    orden = sys.argv[1] if len(sys.argv) > 1 else "estado"
    if orden == "traer":
        print(traer())
    elif orden == "llevar":
        print(llevar())
    else:
        b = raiz()
        print(f"Carpeta compartida: {b or 'no está'}")
        if b:
            print(f"Actual: {_actual(b)}")
        print(f"Este sistema ({SISTEMA}) vio por última vez la generación {_estado().get('gen', 0)}.")

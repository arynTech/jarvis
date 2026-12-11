"""Lo que la web móvil guarda: ajustes, dispositivos, llaves de Face ID, avisos y el registro de accesos.

Todo en una base SQLite propia (`~/.jarvis/movil/movil.db`), aparte de la de Jarvis, para que la web no pueda tocar
nada más. Los secretos de verdad (la clave de los avisos push) NO van aquí: van al
Administrador de credenciales de Windows (o al Llavero en el Mac) con `secreto()` / `guardar_secreto()`.

Jarvis (otro proceso) también escribe aquí cuando manda un aviso al móvil, así que la base va en modo WAL y con
espera, y cada operación abre y cierra su conexión (nada de conexiones compartidas entre hilos).
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from ..config import DATA_DIR, keychain

DIR = DATA_DIR / "movil"  # las pruebas lo cambian por una carpeta temporal

# Nombre en el Administrador de credenciales
SECRETO_VAPID = "jarvis-movil-vapid"   # clave privada de los avisos push (PEM)

_lock = threading.Lock()
# Las pruebas ponen aquí un dict para no tocar las credenciales reales de Windows.
_secretos_prueba: dict[str, str] | None = None


def ruta_db() -> Path:
    return DIR / "movil.db"


def ruta_panico() -> Path:
    """Si existe, la web está cerrada por el botón de pánico y no deja hacer nada hasta rearmarla en el PC."""
    return DIR / "PANICO"


_ESQUEMA = """
CREATE TABLE IF NOT EXISTS ajustes (clave TEXT PRIMARY KEY, valor TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS dispositivos (
    id TEXT PRIMARY KEY, nombre TEXT NOT NULL, creado REAL NOT NULL, ultimo REAL NOT NULL DEFAULT 0,
    secreto_hash TEXT NOT NULL, revocado INTEGER NOT NULL DEFAULT 0, activo INTEGER NOT NULL DEFAULT 0,
    push TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS llaves (
    cred_id TEXT PRIMARY KEY, disp_id TEXT NOT NULL, clave_publica BLOB NOT NULL, contador INTEGER NOT NULL,
    creada REAL NOT NULL, usada REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS avisos (
    id INTEGER PRIMARY KEY AUTOINCREMENT, creado REAL NOT NULL, nivel TEXT NOT NULL, titulo TEXT NOT NULL,
    texto TEXT NOT NULL, enlace TEXT NOT NULL DEFAULT '', origen TEXT NOT NULL DEFAULT '',
    visto REAL NOT NULL DEFAULT 0, enviado REAL NOT NULL DEFAULT 0, envios INTEGER NOT NULL DEFAULT 0,
    proximo REAL NOT NULL DEFAULT 0, ack_hash TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS accesos (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, evento TEXT NOT NULL, ok INTEGER NOT NULL,
    disp TEXT NOT NULL DEFAULT '', detalle TEXT NOT NULL DEFAULT '', previo TEXT NOT NULL, hash TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS avisos_pendientes ON avisos (visto, proximo);
"""


@contextmanager
def conexion() -> Iterator[sqlite3.Connection]:
    DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(ruta_db(), timeout=15)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=15000")
        con.executescript(_ESQUEMA)
        yield con
        con.commit()
    finally:
        con.close()


# ---------------------------------------------------------------- secretos (nunca en archivos)
def secreto(servicio: str) -> str:
    if _secretos_prueba is not None:
        return _secretos_prueba.get(servicio, "")
    return keychain(servicio)


def guardar_secreto(servicio: str, valor: str) -> None:
    if _secretos_prueba is not None:
        _secretos_prueba[servicio] = valor
        return
    if sys.platform == "win32":
        from .. import wincred
        if not wincred.write(servicio, valor):
            raise RuntimeError("Windows no ha aceptado guardar la clave.")
    else:
        import subprocess
        subprocess.run(["security", "add-generic-password", "-U", "-s", servicio, "-a", "jarvis", "-w", valor],
                       check=True, capture_output=True)


# ---------------------------------------------------------------- ajustes
def ajuste(clave: str, defecto: Any = None) -> Any:
    with conexion() as con:
        r = con.execute("SELECT valor FROM ajustes WHERE clave = ?", (clave,)).fetchone()
    if r is None:
        return defecto
    try:
        return json.loads(r["valor"])
    except ValueError:
        return defecto


def poner_ajuste(clave: str, valor: Any) -> None:
    with conexion() as con:
        con.execute("INSERT INTO ajustes (clave, valor) VALUES (?, ?) ON CONFLICT(clave) DO UPDATE SET valor = "
                    "excluded.valor", (clave, json.dumps(valor)))


# ---------------------------------------------------------------- registro de accesos (encadenado)
def _huella(previo: str, ts: float, evento: str, ok: bool, disp: str, detalle: str) -> str:
    datos = json.dumps([previo, round(ts, 3), evento, int(ok), disp, detalle], ensure_ascii=False)
    return hashlib.sha256(datos.encode()).hexdigest()


def registrar(evento: str, ok: bool, disp: str = "", detalle: str = "") -> None:
    """Apunta un acceso o una acción. Cada línea lleva la huella de la anterior: si alguien borra o cambia una
    línea del medio, `comprobar_registro()` lo nota."""
    detalle = (detalle or "")[:500]
    with _lock, conexion() as con:
        r = con.execute("SELECT hash FROM accesos ORDER BY id DESC LIMIT 1").fetchone()
        previo = r["hash"] if r else "inicio"
        ts = time.time()
        con.execute("INSERT INTO accesos (ts, evento, ok, disp, detalle, previo, hash) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (ts, evento, int(ok), disp, detalle, previo, _huella(previo, ts, evento, ok, disp, detalle)))


def comprobar_registro() -> tuple[bool, int]:
    """(True, n) si la cadena está entera; (False, id de la primera línea que no cuadra)."""
    previo = "inicio"
    n = 0
    with conexion() as con:
        for r in con.execute("SELECT * FROM accesos ORDER BY id"):
            if r["previo"] != previo or r["hash"] != _huella(previo, r["ts"], r["evento"], bool(r["ok"]), r["disp"],
                                                            r["detalle"]):
                return False, int(r["id"])
            previo = r["hash"]
            n += 1
    return True, n


def ultimos_accesos(n: int = 50) -> list[dict[str, Any]]:
    with conexion() as con:
        return [dict(r) for r in con.execute(
            "SELECT id, ts, evento, ok, disp, detalle FROM accesos ORDER BY id DESC LIMIT ?", (n,))]

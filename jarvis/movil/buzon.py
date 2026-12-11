"""Buzón de avisos de la web móvil: lo que llega al iPhone y su historial.

Dos niveles:
- importante: una notificación (una vez).
- urgente: se repite cada REPETIR_S hasta que la abras, como mucho DURANTE_S. OJO: una web en el iPhone NO puede
  sonar con el móvil en silencio ni en No molestar (eso solo lo pueden hacer apps con «Alertas críticas» de Apple,
  como Pushover). Suena como cualquier notificación, y se repite.

Jarvis (otro proceso) solo escribe en la base con `avisar()`; quien manda los push es el servidor de la web
(`Repartidor`), que mira el buzón cada pocos segundos. Así Jarvis no necesita la clave de los push ni red.
"""
from __future__ import annotations

import secrets
import threading
import time
from typing import Any, Callable

from . import almacen

REPETIR_S = 60          # urgente: otra vez cada minuto…
DURANTE_S = 15 * 60     # …durante 15 min como mucho, hasta que lo abras
URGENTES_HORA = 10      # tope contra bucles (si algo se vuelve loco, no te frían el móvil)
NIVELES = ("importante", "urgente")


def avisar(texto: str, urgente: bool = False, titulo: str = "", enlace: str = "", origen: str = "jarvis") -> str:
    """Mete un aviso en el buzón. Nunca lanza: devuelve '' si ha ido bien o el motivo si no."""
    texto = (texto or "").strip()
    if not texto:
        return "falta el texto"
    nivel = "urgente" if urgente else "importante"
    ahora = time.time()
    try:
        with almacen.conexion() as con:
            if urgente and con.execute("SELECT COUNT(*) FROM avisos WHERE nivel = 'urgente' AND creado > ?",
                                       (ahora - 3600,)).fetchone()[0] >= URGENTES_HORA:
                nivel = "importante"  # se manda igual, pero sin repetir
            repetido = con.execute("SELECT 1 FROM avisos WHERE texto = ? AND creado > ? AND origen = ?",
                                   (texto[:1500], ahora - 120, origen)).fetchone()
            if repetido:
                return "ese mismo aviso ya está en el buzón"
            con.execute("INSERT INTO avisos (creado, nivel, titulo, texto, enlace, origen, proximo) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (ahora, nivel, (titulo or ("URGENTE · Jarvis" if nivel == "urgente" else "Jarvis"))[:120],
                         texto[:1500], enlace[:500] if enlace.startswith("https://") else "", origen[:30], ahora))
        return ""
    except Exception as e:  # noqa: BLE001  (un fallo aquí nunca debe tumbar a Jarvis)
        return f"no se pudo guardar ({type(e).__name__})"


def lista(n: int = 100) -> list[dict[str, Any]]:
    with almacen.conexion() as con:
        return [dict(r) for r in con.execute(
            "SELECT id, creado, nivel, titulo, texto, enlace, origen, visto, envios FROM avisos "
            "ORDER BY id DESC LIMIT ?", (n,))]


def sin_ver() -> int:
    with almacen.conexion() as con:
        return int(con.execute("SELECT COUNT(*) FROM avisos WHERE visto = 0").fetchone()[0])


def marcar_visto(aviso_id: int) -> bool:
    with almacen.conexion() as con:
        return bool(con.execute("UPDATE avisos SET visto = ? WHERE id = ? AND visto = 0",
                                (time.time(), aviso_id)).rowcount)


def marcar_todo_visto() -> int:
    with almacen.conexion() as con:
        return con.execute("UPDATE avisos SET visto = ? WHERE visto = 0", (time.time(),)).rowcount


def _ficha(aviso_id: int) -> str:
    """Ficha de un aviso: HMAC de su número con una clave al azar de esta instalación. Todas las repeticiones de un
    urgente llevan la misma, así que vale tocar cualquiera de ellas."""
    import hashlib
    import hmac
    clave = almacen.ajuste("clave_fichas")
    if not clave:
        clave = secrets.token_hex(32)
        almacen.poner_ajuste("clave_fichas", clave)
    return hmac.new(bytes.fromhex(clave), f"aviso:{aviso_id}".encode(), hashlib.sha256).hexdigest()[:32]


def confirmar(aviso_id: int, ack: str) -> bool:
    """Al tocar la notificación, el iPhone manda la ficha de ese aviso para que deje de repetirse. La ficha solo sirve
    para eso (marcarlo como visto): no da acceso a nada más, así que no hace falta haber entrado."""
    import hmac
    if not ack or len(ack) > 100:
        return False
    if not hmac.compare_digest(_ficha(aviso_id), ack):
        return False
    with almacen.conexion() as con:
        con.execute("UPDATE avisos SET visto = ? WHERE id = ? AND visto = 0", (time.time(), aviso_id))
    return True


# ---------------------------------------------------------------- repartidor (en el servidor de la web)
def _suscripciones() -> list[tuple[str, dict[str, str]]]:
    import json
    with almacen.conexion() as con:
        filas = con.execute("SELECT id, push FROM dispositivos WHERE activo = 1 AND revocado = 0 AND push != ''")
        out = []
        for r in filas:
            try:
                out.append((r["id"], json.loads(r["push"])))
            except ValueError:
                continue
    return out


def repartir(enviar: Callable[[dict[str, str], dict[str, Any], bool], str]) -> int:
    """Una vuelta: manda lo que toca. `enviar(sub, mensaje, urgente)` → 'ok' | 'caducada' | 'error'.
    Devuelve cuántos push han salido bien."""
    ahora = time.time()
    with almacen.conexion() as con:
        toca = [dict(r) for r in con.execute(
            "SELECT * FROM avisos WHERE visto = 0 AND proximo > 0 AND proximo <= ? ORDER BY id LIMIT 20", (ahora,))]
    if not toca:
        return 0
    subs = _suscripciones()
    bien = 0
    for a in toca:
        urgente = a["nivel"] == "urgente"
        mensaje = {"id": a["id"], "titulo": a["titulo"], "texto": a["texto"], "nivel": a["nivel"],
                   "ack": _ficha(a["id"]), "vez": a["envios"] + 1}
        for disp_id, sub in subs:
            r = enviar(sub, mensaje, urgente)
            if r == "ok":
                bien += 1
            elif r == "caducada":
                with almacen.conexion() as con:
                    con.execute("UPDATE dispositivos SET push = '' WHERE id = ?", (disp_id,))
        sigue = urgente and ahora + REPETIR_S < a["creado"] + DURANTE_S
        with almacen.conexion() as con:
            con.execute("UPDATE avisos SET enviado = ?, envios = envios + 1, proximo = ? WHERE id = ?",
                        (ahora, ahora + REPETIR_S if sigue else 0, a["id"]))
    return bien


class Repartidor(threading.Thread):
    """Hilo del servidor que mira el buzón cada `cada_s` segundos."""

    def __init__(self, enviar: Callable[[dict[str, str], dict[str, Any], bool], str], cada_s: float = 5) -> None:
        super().__init__(daemon=True, name="repartidor-avisos")
        self.enviar = enviar
        self.cada_s = cada_s
        self.parar = threading.Event()

    def run(self) -> None:
        while not self.parar.wait(self.cada_s):
            try:
                repartir(self.enviar)
            except Exception:  # noqa: BLE001  (una vuelta mala no para el reparto)
                continue

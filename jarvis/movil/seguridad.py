"""Las piezas de seguridad de la web móvil, sin nada de red: bloqueo tras fallos, sesiones, dispositivos, código de
alta y freno de peticiones. (Para entrar basta Face ID: el código de 6 cifras se quitó el 23/11 a petición suya.)

Por qué así:
- Bloqueo global y en disco: la web es de una sola persona, así que cualquier fallo cuenta, venga de donde venga, y
  reiniciar el servidor no lo borra. Cada vez que se bloquea, el siguiente bloqueo dura más.
- Sesiones en memoria y solo su huella (sha256): si se apaga el servidor, todas se cierran; y aunque alguien leyera
  la memoria o el registro, no vería el valor de la cookie.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable

from . import almacen

ahora: Callable[[], float] = time.time  # las pruebas lo cambian para «adelantar el reloj»

# ---------------------------------------------------------------- bloqueo progresivo
FALLOS_POR_BLOQUEO = 3                                  # cada 3 fallos seguidos, un bloqueo…
ESCALA_S = (60, 5 * 60, 15 * 60, 60 * 60, 24 * 3600)   # …de 1 min, 5 min, 15 min, 1 h y, a partir de ahí, 24 h
_bloqueo_lock = threading.Lock()


def segundos_bloqueado() -> int:
    hasta = float(almacen.ajuste("bloqueo_hasta", 0) or 0)
    return max(0, int(hasta - ahora() + 0.999))


def apuntar_fallo(motivo: str, disp: str = "") -> int:
    """Cuenta un intento fallido. Devuelve los segundos de bloqueo si este fallo lo ha provocado (0 si no)."""
    with _bloqueo_lock:
        fallos = int(almacen.ajuste("bloqueo_fallos", 0) or 0) + 1
        nivel = int(almacen.ajuste("bloqueo_nivel", 0) or 0)
        bloqueo = 0
        if fallos >= FALLOS_POR_BLOQUEO:
            bloqueo = ESCALA_S[min(nivel, len(ESCALA_S) - 1)]
            almacen.poner_ajuste("bloqueo_hasta", ahora() + bloqueo)
            almacen.poner_ajuste("bloqueo_nivel", nivel + 1)
            fallos = 0
        almacen.poner_ajuste("bloqueo_fallos", fallos)
    almacen.registrar("fallo", False, disp, motivo)
    if bloqueo:
        almacen.registrar("bloqueo", False, disp, f"{bloqueo // 60 or 1} min tras varios fallos")
    return bloqueo


def entrada_correcta() -> None:
    """Tras entrar bien, el contador vuelve a cero (los bloqueos ya cumplidos no se arrastran)."""
    with _bloqueo_lock:
        almacen.poner_ajuste("bloqueo_fallos", 0)
        almacen.poner_ajuste("bloqueo_nivel", 0)


def texto_espera(segundos: int) -> str:
    if segundos >= 3600:
        h = round(segundos / 3600)
        return f"{h} hora{'s' if h != 1 else ''}"
    m = max(1, round(segundos / 60))
    return f"{m} minuto{'s' if m != 1 else ''}" if segundos >= 60 else f"{segundos} segundos"


# ---------------------------------------------------------------- dispositivos
def huella(valor: str) -> str:
    return hashlib.sha256(valor.encode()).hexdigest()


def nuevo_dispositivo(nombre: str) -> tuple[str, str]:
    """Crea un dispositivo aún sin activar. Devuelve (id, valor de su cookie). La cookie lleva un secreto que solo
    tiene ese iPhone: aunque tu llave de Face ID se copie a otro aparato por iCloud, sin esta cookie no entra."""
    disp_id = secrets.token_urlsafe(9)
    secreto = secrets.token_urlsafe(32)
    with almacen.conexion() as con:
        con.execute("INSERT INTO dispositivos (id, nombre, creado, secreto_hash) VALUES (?, ?, ?, ?)",
                    (disp_id, nombre[:60] or "iPhone", ahora(), huella(secreto)))
    return disp_id, f"{disp_id}.{secreto}"


def dispositivo_de_cookie(valor: str | None, incluso_inactivo: bool = False) -> str | None:
    """El id del dispositivo si la cookie es buena, no está revocado y (salvo en el alta) ya está activado."""
    if not valor or "." not in valor or len(valor) > 200:
        return None
    disp_id, secreto = valor.split(".", 1)
    with almacen.conexion() as con:
        r = con.execute("SELECT secreto_hash, revocado, activo FROM dispositivos WHERE id = ?", (disp_id,)).fetchone()
    if r is None or r["revocado"] or not (r["activo"] or incluso_inactivo):
        return None
    return disp_id if hmac.compare_digest(r["secreto_hash"], huella(secreto)) else None


def activar_dispositivo(disp_id: str) -> None:
    with almacen.conexion() as con:
        con.execute("UPDATE dispositivos SET activo = 1, ultimo = ? WHERE id = ?", (ahora(), disp_id))


def dispositivos() -> list[dict]:
    with almacen.conexion() as con:
        filas = con.execute("SELECT d.id, d.nombre, d.creado, d.ultimo, d.revocado, d.activo, d.push != '' AS push, "
                            "(SELECT COUNT(*) FROM llaves l WHERE l.disp_id = d.id) AS llaves "
                            "FROM dispositivos d ORDER BY d.creado").fetchall()
    return [dict(r) for r in filas]


def revocar_dispositivo(disp_id: str) -> bool:
    with almacen.conexion() as con:
        n = con.execute("UPDATE dispositivos SET revocado = 1, push = '' WHERE id = ? AND revocado = 0",
                        (disp_id,)).rowcount
        con.execute("DELETE FROM llaves WHERE disp_id = ?", (disp_id,))
    SESIONES.cerrar_dispositivo(disp_id)
    return bool(n)


def revocar_todo() -> int:
    with almacen.conexion() as con:
        n = con.execute("UPDATE dispositivos SET revocado = 1, push = '' WHERE revocado = 0").rowcount
        con.execute("DELETE FROM llaves")
        con.execute("DELETE FROM dispositivos WHERE activo = 0")
    SESIONES.cerrar_todas()
    return n


def hay_dispositivos() -> bool:
    with almacen.conexion() as con:
        return bool(con.execute("SELECT 1 FROM dispositivos WHERE activo = 1 AND revocado = 0").fetchone())


# ---------------------------------------------------------------- código de alta (se genera en el PC)
ALTA_VALIDEZ_S = 10 * 60


def nuevo_codigo_alta() -> str:
    """Código de un solo uso para dar de alta un iPhone. Solo se puede crear desde el PC (python -m jarvis.movil
    --alta): quien no esté delante del PC no puede añadir aparatos."""
    alfabeto = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # sin 0/O ni 1/I, que se confunden
    codigo = "".join(secrets.choice(alfabeto) for _ in range(10))
    almacen.poner_ajuste("alta", {"huella": huella(codigo), "caduca": ahora() + ALTA_VALIDEZ_S})
    return f"{codigo[:5]}-{codigo[5:]}"


def comprobar_codigo_alta(codigo: str, gastar: bool = False) -> bool:
    limpio = "".join(ch for ch in (codigo or "").upper() if ch.isalnum())
    alta = almacen.ajuste("alta") or {}
    if not limpio or not alta or ahora() > float(alta.get("caduca", 0)):
        return False
    if not hmac.compare_digest(alta.get("huella", ""), huella(limpio)):
        return False
    if gastar:
        almacen.poner_ajuste("alta", {})
    return True


# ---------------------------------------------------------------- sesiones
INACTIVIDAD_S = 15 * 60
MAXIMO_S = 8 * 3600


@dataclass
class Sesion:
    disp: str
    csrf: str
    creada: float = field(default_factory=lambda: ahora())
    ultima: float = field(default_factory=lambda: ahora())


class Sesiones:
    def __init__(self) -> None:
        self._s: dict[str, Sesion] = {}
        self._lock = threading.Lock()

    def crear(self, disp: str) -> tuple[str, Sesion]:
        token = secrets.token_urlsafe(32)
        s = Sesion(disp=disp, csrf=secrets.token_urlsafe(24))
        with self._lock:
            self._s[huella(token)] = s
        return token, s

    def leer(self, token: str | None, tocar: bool = True) -> Sesion | None:
        if not token or len(token) > 100:
            return None
        clave = huella(token)
        with self._lock:
            s = self._s.get(clave)
            if s is None:
                return None
            t = ahora()
            if t - s.ultima > INACTIVIDAD_S or t - s.creada > MAXIMO_S:
                del self._s[clave]
                return None
            if tocar:
                s.ultima = t
            return s

    def cerrar(self, token: str | None) -> None:
        if token:
            with self._lock:
                self._s.pop(huella(token), None)

    def cerrar_dispositivo(self, disp: str) -> None:
        with self._lock:
            for k in [k for k, s in self._s.items() if s.disp == disp]:
                del self._s[k]

    def cerrar_todas(self) -> None:
        with self._lock:
            self._s.clear()

    def cuantas(self) -> int:
        return len(self._s)


SESIONES = Sesiones()


# ---------------------------------------------------------------- pasos de entrada a medias (2 min)
class Pasos:
    """El estado entre «te pido Face ID» y «te pido el código»: reto de WebAuthn, dispositivo y qué falta."""

    VIDA_S = 120
    VIDA_ALTA_S = 15 * 60

    def __init__(self) -> None:
        self._p: dict[str, dict] = {}
        self._lock = threading.Lock()

    def crear(self, datos: dict, vida_s: float | None = None) -> str:
        """`vida_s`: el alta dura más (hay que ir a la app de códigos y volver)."""
        token = secrets.token_urlsafe(24)
        with self._lock:
            t = ahora()
            for k in [k for k, v in self._p.items() if t - v["_t"] > v["_vida"]]:
                del self._p[k]
            self._p[huella(token)] = {**datos, "_t": t, "_vida": vida_s or self.VIDA_S}
        return token

    def leer(self, token: str | None) -> dict | None:
        if not token or len(token) > 100:
            return None
        with self._lock:
            p = self._p.get(huella(token))
            if p is None or ahora() - p["_t"] > p["_vida"]:
                return None
            return p

    def gastar(self, token: str | None) -> None:
        if token:
            with self._lock:
                self._p.pop(huella(token), None)

    def vaciar(self) -> None:
        with self._lock:
            self._p.clear()


PASOS = Pasos()


# ---------------------------------------------------------------- freno de peticiones
class Freno:
    """Ventana deslizante: como mucho `maximo` peticiones en `ventana_s`. Global (la web es de una persona)."""

    def __init__(self, maximo: int, ventana_s: float) -> None:
        self.maximo = maximo
        self.ventana_s = ventana_s
        self._t: deque[float] = deque()
        self._lock = threading.Lock()

    def permitir(self) -> bool:
        t = ahora()
        with self._lock:
            while self._t and t - self._t[0] > self.ventana_s:
                self._t.popleft()
            if len(self._t) >= self.maximo:
                return False
            self._t.append(t)
            return True

    def vaciar(self) -> None:
        with self._lock:
            self._t.clear()


FRENO_GENERAL = Freno(240, 60)   # todo /api: de sobra para una persona, corta un bucle o un barrido
FRENO_ENTRADA = Freno(20, 60)    # alta y entrada: además del bloqueo por fallos


# ---------------------------------------------------------------- pánico
def en_panico() -> bool:
    return almacen.ruta_panico().exists()


def activar_panico(origen: str) -> int:
    """Cierra todas las sesiones, revoca todos los aparatos y deja la web cerrada hasta rearmarla en el PC."""
    almacen.DIR.mkdir(parents=True, exist_ok=True)
    almacen.ruta_panico().write_text(f"{time.strftime('%Y-%m-%d %H:%M:%S')} · {origen}\n", encoding="utf-8")
    n = revocar_todo()
    PASOS.vaciar()
    almacen.poner_ajuste("alta", {})
    almacen.registrar("panico", True, "", f"desde {origen}; {n} aparato(s) revocado(s)")
    return n


def rearmar() -> None:
    almacen.ruta_panico().unlink(missing_ok=True)
    almacen.registrar("rearmar", True, "", "desde el PC")

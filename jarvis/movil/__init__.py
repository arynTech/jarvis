"""Web móvil privada de Jarvis (PWA para el iPhone): ver el estado del PC y de Jarvis, lo programado
y los avisos importantes/urgentes. Solo lectura; para pedirle
cosas a Jarvis, un botón abre tu chat de Telegram con el bot.

Lo que usa el resto de Jarvis:
- `avisar(texto, urgente, titulo, enlace)`: mete un aviso en el buzón de la web (nunca lanza).
- `vigilar()`: con Jarvis abierto, arranca el servidor de la web si lo has activado
  (python -m jarvis.movil --con-jarvis si) y lo vuelve a arrancar si se cae.

Todo lo demás está en servidor.py (y los pasos para ponerla en marcha, en docs/WEB-MOVIL.md).
"""
from __future__ import annotations

import socket
import subprocess
import sys

from .. import config


def avisar(texto: str, urgente: bool = False, titulo: str = "", enlace: str = "", origen: str = "jarvis") -> str:
    from . import buzon
    return buzon.avisar(texto, urgente=urgente, titulo=titulo, enlace=enlace, origen=origen)


def activa() -> bool:
    """¿Hay al menos un iPhone dado de alta? (si no, no tiene sentido llenar el buzón)."""
    try:
        from . import almacen, seguridad
        return almacen.ruta_db().exists() and seguridad.hay_dispositivos()
    except Exception:  # noqa: BLE001
        return False


def _puerto_ocupado(puerto: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", puerto)) == 0


def arrancar_si_toca() -> str:
    """Si lo has activado, arranca el servidor de la web aparte (sigue vivo aunque Jarvis se reinicie)."""
    try:
        from . import almacen
        if not almacen.ruta_db().exists() or not almacen.ajuste("con_jarvis", False):
            return "desactivado"
        from .servidor import config as cfg
        c = cfg()
        if not c["host"]:
            return "sin configurar"
        if _puerto_ocupado(c["puerto"]):
            return "ya en marcha"
        almacen.DIR.mkdir(parents=True, exist_ok=True)
        log = open(almacen.DIR / "servidor.log", "a", encoding="utf-8")  # noqa: SIM115  (lo hereda el proceso)
        banderas = 0
        if sys.platform == "win32":
            banderas = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED, NEW_PROCESS_GROUP, NO_WINDOW
        # El python del .venv (el de Jarvis puede ser el de base, que no tiene los paquetes)
        venv = config.PROJECT_DIR / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
        python = str(venv) if venv.exists() else sys.executable
        subprocess.Popen([python, "-m", "jarvis.movil"], cwd=str(config.PROJECT_DIR), stdout=log,
                         stderr=log, stdin=subprocess.DEVNULL, creationflags=banderas, close_fds=True)
        return "arrancado"
    except Exception as e:  # noqa: BLE001  (la web nunca debe impedir que Jarvis arranque)
        return f"error: {type(e).__name__}"


def vigilar(cada_s: float = 60) -> None:
    """Mientras Jarvis esté abierto, mira cada minuto que la web siga en marcha y, si no, la arranca (por si se
    configuró con Jarvis ya abierto, se cayó o alguien cerró su ventana). Si no está activada, no hace nada."""
    import time
    while True:
        arrancar_si_toca()
        time.sleep(cada_s)

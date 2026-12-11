"""Lo que enseña la web móvil, todo de SOLO LECTURA.

Nada de aquí habla con el cerebro de Jarvis ni puede pedirle que haga cosas: la web no tiene ninguna vía hacia él.
Para pedirle algo, la web enseña un botón que abre tu chat de Telegram con el bot (sin tu sesión de Telegram, ese
botón no le sirve a nadie).

Cada dato va con su caché, para que recargar la web no castigue al PC ni a servicios de fuera.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from ..config import CONFIG, DATA_DIR

IS_WIN = sys.platform == "win32"


class _Cache:
    def __init__(self) -> None:
        self._d: dict[str, tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def dame(self, clave: str, vida_s: float, hacer: Callable[[], Any]) -> Any:
        with self._lock:
            v = self._d.get(clave)
            if v and time.time() - v[0] < vida_s:
                return v[1]
        valor = hacer()
        with self._lock:
            self._d[clave] = (time.time(), valor)
        return valor

    def olvidar(self, clave: str) -> None:
        with self._lock:
            self._d.pop(clave, None)


CACHE = _Cache()


# ---------------------------------------------------------------- el PC
def pc() -> dict[str, Any]:
    def hacer() -> dict[str, Any]:
        nombre = os.environ.get("COMPUTERNAME") or (os.uname().nodename if hasattr(os, "uname") else "")
        out: dict[str, Any] = {"nombre": nombre}
        try:
            d = shutil.disk_usage(Path.home().anchor or "/")
            out["disco_libre_gb"] = round(d.free / 1e9, 1)
            out["disco_pct"] = round(100 * d.used / d.total)
        except OSError:
            pass
        if IS_WIN:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.windll.kernel32
            k32.GetTickCount64.restype = ctypes.c_ulonglong
            out["encendido_h"] = round(k32.GetTickCount64() / 3_600_000, 1)

            class MEM(ctypes.Structure):
                _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            m = MEM()
            m.dwLength = ctypes.sizeof(MEM)
            if k32.GlobalMemoryStatusEx(ctypes.byref(m)):
                out["memoria_pct"] = int(m.dwMemoryLoad)

            class BATT(ctypes.Structure):
                _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
                            ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
                            ("BatteryLifeTime", wintypes.DWORD), ("BatteryFullLifeTime", wintypes.DWORD)]
            b = BATT()
            if k32.GetSystemPowerStatus(ctypes.byref(b)) and b.BatteryFlag != 128 and b.BatteryLifePercent <= 100:
                out["bateria_pct"] = int(b.BatteryLifePercent)
                out["enchufado"] = b.ACLineStatus == 1
        return out
    return CACHE.dame("pc", 30, hacer)


def _jarvis_en_marcha() -> bool | None:
    """¿Está abierto Jarvis (la ventana o el bot de Telegram)? Mira la lista de procesos sin tocar nada de Jarvis."""
    if not IS_WIN:
        r = subprocess.run(["pgrep", "-f", "jarvis.(ui_app|main|telegram_bot)"], capture_output=True)
        return r.returncode == 0
    orden = ("(Get-CimInstance Win32_Process -Filter \"CommandLine like '%jarvis.ui_app%' or CommandLine like "
             "'%jarvis.main%' or CommandLine like '%jarvis.telegram_bot%'\" | Measure-Object).Count")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", orden], capture_output=True,
                           text=True, timeout=20, creationflags=0x08000000)  # CREATE_NO_WINDOW
        return int((r.stdout or "0").strip() or 0) > 0
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def jarvis() -> dict[str, Any]:
    def hacer() -> dict[str, Any]:
        out: dict[str, Any] = {"en_marcha": _jarvis_en_marcha()}
        log = DATA_DIR / "jarvis-log.txt"
        try:
            out["ultima_actividad"] = log.stat().st_mtime
        except OSError:
            pass
        out["telegram"] = bool(CONFIG.telegram_token and CONFIG.telegram_chat_id)
        return out
    return CACHE.dame("jarvis", 60, hacer)


def avisos_pendientes(n: int = 8) -> list[dict[str, Any]]:
    """Recordatorios y tareas que Jarvis tiene programados (solo verlos)."""
    def hacer() -> list[dict[str, Any]]:
        try:
            from .. import avisos
            pend = avisos.pending()
        except Exception:  # noqa: BLE001
            return []
        return [{"cuando": a.get("when", ""), "texto": str(a.get("text", ""))[:200],
                 "tipo": a.get("kind") or "aviso", "repite": a.get("repeat") or ""} for a in pend[:n]]
    return CACHE.dame("avisos_jarvis", 60, hacer)


# ---------------------------------------------------------------- Telegram (para pedirle cosas a Jarvis)
def telegram_url() -> str:
    """https://t.me/<bot>: abre tu chat con Jarvis en Telegram. El nombre del bot se pregunta una vez a Telegram."""
    from . import almacen
    nombre = almacen.ajuste("telegram_bot", "")
    if nombre:
        return f"https://t.me/{nombre}"
    if not CONFIG.telegram_token:
        return ""
    try:
        from ..telegram_bot import _api
        r = _api("getMe")
        nombre = str((r or {}).get("username") or "") if isinstance(r, dict) else ""
    except Exception:  # noqa: BLE001
        nombre = ""
    if nombre and nombre.replace("_", "").isalnum():
        almacen.poner_ajuste("telegram_bot", nombre)
        return f"https://t.me/{nombre}"
    return ""


def resumen() -> dict[str, Any]:
    """Todo lo de la pantalla principal de una vez."""
    from . import buzon
    return {"pc": pc(), "jarvis": jarvis(), "recordatorios": avisos_pendientes(), "sin_ver": buzon.sin_ver(),
            "telegram": telegram_url(), "ahora": time.time(), "plataforma": sys.platform}

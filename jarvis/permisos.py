"""Permisos recordados: lo que le has dicho «Permitir siempre» ya no te lo vuelve a preguntar.

Cada pregunta de permiso (tools._permission) se puede contestar con «No», «Una vez» o «Siempre». Con «Siempre» se
guarda aquí la acción exacta (la misma herramienta con lo mismo: el mismo comando, la misma ruta, el mismo botón),
no una familia de acciones: permitir siempre «rm ~/Downloads/foto.jpg» no deja borrar otra cosa.

Dos excepciones, por seguridad:
- Si en esa petición Jarvis ha leído contenido de fuera (correo, web…: guard.turn_state «tainted»), se pregunta
  igual: ese contenido podría intentar que repita justo una acción ya permitida.
- Quitarlos: desde la app del iPhone (Ajustes › Permisos recordados) o borrando ~/.jarvis/permisos.json.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from typing import Any

from .config import DATA_DIR

ARCHIVO = DATA_DIR / "permisos.json"
SIEMPRE = "siempre"  # lo que devuelve una confirmación contestada con «Permitir siempre» (cuenta como sí)
_lock = threading.Lock()


def _clave(name: str, args: dict[str, Any]) -> str:
    """La acción exacta: herramienta + argumentos (sin espacios de más), resumida en un hash."""
    limpio = {k: (re.sub(r"\s+", " ", v).strip() if isinstance(v, str) else v) for k, v in sorted(args.items())}
    return hashlib.sha256(f"{name}\n{json.dumps(limpio, ensure_ascii=False, sort_keys=True)}".encode()).hexdigest()[:24]


def _leer() -> dict[str, dict[str, Any]]:
    try:
        datos = json.loads(ARCHIVO.read_text(encoding="utf-8"))
        return datos if isinstance(datos, dict) else {}
    except (OSError, ValueError):
        return {}


def _escribir(datos: dict[str, dict[str, Any]]) -> None:
    tmp = ARCHIVO.with_suffix(".tmp")
    tmp.write_text(json.dumps(datos, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(ARCHIVO)


def permitido(name: str, args: dict[str, Any]) -> bool:
    with _lock:
        datos = _leer()
        clave = _clave(name, args)
        if clave not in datos:
            return False
        datos[clave]["usado"] = time.time()
        datos[clave]["veces"] = int(datos[clave].get("veces", 0)) + 1
        _escribir(datos)
        return True


def guardar(name: str, args: dict[str, Any], descripcion: str) -> None:
    with _lock:
        datos = _leer()
        datos[_clave(name, args)] = {"herramienta": name, "accion": descripcion[:300], "desde": time.time(),
                                     "usado": time.time(), "veces": 0}
        _escribir(datos)


def lista() -> list[dict[str, Any]]:
    """Los permisos recordados, el más reciente primero: [{id, herramienta, accion, desde, usado, veces}]."""
    with _lock:
        datos = _leer()
    return sorted(({"id": k, **v} for k, v in datos.items()), key=lambda p: -float(p.get("desde", 0)))


def quitar(pid: str) -> bool:
    with _lock:
        datos = _leer()
        if datos.pop(pid, None) is None:
            return False
        _escribir(datos)
        return True


def quitar_todos() -> int:
    with _lock:
        n = len(_leer())
        _escribir({})
        return n

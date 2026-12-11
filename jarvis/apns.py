"""Notificaciones push a la app del iPhone (Apple Push Notification service), sin dependencias nuevas.

Para qué: que el iPhone se entere con la app cerrada (tarea terminada, permiso pendiente, avisos) y que la actividad
en directo de la Dynamic Island siga al día aunque la app esté en segundo plano (iOS la congela a los ~30 s).

Cómo: APNs con una clave de equipo (.p8, «Apple Push Notifications service» en developer.apple.com › Keys). El
token del proveedor es un JWT ES256 firmado con esa clave (vale 1 h; se renueva a los 50 min). APNs solo habla
HTTP/2: lo manda `curl --http2`, que viene con macOS, para no añadir h2 al entorno.

Configuración (en `.env`): `JARVIS_APNS_KEY_ID` = el Key ID de la clave, `JARVIS_APNS_TEAM` = tu Team ID de Apple y
`JARVIS_APNS_TOPIC` = el identificador (bundle id) con el que compilaste la app del iPhone. La clave, en el llavero
(`jarvis-apns-key`, el contenido del .p8) o en `~/.appstoreconnect/private_keys/AuthKey_<KeyID>.p8`. Nunca en el
repositorio ni en el registro. Sin clave, todo sigue igual que antes, solo que sin push.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from rich.console import Console

console = Console()
EQUIPO = os.environ.get("JARVIS_APNS_TEAM", "").strip()
TEMA = os.environ.get("JARVIS_APNS_TOPIC", "").strip()
_jwt = {"token": "", "hasta": 0.0}
_lock = threading.Lock()


def _key_id() -> str:
    return os.environ.get("JARVIS_APNS_KEY_ID", "").strip()


def _clave() -> bytes | None:
    from .config import keychain
    pem = keychain("jarvis-apns-key")
    if pem:
        return pem.replace("\\n", "\n").encode()
    kid = _key_id()
    archivo = Path.home() / ".appstoreconnect" / "private_keys" / f"AuthKey_{kid}.p8"
    return archivo.read_bytes() if kid and archivo.exists() else None


def configurado() -> bool:
    return bool(_key_id() and EQUIPO and TEMA and _clave())


def _b64(d: bytes) -> bytes:
    return base64.urlsafe_b64encode(d).rstrip(b"=")


def _token_proveedor() -> str:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, utils
    with _lock:
        if _jwt["hasta"] > time.time():
            return _jwt["token"]
        clave = serialization.load_pem_private_key(_clave() or b"", None)
        cabecera = _b64(json.dumps({"alg": "ES256", "kid": _key_id()}).encode())
        cuerpo = _b64(json.dumps({"iss": EQUIPO, "iat": int(time.time())}).encode())
        r, s = utils.decode_dss_signature(clave.sign(cabecera + b"." + cuerpo, ec.ECDSA(hashes.SHA256())))  # type: ignore[union-attr]
        token = (cabecera + b"." + cuerpo + b"." + _b64(r.to_bytes(32, "big") + s.to_bytes(32, "big"))).decode()
        _jwt.update(token=token, hasta=time.time() + 50 * 60)
        return token


def enviar(token: str, carga: dict[str, Any], *, tipo: str = "alert", entorno: str = "produccion",
           prioridad: int = 10, colapso: str = "") -> tuple[int, str]:
    """Manda una notificación. Devuelve (código HTTP, motivo). 410 o BadDeviceToken = el token ya no vale."""
    if not configurado():
        return 0, "sin clave"
    tema = TEMA + (".push-type.liveactivity" if tipo == "liveactivity" else "")
    host = "api.push.apple.com" if entorno == "produccion" else "api.sandbox.push.apple.com"
    cabeceras = [f"authorization: bearer {_token_proveedor()}", f"apns-topic: {tema}", f"apns-push-type: {tipo}",
                 f"apns-priority: {prioridad}", "content-type: application/json"]
    if colapso:
        cabeceras.append(f"apns-collapse-id: {colapso[:64]}")
    # Las cabeceras (con el token del proveedor) van por un archivo de configuración de curl y no por la línea de
    # órdenes, que cualquier proceso puede leer con `ps`
    with tempfile.TemporaryDirectory() as tmp:
        cuerpo = Path(tmp) / "carga.json"
        cuerpo.write_text(json.dumps(carga, ensure_ascii=False))
        conf = Path(tmp) / "curl.conf"
        conf.write_text("".join(f'header = "{c}"\n' for c in cabeceras) + f'data-binary = "@{cuerpo}"\n')
        conf.chmod(0o600)
        try:
            p = subprocess.run(["curl", "-sS", "--http2", "-m", "15", "-K", str(conf), "-o", "-", "-w", "\n%{http_code}",
                                f"https://{host}/3/device/{token}"], capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired) as e:
            return 0, str(e)
    salida = p.stdout.rsplit("\n", 1)
    codigo = int(salida[-1]) if salida[-1].isdigit() else 0
    motivo = ""
    if codigo != 200 and len(salida) > 1 and salida[0].strip():
        try:
            motivo = json.loads(salida[0]).get("reason", "")
        except ValueError:
            motivo = salida[0][:120]
    if codigo not in (200, 410) and motivo != "BadDeviceToken":
        console.print(f"[yellow]Push al iPhone: {codigo} {motivo or p.stderr.strip()[:120]}[/]")
    return codigo, motivo


def alerta(titulo: str, texto: str, *, categoria: str, urgente: bool = False) -> dict[str, Any]:
    """La carga de una notificación normal. `categoria` (tarea, aprobacion, avisos) la usa la app para decidir si
    enseñarla estando abierta."""
    aps: dict[str, Any] = {"alert": {"title": titulo, "body": texto[:300]}, "sound": "default", "thread-id": categoria}
    if urgente:
        aps["interruption-level"] = "time-sensitive"
    return {"aps": aps, "categoria": categoria}


def actividad(estado: str, texto: str, *, terminar: bool = False) -> dict[str, Any]:
    """La carga para poner al día (o cerrar) la actividad en directo de la Dynamic Island."""
    ahora = int(time.time())
    aps: dict[str, Any] = {"timestamp": ahora, "event": "end" if terminar else "update",
                           "content-state": {"estado": estado, "texto": texto[:120]}}
    if terminar:
        aps["dismissal-date"] = ahora + 6
    else:
        aps["stale-date"] = ahora + 15 * 60
    return {"aps": aps}

"""Avisos push estándar de la web (Web Push), sin servicios de terceros aparte del de Apple/Google que ya usa el
navegador.

- VAPID (RFC 8292): el servidor firma cada envío con su clave; el servicio push solo entrega a la web que se
  suscribió con esa clave pública.
- Cifrado aes128gcm (RFC 8291): el texto va cifrado de punta a punta; Apple/Google solo ven bytes.

La clave privada vive en el Administrador de credenciales (`jarvis-movil-vapid`), nunca en archivos.
Solo se envía a direcciones de servicios push conocidos (una suscripción falsa no puede hacer que el PC llame a una
dirección cualquiera).
"""
from __future__ import annotations

import base64
import json
import os
import struct
import time
from typing import Any
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from . import almacen

# Servicios push de los navegadores (Safari/iPhone, Chrome/Android, Firefox, Edge)
SERVICIOS = ("web.push.apple.com", "fcm.googleapis.com", "push.services.mozilla.com", "notify.windows.com")
REGISTRO_BYTES = 4096


def b64u(datos: bytes) -> str:
    return base64.urlsafe_b64encode(datos).decode().rstrip("=")


def de_b64u(texto: str) -> bytes:
    return base64.urlsafe_b64decode(texto + "=" * (-len(texto) % 4))


# ---------------------------------------------------------------- clave VAPID
def _clave_privada() -> ec.EllipticCurvePrivateKey:
    pem = almacen.secreto(almacen.SECRETO_VAPID)
    if not pem:
        clave = ec.generate_private_key(ec.SECP256R1())
        pem = clave.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()).decode()
        almacen.guardar_secreto(almacen.SECRETO_VAPID, pem)
        return clave
    clave = serialization.load_pem_private_key(pem.encode(), password=None)
    assert isinstance(clave, ec.EllipticCurvePrivateKey)
    return clave


def _publica_bytes(clave: ec.EllipticCurvePrivateKey | ec.EllipticCurvePublicKey) -> bytes:
    pub = clave.public_key() if isinstance(clave, ec.EllipticCurvePrivateKey) else clave
    return pub.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def clave_publica() -> str:
    """La que la web le da al navegador al suscribirse (applicationServerKey)."""
    return b64u(_publica_bytes(_clave_privada()))


def _jwt(audiencia: str, sujeto: str, clave: ec.EllipticCurvePrivateKey) -> str:
    cab = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    cuerpo = b64u(json.dumps({"aud": audiencia, "exp": int(time.time()) + 12 * 3600, "sub": sujeto},
                             separators=(",", ":")).encode())
    firma_der = clave.sign(f"{cab}.{cuerpo}".encode(), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(firma_der)
    return f"{cab}.{cuerpo}.{b64u(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"


# ---------------------------------------------------------------- cifrado RFC 8291
def _hkdf(sal: bytes, ikm: bytes, info: bytes, largo: int) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=largo, salt=sal, info=info).derive(ikm)


def cifrar(datos: bytes, p256dh: str, auth: str, sal: bytes | None = None,
           efimera: ec.EllipticCurvePrivateKey | None = None) -> bytes:
    """Cuerpo aes128gcm listo para mandar. `sal` y `efimera` solo se fijan en las pruebas."""
    ua_pub_bytes = de_b64u(p256dh)
    secreto_auth = de_b64u(auth)
    ua_pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub_bytes)
    efimera = efimera or ec.generate_private_key(ec.SECP256R1())
    as_pub_bytes = _publica_bytes(efimera)
    compartido = efimera.exchange(ec.ECDH(), ua_pub)
    ikm = _hkdf(secreto_auth, compartido, b"WebPush: info\x00" + ua_pub_bytes + as_pub_bytes, 32)
    sal = sal or os.urandom(16)
    cek = _hkdf(sal, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(sal, ikm, b"Content-Encoding: nonce\x00", 12)
    cifrado = AESGCM(cek).encrypt(nonce, datos + b"\x02", None)  # \x02: último (y único) registro
    return sal + struct.pack(">IB", REGISTRO_BYTES, len(as_pub_bytes)) + as_pub_bytes + cifrado


def descifrar(cuerpo: bytes, privada_ua: ec.EllipticCurvePrivateKey, auth: bytes) -> bytes:
    """Lo que hace el iPhone al recibirlo. Solo para las pruebas (comprobar que el cifrado es correcto)."""
    sal, rs, idlen = cuerpo[:16], struct.unpack(">I", cuerpo[16:20])[0], cuerpo[20]
    as_pub_bytes = cuerpo[21:21 + idlen]
    assert rs == REGISTRO_BYTES
    ua_pub_bytes = _publica_bytes(privada_ua)
    as_pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub_bytes)
    compartido = privada_ua.exchange(ec.ECDH(), as_pub)
    ikm = _hkdf(auth, compartido, b"WebPush: info\x00" + ua_pub_bytes + as_pub_bytes, 32)
    cek = _hkdf(sal, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(sal, ikm, b"Content-Encoding: nonce\x00", 12)
    claro = AESGCM(cek).decrypt(nonce, cuerpo[21 + idlen:], None)
    return claro.rstrip(b"\x00")[:-1]


# ---------------------------------------------------------------- suscripciones
def suscripcion_valida(sub: Any) -> dict[str, str] | None:
    """Normaliza lo que manda el navegador; None si no es de un servicio push conocido."""
    if not isinstance(sub, dict):
        return None
    endpoint = str(sub.get("endpoint") or "")
    claves = sub.get("keys") if isinstance(sub.get("keys"), dict) else {}
    p256dh, auth = str(claves.get("p256dh") or ""), str(claves.get("auth") or "")
    partes = urlsplit(endpoint)
    host = (partes.hostname or "").lower()
    if partes.scheme != "https" or len(endpoint) > 1000 or not any(host == s or host.endswith("." + s)
                                                                    for s in SERVICIOS):
        return None
    try:
        if len(de_b64u(p256dh)) != 65 or len(de_b64u(auth)) != 16:
            return None
    except (ValueError, TypeError):
        return None
    return {"endpoint": endpoint, "p256dh": p256dh, "auth": auth}


def _post(url: str, cuerpo: bytes, cabeceras: dict[str, str]) -> int:
    """Manda la petición al servicio push. Aparte para que las pruebas lo cambien."""
    import httpx

    from ..config import tls_verify
    r = httpx.post(url, content=cuerpo, headers=cabeceras, timeout=15, verify=tls_verify())
    return r.status_code


def enviar(sub: dict[str, str], mensaje: dict[str, Any], urgente: bool, sujeto: str) -> str:
    """'ok', 'caducada' (hay que olvidar la suscripción) o 'error'."""
    clave = _clave_privada()
    partes = urlsplit(sub["endpoint"])
    cuerpo = cifrar(json.dumps(mensaje, ensure_ascii=False).encode()[:3000], sub["p256dh"], sub["auth"])
    cabeceras = {
        "Authorization": f"vapid t={_jwt(f'{partes.scheme}://{partes.netloc}', sujeto, clave)}, "
                         f"k={b64u(_publica_bytes(clave))}",
        "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream",
        "TTL": "900" if urgente else "86400", "Urgency": "high" if urgente else "normal",
    }
    try:
        codigo = _post(sub["endpoint"], cuerpo, cabeceras)
    except Exception:  # noqa: BLE001  (sin internet: se reintenta en la siguiente vuelta)
        return "error"
    if codigo in (404, 410):
        return "caducada"
    return "ok" if 200 <= codigo < 300 else "error"

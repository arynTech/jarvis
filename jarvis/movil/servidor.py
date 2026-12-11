"""Servidor de la web móvil privada de Jarvis (Starlette + uvicorn).

Escucha SOLO en 127.0.0.1: desde internet no hay ningún puerto abierto. El iPhone llega por Tailscale («tailscale
serve» publica https://<pc>.<tu-red>.ts.net solo dentro de tu red privada y pone el certificado HTTPS).

Capas, de fuera a dentro:
1. Tailscale: solo tus aparatos ven la dirección.
2. Host y origen: solo se contesta al nombre configurado (corta trucos de «DNS rebinding») y toda petición que cambia
   algo tiene que venir de la propia web (cabecera Origin), en JSON y con la ficha CSRF de la sesión.
3. Entrada: cookie del aparato dado de alta + Face ID (passkey con verificación obligatoria). El alta de un aparato
   pide además un código de un solo uso sacado en el PC. (El código de 6 cifras se quitó el 23/11 a petición suya.)
4. Sesión corta (15 min sin usarla, 8 h como mucho) con cookies __Host- HttpOnly, Secure y SameSite=Strict.
5. Bloqueo progresivo tras fallos, freno de peticiones, aviso al móvil y a Telegram de cada fallo, registro
   encadenado y botón de pánico.

La web NO tiene ninguna vía hacia el cerebro de Jarvis: solo lee datos.
"""
from __future__ import annotations

import hmac
import json
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Route

from . import almacen, buzon, datos, push, seguridad
from .seguridad import FRENO_ENTRADA, FRENO_GENERAL, PASOS, SESIONES

WEB = Path(__file__).parent / "web"
PUERTO = 5590
COOKIE_DISP = "__Host-jm-disp"
COOKIE_SESION = "__Host-jm-sesion"
COOKIE_PASO = "__Host-jm-paso"
DISP_VIDA_S = 400 * 24 * 3600  # lo máximo que deja Safari/Chrome; la entrada sigue pidiendo Face ID + código
MAX_CUERPO = 32 * 1024

CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "manifest-src 'self'; worker-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
CABECERAS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=(), interest-cohort=()",
}

ESTATICOS = {"/": "index.html", "/index.html": "index.html", "/app.js": "app.js", "/app.css": "app.css",
             "/sw.js": "sw.js", "/manifest.webmanifest": "manifest.webmanifest", "/icono-180.png": "icono-180.png",
             "/icono-192.png": "icono-192.png", "/icono-512.png": "icono-512.png"}


# ---------------------------------------------------------------- configuración
def config() -> dict[str, Any]:
    c = almacen.ajuste("config", {}) or {}
    return {"host": str(c.get("host") or ""), "puerto": int(c.get("puerto") or PUERTO),
            "tailscale_usuario": str(c.get("tailscale_usuario") or "")}


class Contexto:
    """Para quién contesta este servidor. `local`: además acepta http://localhost (solo para probarlo en el PC)."""

    def __init__(self, local: bool = False, host: str | None = None, puerto: int | None = None) -> None:
        c = config()
        self.host = (host if host is not None else c["host"]).lower()
        self.puerto = puerto or c["puerto"]
        self.tailscale_usuario = c["tailscale_usuario"]
        self.local = local
        self.origenes: dict[str, tuple[str, str]] = {}  # Host → (origen, rp_id)
        if self.host:
            self.origenes[self.host] = (f"https://{self.host}", self.host)
        if local:
            for h in ("localhost", "127.0.0.1"):
                self.origenes[f"{h}:{self.puerto}"] = (f"http://{h}:{self.puerto}", "localhost")
            self.origenes[f"localhost:{self.puerto}"] = (f"http://localhost:{self.puerto}", "localhost")

    def de(self, request: Request) -> tuple[str, str] | None:
        host = (request.headers.get("host") or "").lower()
        # Por si «tailscale serve» llega con Host 127.0.0.1: entonces manda el nombre de verdad en X-Forwarded-Host.
        # Solo se cree si la petición viene del propio PC (que es por donde entra Tailscale).
        reenviado = (request.headers.get("x-forwarded-host") or "").lower()
        if (self.host and reenviado == self.host and request.client is not None
                and request.client.host in ("127.0.0.1", "::1")):
            return self.origenes[self.host]
        return self.origenes.get(host)


# ---------------------------------------------------------------- ayudas
def _json(datos_: Any, codigo: int = 200) -> JSONResponse:
    return JSONResponse(datos_, status_code=codigo, headers={"Cache-Control": "no-store"})


def _error(texto: str, codigo: int = 400, **extra: Any) -> JSONResponse:
    return _json({"error": texto, **extra}, codigo)


async def _cuerpo(request: Request) -> dict[str, Any] | None:
    try:
        if int(request.headers.get("content-length") or 0) > MAX_CUERPO:
            return None
        crudo = await request.body()
        if len(crudo) > MAX_CUERPO:
            return None
        d = json.loads(crudo or b"{}")
    except (ValueError, TypeError):
        return None
    return d if isinstance(d, dict) else None


def _cookie(resp: Response, nombre: str, valor: str, vida: int | None = None) -> None:
    resp.set_cookie(nombre, valor, max_age=vida, path="/", secure=True, httponly=True, samesite="strict")


def _borrar_cookie(resp: Response, nombre: str) -> None:
    resp.set_cookie(nombre, "", max_age=0, path="/", secure=True, httponly=True, samesite="strict")


def _sesion(request: Request) -> seguridad.Sesion | None:
    s = SESIONES.leer(request.cookies.get(COOKIE_SESION))
    if s is None:
        return None
    # El aparato tiene que seguir dado de alta (si lo revocas desde otro sitio o desde el PC, la sesión muere ya)
    if seguridad.dispositivo_de_cookie(request.cookies.get(COOKIE_DISP)) != s.disp:
        SESIONES.cerrar(request.cookies.get(COOKIE_SESION))
        return None
    return s


def _con_sesion(request: Request, cambia: bool = False) -> seguridad.Sesion | JSONResponse:
    s = _sesion(request)
    if s is None:
        return _error("La sesión ha caducado. Vuelve a entrar.", 401, fase="entrar")
    if cambia and not hmac.compare_digest(request.headers.get("x-csrf-token") or "", s.csrf):
        almacen.registrar("csrf", False, s.disp, f"{request.method} {request.url.path}")
        return _error("Petición rechazada (falta la ficha de seguridad).", 403)
    return s


# ---------------------------------------------------------------- alertas de seguridad
_alertas_lock = threading.Lock()
_alertas_tg: list[float] = []


def alerta(texto: str, urgente: bool = False) -> None:
    """Aviso de seguridad al móvil (buzón de la web) y, si está conectado, a Telegram. Los de fallos sueltos van
    con freno en Telegram (6 por hora) para que un ataque no te llene el chat; los bloqueos y el pánico, siempre."""
    buzon.avisar(texto, urgente=urgente, titulo="Seguridad · Jarvis móvil", origen="seguridad")
    with _alertas_lock:
        t = time.time()
        _alertas_tg[:] = [x for x in _alertas_tg if t - x < 3600]
        if not urgente and len(_alertas_tg) >= 6:
            return
        _alertas_tg.append(t)
    threading.Thread(target=_telegram, args=("🔐 " + texto,), daemon=True).start()


def _telegram(texto: str) -> None:
    from ..config import CONFIG
    if not (CONFIG.telegram_token and CONFIG.telegram_chat_id):
        return
    try:
        from ..telegram_bot import send_message
        send_message(texto)
    except Exception:  # noqa: BLE001
        pass


def _fallo(motivo: str, disp: str = "") -> JSONResponse:
    bloqueo = seguridad.apuntar_fallo(motivo, disp)
    if bloqueo:
        alerta(f"Web móvil BLOQUEADA {seguridad.texto_espera(bloqueo)} tras varios intentos fallidos "
               f"(el último: {motivo}). Si no has sido tú, pulsa pánico o ejecuta en el PC: "
               f"python -m jarvis.movil --panico", urgente=True)
        return _error(f"Demasiados intentos. Espera {seguridad.texto_espera(bloqueo)}.", 429,
                      bloqueado_s=bloqueo)
    alerta(f"Intento fallido en la web móvil: {motivo}.")
    return _error("No ha valido. Vuelve a intentarlo.", 401)


def _puerta_entrada() -> JSONResponse | None:
    """Antes de cualquier paso de alta o entrada: bloqueo y freno."""
    if s := seguridad.segundos_bloqueado():
        return _error(f"Bloqueado por intentos fallidos. Espera {seguridad.texto_espera(s)}.", 429, bloqueado_s=s)
    if not FRENO_ENTRADA.permitir():
        return _error("Demasiadas peticiones seguidas. Espera un minuto.", 429)
    return None


# ---------------------------------------------------------------- WebAuthn (Face ID)
def _usuario_id() -> bytes:
    u = almacen.ajuste("webauthn_usuario")
    if not u:
        import secrets
        u = secrets.token_hex(16)
        almacen.poner_ajuste("webauthn_usuario", u)
    return bytes.fromhex(u)


def _opciones_alta(rp_id: str, nombre: str) -> tuple[dict, bytes]:
    from webauthn import generate_registration_options, options_to_json
    from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, ResidentKeyRequirement,
                                          UserVerificationRequirement)
    o = generate_registration_options(
        rp_id=rp_id, rp_name="Jarvis móvil", user_id=_usuario_id(), user_name="jarvis",
        user_display_name=f"Jarvis · {nombre}", timeout=120000,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.PREFERRED, user_verification=UserVerificationRequirement.REQUIRED))
    return json.loads(options_to_json(o)), o.challenge


def _opciones_entrada(rp_id: str, disp: str) -> tuple[dict, bytes]:
    from webauthn import generate_authentication_options, options_to_json
    from webauthn.helpers import base64url_to_bytes
    from webauthn.helpers.structs import PublicKeyCredentialDescriptor, UserVerificationRequirement
    with almacen.conexion() as con:
        ids = [r["cred_id"] for r in con.execute("SELECT cred_id FROM llaves WHERE disp_id = ?", (disp,))]
    o = generate_authentication_options(
        rp_id=rp_id, timeout=120000, user_verification=UserVerificationRequirement.REQUIRED,
        allow_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(i)) for i in ids])
    return json.loads(options_to_json(o)), o.challenge


# ---------------------------------------------------------------- rutas: estado, alta y entrada
def crear_app(ctx: Contexto | None = None) -> Starlette:
    ctx = ctx or Contexto()

    async def estado(request: Request) -> Response:
        if seguridad.en_panico():
            return _json({"fase": "panico"})
        s = _sesion(request)
        if s is not None:
            return _json({"fase": "dentro", "csrf": s.csrf, "disp": s.disp, "sin_ver": buzon.sin_ver()})
        disp = seguridad.dispositivo_de_cookie(request.cookies.get(COOKIE_DISP))
        if not disp:
            # Alta a medias (código del PC ya puesto, falta la llave de Face ID): si la web se recarga, se retoma
            # sin gastar otro código (solo quien tiene la cookie de este alta).
            p = PASOS.leer(request.cookies.get(COOKIE_PASO))
            if p is not None and p["tipo"] == "alta" and not p.get("llave"):
                return _json({"fase": "alta_llave"})
        return _json({"fase": "entrar" if disp else "alta", "bloqueado_s": seguridad.segundos_bloqueado()})

    async def alta_inicio(request: Request) -> Response:
        if r := _puerta_entrada():
            return r
        d = await _cuerpo(request)
        if d is None:
            return _error("Petición mal formada.")
        if not seguridad.comprobar_codigo_alta(str(d.get("codigo") or ""), gastar=True):
            if PASOS.leer(request.cookies.get(COOKIE_PASO)) is not None:  # mismo iPhone, alta ya empezada
                return _error("Ese código ya está usado y tu alta sigue en marcha: cierra la app del todo y "
                              "ábrela otra vez para seguir con la llave de Face ID.", 409)
            return _fallo("código de alta incorrecto o caducado")
        almacen.poner_ajuste("bloqueo_fallos", 0)  # el código del PC es bueno: los fallos sueltos de antes no cuentan
        origen, rp_id = ctx.de(request)  # type: ignore[misc]  (el filtro de Host ya ha pasado)
        nombre = " ".join(str(d.get("nombre") or "iPhone").split())[:40] or "iPhone"
        with almacen.conexion() as con:  # altas a medias de hace más de 1 h: fuera
            con.execute("DELETE FROM dispositivos WHERE activo = 0 AND creado < ?", (seguridad.ahora() - 3600,))
        disp_id, cookie_disp = seguridad.nuevo_dispositivo(nombre)
        opciones, reto = _opciones_alta(rp_id, nombre)
        paso = PASOS.crear({"tipo": "alta", "disp": disp_id, "cookie_disp": cookie_disp, "reto": reto,
                            "origen": origen, "rp_id": rp_id, "llave": False}, vida_s=PASOS.VIDA_ALTA_S)
        almacen.registrar("alta_inicio", True, disp_id, nombre)
        resp = _json({"opciones": opciones})
        _cookie(resp, COOKIE_PASO, paso, int(PASOS.VIDA_ALTA_S) + 60)
        return resp

    async def alta_reintentar(request: Request) -> Response:
        """Otra vez la llave de Face ID en el mismo alta (si se guardó en una app que no vale o se canceló), sin
        gastar otro código del PC. Solo con la cookie de este alta y mientras no tenga llave."""
        if r := _puerta_entrada():
            return r
        p = PASOS.leer(request.cookies.get(COOKIE_PASO))
        if p is None or p["tipo"] != "alta" or p.get("llave"):
            return _error("El alta ha caducado. Empieza otra vez con un código nuevo del PC.", 400)
        nombre = next((x["nombre"] for x in seguridad.dispositivos() if x["id"] == p["disp"]), "iPhone")
        opciones, p["reto"] = _opciones_alta(p["rp_id"], nombre)
        return _json({"opciones": opciones})

    async def alta_llave(request: Request) -> Response:
        if r := _puerta_entrada():
            return r
        p = PASOS.leer(request.cookies.get(COOKIE_PASO))
        d = await _cuerpo(request)
        if p is None or p["tipo"] != "alta" or d is None:
            return _error("El alta ha caducado. Empieza otra vez con un código nuevo del PC.", 400)
        from webauthn import verify_registration_response
        try:
            v = verify_registration_response(credential=d.get("credencial"), expected_challenge=p["reto"],
                                             expected_rp_id=p["rp_id"], expected_origin=p["origen"],
                                             require_user_verification=True)
        except Exception as e:  # noqa: BLE001  (cuenta como fallo; se puede reintentar con /api/alta/reintentar)
            return _fallo(f"llave de alta no válida ({type(e).__name__})", p["disp"])
        from webauthn.helpers import bytes_to_base64url
        with almacen.conexion() as con:
            con.execute("INSERT INTO llaves (cred_id, disp_id, clave_publica, contador, creada) VALUES (?, ?, ?, ?, ?)",
                        (bytes_to_base64url(v.credential_id), p["disp"], v.credential_public_key, v.sign_count,
                         seguridad.ahora()))
        # Llave buena (con Face ID): el aparato queda dado de alta y dentro. Sin código de 6 cifras: lo pidió él
        # (23/11). La seguridad queda en: código del PC para el alta + cookie del aparato + Face ID.
        p["llave"] = True
        seguridad.activar_dispositivo(p["disp"])
        seguridad.entrada_correcta()
        PASOS.gastar(request.cookies.get(COOKIE_PASO))
        token, s = SESIONES.crear(p["disp"])
        nombre = next((x["nombre"] for x in seguridad.dispositivos() if x["id"] == p["disp"]), "")
        almacen.registrar("alta", True, p["disp"], nombre)
        alerta(f"Nuevo aparato dado de alta en la web móvil: {nombre}. Si no has sido tú, pulsa pánico.")
        resp = _json({"ok": True, "csrf": s.csrf})
        _cookie(resp, COOKIE_DISP, p["cookie_disp"], DISP_VIDA_S)
        _cookie(resp, COOKIE_SESION, token)
        _borrar_cookie(resp, COOKIE_PASO)
        return resp

    async def entrar_inicio(request: Request) -> Response:
        if r := _puerta_entrada():
            return r
        disp = seguridad.dispositivo_de_cookie(request.cookies.get(COOKIE_DISP))
        if not disp:
            return _fallo("aparato no dado de alta")
        origen, rp_id = ctx.de(request)  # type: ignore[misc]
        opciones, reto = _opciones_entrada(rp_id, disp)
        paso = PASOS.crear({"tipo": "entrar", "disp": disp, "reto": reto, "origen": origen, "rp_id": rp_id,
                            "llave": False})
        resp = _json({"opciones": opciones})
        _cookie(resp, COOKIE_PASO, paso, 180)
        return resp

    async def entrar_llave(request: Request) -> Response:
        if r := _puerta_entrada():
            return r
        p = PASOS.leer(request.cookies.get(COOKIE_PASO))
        d = await _cuerpo(request)
        disp = seguridad.dispositivo_de_cookie(request.cookies.get(COOKIE_DISP))
        if p is None or p["tipo"] != "entrar" or d is None or disp != p["disp"]:
            return _error("Ha caducado. Vuelve a empezar.", 400)
        cred = d.get("credencial") if isinstance(d.get("credencial"), dict) else {}
        with almacen.conexion() as con:
            fila = con.execute("SELECT * FROM llaves WHERE cred_id = ? AND disp_id = ?",
                               (str(cred.get("id") or ""), disp)).fetchone()
        if fila is None:
            PASOS.gastar(request.cookies.get(COOKIE_PASO))
            return _fallo("llave de Face ID desconocida", disp)
        from webauthn import verify_authentication_response
        try:
            v = verify_authentication_response(credential=cred, expected_challenge=p["reto"],
                                               expected_rp_id=p["rp_id"], expected_origin=p["origen"],
                                               credential_public_key=fila["clave_publica"],
                                               credential_current_sign_count=fila["contador"],
                                               require_user_verification=True)
        except Exception as e:  # noqa: BLE001
            PASOS.gastar(request.cookies.get(COOKIE_PASO))
            return _fallo(f"Face ID no válido ({type(e).__name__})", disp)
        with almacen.conexion() as con:
            con.execute("UPDATE llaves SET contador = ?, usada = ? WHERE cred_id = ?",
                        (v.new_sign_count, seguridad.ahora(), fila["cred_id"]))
        PASOS.gastar(request.cookies.get(COOKIE_PASO))  # cada reto vale una sola vez
        seguridad.entrada_correcta()
        token, s = SESIONES.crear(disp)
        with almacen.conexion() as con:
            con.execute("UPDATE dispositivos SET ultimo = ? WHERE id = ?", (seguridad.ahora(), disp))
        almacen.registrar("entrada", True, disp)
        resp = _json({"ok": True, "csrf": s.csrf})
        _cookie(resp, COOKIE_SESION, token)
        _borrar_cookie(resp, COOKIE_PASO)
        return resp

    async def salir(request: Request) -> Response:
        s = _con_sesion(request, cambia=True)
        if isinstance(s, Response):
            return s
        SESIONES.cerrar(request.cookies.get(COOKIE_SESION))
        almacen.registrar("salida", True, s.disp)
        resp = _json({"ok": True})
        _borrar_cookie(resp, COOKIE_SESION)
        return resp

    # ---------------------------------------------------------------- rutas: datos (solo lectura)
    async def resumen(request: Request) -> Response:
        s = _con_sesion(request)
        if isinstance(s, Response):
            return s
        return _json(await run_in_threadpool(datos.resumen))


    # ---------------------------------------------------------------- rutas: avisos
    async def avisos_lista(request: Request) -> Response:
        s = _con_sesion(request)
        if isinstance(s, Response):
            return s
        return _json({"avisos": buzon.lista(), "sin_ver": buzon.sin_ver()})

    async def aviso_visto(request: Request) -> Response:
        s = _con_sesion(request, cambia=True)
        if isinstance(s, Response):
            return s
        buzon.marcar_visto(int(request.path_params["id"]))
        return _json({"ok": True})

    async def avisos_todos_vistos(request: Request) -> Response:
        s = _con_sesion(request, cambia=True)
        if isinstance(s, Response):
            return s
        return _json({"ok": True, "n": buzon.marcar_todo_visto()})

    async def aviso_ack(request: Request) -> Response:
        d = await _cuerpo(request)
        try:
            ok = d is not None and buzon.confirmar(int(d.get("id")), str(d.get("ack") or ""))
        except (TypeError, ValueError):
            ok = False
        return _json({"ok": ok}, 200 if ok else 400)

    async def push_clave(request: Request) -> Response:
        s = _con_sesion(request)
        if isinstance(s, Response):
            return s
        return _json({"clave": await run_in_threadpool(push.clave_publica)})

    async def push_suscribir(request: Request) -> Response:
        s = _con_sesion(request, cambia=True)
        if isinstance(s, Response):
            return s
        d = await _cuerpo(request)
        sub = push.suscripcion_valida((d or {}).get("sub"))
        if sub is None:
            return _error("Esa suscripción no es de un servicio de avisos conocido.")
        with almacen.conexion() as con:
            con.execute("UPDATE dispositivos SET push = ? WHERE id = ?", (json.dumps(sub), s.disp))
        almacen.registrar("push", True, s.disp, "avisos activados")
        return _json({"ok": True})

    async def push_baja(request: Request) -> Response:
        s = _con_sesion(request, cambia=True)
        if isinstance(s, Response):
            return s
        with almacen.conexion() as con:
            con.execute("UPDATE dispositivos SET push = '' WHERE id = ?", (s.disp,))
        almacen.registrar("push", True, s.disp, "avisos desactivados")
        return _json({"ok": True})

    async def push_prueba(request: Request) -> Response:
        s = _con_sesion(request, cambia=True)
        if isinstance(s, Response):
            return s
        d = await _cuerpo(request) or {}
        urgente = bool(d.get("urgente"))
        texto = ("Prueba de aviso URGENTE: se repite cada minuto hasta que lo abras."
                 if urgente else "Prueba de aviso importante de Jarvis.")
        motivo = buzon.avisar(f"{texto} ({time.strftime('%H:%M:%S')})", urgente=urgente, origen="prueba")
        return _json({"ok": not motivo, "texto": motivo or "Mandado. Debería llegar en unos segundos."})

    # ---------------------------------------------------------------- rutas: seguridad
    async def seguridad_ver(request: Request) -> Response:
        s = _con_sesion(request)
        if isinstance(s, Response):
            return s
        ok, n = almacen.comprobar_registro()
        return _json({"dispositivos": seguridad.dispositivos(), "este": s.disp,
                      "accesos": almacen.ultimos_accesos(40), "registro_ok": ok, "registro_n": n,
                      "bloqueado_s": seguridad.segundos_bloqueado(), "sesiones": SESIONES.cuantas(),
                      "caduca_inactividad_s": seguridad.INACTIVIDAD_S})

    async def revocar(request: Request) -> Response:
        s = _con_sesion(request, cambia=True)
        if isinstance(s, Response):
            return s
        disp_id = request.path_params["id"][:40]
        if not seguridad.revocar_dispositivo(disp_id):
            return _error("Ese aparato no existe o ya estaba revocado.", 404)
        almacen.registrar("revocar", True, s.disp, disp_id)
        alerta(f"Aparato revocado en la web móvil ({disp_id}).")
        return _json({"ok": True, "era_este": disp_id == s.disp})

    async def panico(request: Request) -> Response:
        s = _con_sesion(request, cambia=True)
        if isinstance(s, Response):
            return s
        d = await _cuerpo(request) or {}
        if d.get("confirmar") != "PANICO":
            return _error("Falta confirmar.")
        n = seguridad.activar_panico(f"la web ({s.disp})")
        threading.Thread(target=apagar_tunel, daemon=True).start()
        alerta(f"BOTÓN DE PÁNICO pulsado en la web móvil: cerradas todas las sesiones y revocados {n} aparato(s). "
               "Para volver a abrirla: python -m jarvis.movil --rearmar en el PC.", urgente=True)
        resp = _json({"ok": True})
        for c in (COOKIE_SESION, COOKIE_DISP, COOKIE_PASO):
            _borrar_cookie(resp, c)
        return resp

    async def estatico(request: Request) -> Response:
        nombre = ESTATICOS.get(request.url.path)
        if not nombre or not (WEB / nombre).exists():
            return Response("No encontrado", 404, media_type="text/plain")
        tipo = {"webmanifest": "application/manifest+json", "js": "text/javascript; charset=utf-8",
                "css": "text/css; charset=utf-8", "html": "text/html; charset=utf-8", "png": "image/png"}
        cab = {"Cache-Control": "no-cache"}
        if nombre == "sw.js":
            cab["Service-Worker-Allowed"] = "/"
        return FileResponse(WEB / nombre, media_type=tipo[nombre.rsplit(".", 1)[1]], headers=cab)

    rutas = [
        Route("/api/estado", estado),
        Route("/api/alta/inicio", alta_inicio, methods=["POST"]),
        Route("/api/alta/llave", alta_llave, methods=["POST"]),
        Route("/api/alta/reintentar", alta_reintentar, methods=["POST"]),
        Route("/api/entrar/inicio", entrar_inicio, methods=["POST"]),
        Route("/api/entrar/llave", entrar_llave, methods=["POST"]),
        Route("/api/salir", salir, methods=["POST"]),
        Route("/api/resumen", resumen),
        Route("/api/avisos", avisos_lista),
        Route("/api/avisos/todos-vistos", avisos_todos_vistos, methods=["POST"]),
        Route("/api/avisos/ack", aviso_ack, methods=["POST"]),
        Route("/api/avisos/{id:int}/visto", aviso_visto, methods=["POST"]),
        Route("/api/push/clave", push_clave),
        Route("/api/push/suscribir", push_suscribir, methods=["POST"]),
        Route("/api/push/baja", push_baja, methods=["POST"]),
        Route("/api/push/prueba", push_prueba, methods=["POST"]),
        Route("/api/seguridad", seguridad_ver),
        Route("/api/dispositivos/{id}/revocar", revocar, methods=["POST"]),
        Route("/api/panico", panico, methods=["POST"]),
        *[Route(p, estatico) for p in ESTATICOS],
    ]
    return Starlette(routes=rutas, middleware=[Middleware(_Guardia, ctx=ctx)], max_body_size=MAX_CUERPO)


# ---------------------------------------------------------------- guardia (todas las peticiones)
class _Guardia(BaseHTTPMiddleware):
    def __init__(self, app: Any, ctx: Contexto) -> None:
        super().__init__(app)
        self.ctx = ctx

    async def dispatch(self, request: Request, call_next: Any) -> Response:
        resp = await self._filtrar(request)
        if resp is None:
            try:
                resp = await call_next(request)
            except Exception:  # noqa: BLE001  (nunca enseñar trazas de error al navegador)
                resp = _error("Error interno.", 500)
        for k, v in CABECERAS.items():
            resp.headers[k] = v
        if self.ctx.de(request) and self.ctx.de(request)[0].startswith("https://"):  # type: ignore[index]
            resp.headers["Strict-Transport-Security"] = "max-age=31536000"
        return resp

    async def _filtrar(self, request: Request) -> Response | None:
        quien = self.ctx.de(request)
        if quien is None:  # otro nombre: DNS rebinding o alguien que no viene por Tailscale
            return Response("Host no permitido", 421, media_type="text/plain")
        origen, _ = quien
        if self.ctx.tailscale_usuario and origen.startswith("https://"):
            if (request.headers.get("tailscale-user-login") or "").lower() != self.ctx.tailscale_usuario.lower():
                almacen.registrar("tailscale", False, "", request.headers.get("tailscale-user-login") or "(nadie)")
                return Response("No autorizado", 403, media_type="text/plain")
        if not request.url.path.startswith("/api/"):
            return None if request.method in ("GET", "HEAD") else Response("", 405)
        if not FRENO_GENERAL.permitir():
            return _error("Demasiadas peticiones. Espera un minuto.", 429)
        if seguridad.en_panico() and request.url.path != "/api/estado":
            return _error("La web está cerrada por el botón de pánico. Se rearma desde el PC.", 423, fase="panico")
        if request.method not in ("GET", "HEAD"):
            # Todo lo que cambia algo: desde la propia web, en JSON (un formulario de otra web no puede)
            if request.headers.get("origin") != origen:
                almacen.registrar("origen", False, "", f"{request.url.path} desde {request.headers.get('origin')}")
                return _error("Origen no permitido.", 403)
            if request.headers.get("sec-fetch-site") not in (None, "same-origin"):
                return _error("Origen no permitido.", 403)
            if not (request.headers.get("content-type") or "").startswith("application/json"):
                return _error("Tipo de contenido no permitido.", 415)
        return None


# ---------------------------------------------------------------- túnel
def apagar_tunel() -> str:
    """Pánico: quita la publicación de Tailscale (la dirección deja de responder incluso dentro de tu red)."""
    exe = shutil.which("tailscale")
    if not exe:
        return "Tailscale no está instalado en este PC."
    try:
        r = subprocess.run([exe, "serve", "reset"], capture_output=True, text=True, timeout=30,
                           creationflags=0x08000000 if hasattr(subprocess, "STARTUPINFO") else 0)
        return "Túnel quitado." if r.returncode == 0 else f"Tailscale no lo ha quitado: {r.stderr.strip()[:200]}"
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"No he podido quitar el túnel ({type(e).__name__})."


def servir(local: bool = False) -> int:
    import uvicorn
    ctx = Contexto(local=local)
    if not ctx.origenes:
        print("Falta configurar el nombre de Tailscale: python -m jarvis.movil --configurar")
        return 1
    sujeto = f"https://{ctx.host}" if ctx.host else "https://localhost"
    repartidor = buzon.Repartidor(lambda sub, msj, urg: push.enviar(sub, msj, urg, sujeto))
    repartidor.start()
    print(f"Web móvil de Jarvis en http://127.0.0.1:{ctx.puerto} (solo este PC)"
          + (f" · por Tailscale: https://{ctx.host}" if ctx.host else ""))
    try:
        uvicorn.run(crear_app(ctx), host="127.0.0.1", port=ctx.puerto, log_level="warning", access_log=False,
                    server_header=False, date_header=False, proxy_headers=False)
    finally:
        repartidor.parar.set()
    return 0

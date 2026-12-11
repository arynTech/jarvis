"""Pruebas de la web móvil privada (jarvis/movil), de punta a punta y sin tocar nada real:

- base de datos y secretos en una carpeta temporal (no toca ~/.jarvis ni el Administrador de credenciales);
- Face ID con un autenticador simulado (mismas firmas que un iPhone, sin iPhone);
- push sin red (se descifra lo que se habría mandado) y Telegram simulado.

Comprueba los caminos buenos y, sobre todo, los malos: código de alta malo o gastado, Face ID falso o sin
verificación, reto de Face ID repetido, bloqueo progresivo, CSRF, origen y Host ajenos, sesión caducada,
aparato revocado, pánico. No gasta Claude.

    .venv\\Scripts\\python.exe pruebas\\probar_movil.py
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cbor2  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from jarvis import movil  # noqa: E402
from jarvis.movil import almacen, buzon, datos, push, seguridad, servidor  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="jarvis-prueba-movil-"))
almacen.DIR = TMP / "movil"
almacen._secretos_prueba = {}
fallos: list[str] = []


def ver(nombre: str, ok: bool, detalle: str = "") -> None:
    print(f"{'OK   ' if ok else 'FALLO'} {nombre}{f'  ({detalle})' if detalle else ''}")
    if not ok:
        fallos.append(nombre)


# ---------------------------------------------------------------- reloj simulado
class Reloj:
    def __init__(self) -> None:
        self.t = 1_900_000_000.0

    def __call__(self) -> float:
        return self.t

    def pasar(self, s: float) -> None:
        self.t += s


reloj = Reloj()
seguridad.ahora = reloj

# ---------------------------------------------------------------- lo de fuera, simulado
telegram: list[str] = []
servidor._telegram = lambda texto: telegram.append(texto)


class _HiloEnElActo:
    """Los avisos a Telegram van en un hilo aparte; en la prueba, en el acto (para poder comprobarlos ya)."""

    def __init__(self, target, args=(), daemon=None, **_k) -> None:  # noqa: ANN001
        self.target, self.args = target, args

    def start(self) -> None:
        self.target(*self.args)


import threading as _threading  # noqa: E402
import types as _types  # noqa: E402

servidor.threading = _types.SimpleNamespace(Thread=_HiloEnElActo, Lock=_threading.Lock)  # type: ignore[assignment]
servidor.apagar_tunel = lambda: "túnel (simulado) quitado"
datos.telegram_url = lambda: "https://t.me/bot_de_prueba"
enviados: list[tuple[str, bytes, dict]] = []


def _post_falso(url: str, cuerpo: bytes, cab: dict) -> int:
    enviados.append((url, cuerpo, cab))
    return 201


push._post = _post_falso

# ---------------------------------------------------------------- autenticador simulado (como un iPhone)
def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


class Autenticador:
    def __init__(self, rp_id: str, origen: str) -> None:
        self.rp_id, self.origen = rp_id, origen
        self.clave = ec.generate_private_key(ec.SECP256R1())
        self.cred_id = os.urandom(16)
        self.contador = 0

    def _cd(self, tipo: str, reto: str) -> bytes:
        return json.dumps({"type": tipo, "challenge": reto, "origin": self.origen, "crossOrigin": False}).encode()

    def crear(self, opciones: dict) -> dict:
        cd = self._cd("webauthn.create", opciones["challenge"])
        n = self.clave.public_key().public_numbers()
        cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: n.x.to_bytes(32, "big"), -3: n.y.to_bytes(32, "big")})
        datos_ = (hashlib.sha256(self.rp_id.encode()).digest() + bytes([0x01 | 0x04 | 0x40])
                  + self.contador.to_bytes(4, "big") + bytes(16) + len(self.cred_id).to_bytes(2, "big")
                  + self.cred_id + cose)
        att = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": datos_})
        return {"id": b64u(self.cred_id), "rawId": b64u(self.cred_id), "type": "public-key",
                "clientExtensionResults": {}, "response": {"clientDataJSON": b64u(cd), "attestationObject": b64u(att)}}

    def firmar(self, opciones: dict, uv: bool = True, clave: ec.EllipticCurvePrivateKey | None = None) -> dict:
        cd = self._cd("webauthn.get", opciones["challenge"])
        self.contador += 1
        datos_ = (hashlib.sha256(self.rp_id.encode()).digest() + bytes([0x01 | (0x04 if uv else 0)])
                  + self.contador.to_bytes(4, "big"))
        firma = (clave or self.clave).sign(datos_ + hashlib.sha256(cd).digest(), ec.ECDSA(hashes.SHA256()))
        return {"id": b64u(self.cred_id), "rawId": b64u(self.cred_id), "type": "public-key",
                "clientExtensionResults": {},
                "response": {"clientDataJSON": b64u(cd), "authenticatorData": b64u(datos_), "signature": b64u(firma)}}


HOST = "movil.test"
ORIGEN = f"https://{HOST}"


def cliente(ctx: servidor.Contexto | None = None) -> TestClient:
    app = servidor.crear_app(ctx or servidor.Contexto(host=HOST, puerto=5590))
    return TestClient(app, base_url=ORIGEN, headers={"origin": ORIGEN})


def limpiar_frenos() -> None:
    seguridad.FRENO_ENTRADA.vaciar()
    seguridad.FRENO_GENERAL.vaciar()


# ================================================================ 1. piezas sueltas
print("\n── piezas sueltas")

ua = ec.generate_private_key(ec.SECP256R1())
ua_pub = ua.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
auth = os.urandom(16)
cifrado = push.cifrar("Hola, ñandú 🚀".encode(), b64u(ua_pub), b64u(auth))
ver("Web Push: cifrado aes128gcm que el móvil sabe descifrar",
    push.descifrar(cifrado, ua, auth).decode() == "Hola, ñandú 🚀")
sub_buena = {"endpoint": "https://web.push.apple.com/QGuQyavXutnMH", "keys": {"p256dh": b64u(ua_pub), "auth": b64u(auth)}}
ver("Web Push: suscripción de Apple aceptada", push.suscripcion_valida(sub_buena) is not None)
ver("Web Push: suscripción a una dirección cualquiera rechazada (nada de llamar a sitios raros)",
    push.suscripcion_valida({**sub_buena, "endpoint": "https://192.168.1.1/admin"}) is None
    and push.suscripcion_valida({**sub_buena, "endpoint": "http://web.push.apple.com/x"}) is None)
jwt = push._jwt("https://web.push.apple.com", "https://movil.test", push._clave_privada())
cab, cuerpo_, firma = jwt.split(".")
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature  # noqa: E402

fb = push.de_b64u(firma)
try:
    push._clave_privada().public_key().verify(
        encode_dss_signature(int.from_bytes(fb[:32], "big"), int.from_bytes(fb[32:], "big")),
        f"{cab}.{cuerpo_}".encode(), ec.ECDSA(hashes.SHA256()))
    ver("VAPID: firma ES256 válida", json.loads(push.de_b64u(cuerpo_))["aud"] == "https://web.push.apple.com")
except Exception as e:  # noqa: BLE001
    ver("VAPID: firma ES256 válida", False, str(e))
ver("La clave VAPID va a las credenciales (aquí, las de prueba), no a archivos",
    bool(almacen._secretos_prueba.get(almacen.SECRETO_VAPID)) and not any(TMP.rglob("*.pem")))

# ================================================================ 2. Host, cabeceras y estado inicial
print("\n── Host, cabeceras y estado inicial")
c = cliente()
r = c.get("/api/estado", headers={"host": "atacante.example"})
ver("Host ajeno (DNS rebinding) → 421", r.status_code == 421)
r = c.get("/")
ver("La página carga", r.status_code == 200 and "app.js" in r.text)
ver("Cabeceras: CSP estricta, HSTS, nosniff, sin marcos",
    "script-src 'self'" in r.headers.get("content-security-policy", "") and "unsafe-inline" not in
    r.headers.get("content-security-policy", "") and r.headers.get("strict-transport-security", "").startswith("max-age=")
    and r.headers.get("x-content-type-options") == "nosniff" and r.headers.get("x-frame-options") == "DENY")
r = c.get("/api/estado")
ver("Sin alta: fase «alta»", r.json().get("fase") == "alta")
ver("Sin sesión no hay datos", c.get("/api/resumen").status_code == 401)
ver("Sin sesión no se cambia nada",
    c.post("/api/avisos/todos-vistos", json={}).status_code == 401)
ver("Rutas raras → 404", c.get("/.env").status_code == 404 and c.get("/../config.py").status_code == 404)

# ================================================================ 3. alta
print("\n── alta del iPhone")
ver("Código de alta inventado → rechazado", c.post("/api/alta/inicio", json={"codigo": "AAAAA-BBBBB"}).status_code == 401)
ver("…y avisa por Telegram/móvil del intento", any("Intento fallido" in t for t in telegram))
codigo_alta = seguridad.nuevo_codigo_alta()
reloj.pasar(11 * 60)
ver("Código de alta caducado (más de 10 min) → rechazado",
    c.post("/api/alta/inicio", json={"codigo": codigo_alta}).status_code == 401)
seguridad.entrada_correcta()
limpiar_frenos()
codigo_alta = seguridad.nuevo_codigo_alta()
r = c.post("/api/alta/inicio", json={"codigo": codigo_alta.lower(), "nombre": "iPhone de prueba"})
ver("Código de alta bueno → pide Face ID", r.status_code == 200 and "challenge" in r.json().get("opciones", {}),
    r.text[:120])
iphone = Autenticador(HOST, ORIGEN)
opciones_alta = r.json()["opciones"]
fallos_antes = int(almacen.ajuste("bloqueo_fallos", 0) or 0)
r2 = c.post("/api/alta/inicio", json={"codigo": codigo_alta, "nombre": "iPhone de prueba"})
ver("Mismo código otra vez desde el mismo iPhone (doble toque) → aviso, sin contar fallo",
    r2.status_code == 409 and int(almacen.ajuste("bloqueo_fallos", 0) or 0) == fallos_antes, r2.text[:80])
ver("Face ID obligatorio (userVerification required)",
    opciones_alta["authenticatorSelection"]["userVerification"] == "required")
ver("Si la web se recarga antes de la llave: fase «alta_llave»", c.get("/api/estado").json().get("fase") == "alta_llave")
ver("Otro navegador no puede pedir la llave de este alta", cliente().post("/api/alta/reintentar", json={}).status_code == 400)
r = c.post("/api/alta/reintentar", json={})  # p. ej. se intentó guardar en Microsoft Authenticator y falló
ver("Reintentar la llave sin otro código del PC", r.status_code == 200 and r.json()["opciones"]["challenge"]
    != opciones_alta["challenge"])
viejo = iphone.crear(opciones_alta)
ver("La llave hecha con el reto viejo ya no vale", c.post("/api/alta/llave", json={"credencial": viejo}).status_code == 401)
opciones_alta = r.json()["opciones"]
r = c.post("/api/alta/llave", json={"credencial": iphone.crear(opciones_alta)})
ver("Llave de Face ID aceptada", r.status_code == 200, r.text[:20])
ver("Face ID bueno → alta hecha y dentro, sin código de 6 cifras", r.status_code == 200 and r.json().get("csrf"),
    r.text[:120])
csrf = r.json().get("csrf", "")
ver("Cookies __Host- HttpOnly, Secure y SameSite=Strict",
    all(any(n in h and "HttpOnly" in h and "Secure" in h and "SameSite=strict" in h.replace("Strict", "strict")
            for h in r.headers.get_list("set-cookie")) for n in ("__Host-jm-disp", "__Host-jm-sesion")))
ver("Avisa del alta nueva", any("dado de alta" in t for t in telegram))
ver("No existe ninguna ruta de código de 6 cifras",
    c.post("/api/alta/codigo", json={"codigo": "123456"}).status_code in (404, 405)
    and c.post("/api/entrar/codigo", json={"codigo": "123456"}).status_code in (404, 405))
c2 = cliente()
seguridad.entrada_correcta()
limpiar_frenos()
ver("El código de alta no vale dos veces", c2.post("/api/alta/inicio", json={"codigo": codigo_alta}).status_code == 401)

# ================================================================ 4. dentro: datos y CSRF
print("\n── dentro: datos y CSRF")
r = c.get("/api/estado")
ver("Estado «dentro» con ficha CSRF", r.json().get("fase") == "dentro" and r.json().get("csrf") == csrf)
r = c.get("/api/resumen")
j = r.json()
ver("Resumen: responde", r.status_code == 200, r.text[:200])
ver("Resumen: estado del PC", "disco_libre_gb" in j.get("pc", {}))
ver("Resumen: botón de Telegram", j.get("telegram") == "https://t.me/bot_de_prueba")
ver("Resumen: no da ninguna vía para mandar órdenes a Jarvis",
    not any(k in json.dumps(j).lower() for k in ("orden", "comando", "musica", "música")))
rutas = {getattr(rr, "path", "") for rr in servidor.crear_app().routes}
ver("No existe ninguna ruta hacia el cerebro de Jarvis",
    not any(p for p in rutas if any(x in p for x in ("chat", "orden", "turno", "musica", "agente"))), str(sorted(rutas)))

CAMBIO = "/api/avisos/todos-vistos"  # una ruta que cambia algo: pide ficha CSRF, mismo origen y JSON
ver("CSRF: sin ficha → 403", c.post(CAMBIO, json={}).status_code == 403)
ver("CSRF: ficha falsa → 403", c.post(CAMBIO, json={}, headers={"x-csrf-token": "falsa"}).status_code == 403)
ver("Origen ajeno → 403", c.post(CAMBIO, json={},
                                 headers={"x-csrf-token": csrf, "origin": "https://malo.example"}).status_code == 403)
ver("Formulario (no JSON) → 415", c.post(CAMBIO, data={"a": "b"}, headers={"x-csrf-token": csrf}).status_code == 415)
ver("Petición entre webs (Sec-Fetch-Site) → 403",
    c.post(CAMBIO, json={}, headers={"x-csrf-token": csrf, "sec-fetch-site": "cross-site"}).status_code == 403)
ver("Con ficha buena → hecho", c.post(CAMBIO, json={}, headers={"x-csrf-token": csrf}).status_code == 200)

# ================================================================ 5. avisos push
print("\n── avisos push")
r = c.post("/api/push/suscribir", json={"sub": {**sub_buena, "endpoint": "https://evil.example/x"}},
           headers={"x-csrf-token": csrf})
ver("Suscripción a servidor raro → rechazada", r.status_code == 400)
r = c.post("/api/push/suscribir", json={"sub": sub_buena}, headers={"x-csrf-token": csrf})
ver("Suscripción de Apple → guardada", r.status_code == 200)
enviados.clear()
buzon.repartir(lambda s, m, u: push.enviar(s, m, u, ORIGEN))  # se lleva los avisos de seguridad de antes
enviados.clear()
ver("Jarvis puede mandar un aviso (movil.avisar)", movil.avisar("La reunión se adelanta a las 10", urgente=True) == ""
    and movil.activa())
buzon.repartir(lambda s, m, u: push.enviar(s, m, u, ORIGEN))
ver("El aviso sale cifrado hacia Apple", len(enviados) == 1 and enviados[0][0].startswith("https://web.push.apple.com/")
    and b"reuni" not in enviados[0][1])
msg = json.loads(push.descifrar(enviados[0][1], ua, auth))
ver("El iPhone lo descifra: texto y nivel urgente", msg["texto"].startswith("La reunión") and msg["nivel"] == "urgente")
ver("Cabeceras VAPID y urgencia", enviados[0][2]["Authorization"].startswith("vapid t=")
    and enviados[0][2]["Urgency"] == "high")
with almacen.conexion() as con_:
    con_.execute("UPDATE avisos SET proximo = ? WHERE id = ?", (time.time() - 1, msg["id"]))
buzon.repartir(lambda s, m, u: push.enviar(s, m, u, ORIGEN))
ver("Urgente sin abrir → se repite", len(enviados) == 2 and json.loads(push.descifrar(enviados[1][1], ua, auth))["vez"] == 2)
ver("Ficha de aviso falsa → no lo marca", c.post("/api/avisos/ack", json={"id": msg["id"], "ack": "x" * 32}).status_code == 400)
ver("Al tocar la notificación (ficha buena) → visto", c.post("/api/avisos/ack", json={"id": msg["id"], "ack": msg["ack"]}).status_code == 200)
with almacen.conexion() as con_:
    con_.execute("UPDATE avisos SET proximo = ? WHERE id = ?", (time.time() - 1, msg["id"]))
buzon.repartir(lambda s, m, u: push.enviar(s, m, u, ORIGEN))
ver("…y deja de repetirse", len(enviados) == 2)
movil.avisar("Aviso importante de prueba")
buzon.repartir(lambda s, m, u: push.enviar(s, m, u, ORIGEN))
with almacen.conexion() as con_:
    con_.execute("UPDATE avisos SET proximo = ? WHERE proximo > 0", (time.time() - 1,))
buzon.repartir(lambda s, m, u: push.enviar(s, m, u, ORIGEN))
ver("Importante: una sola vez", len(enviados) == 3)
lista = c.get("/api/avisos").json()
ver("Historial de avisos", any(a["texto"].startswith("La reunión") for a in lista["avisos"]))

# ================================================================ 6. salir y volver a entrar
print("\n── salir y entrar")
ver("Salir sin ficha CSRF → 403", c.post("/api/salir", json={}).status_code == 403)
ver("Salir", c.post("/api/salir", json={}, headers={"x-csrf-token": csrf}).status_code == 200)
ver("Después de salir no hay datos", c.get("/api/resumen").status_code == 401)
ver("Fase «entrar» (el aparato sigue dado de alta)", c.get("/api/estado").json().get("fase") == "entrar")


def entrar(cl: TestClient, aut: Autenticador, uv: bool = True, clave=None, reusar: dict | None = None):
    """Entra solo con Face ID. `reusar`: manda otra vez una firma ya usada (ataque de repetición)."""
    r1 = cl.post("/api/entrar/inicio", json={})
    if r1.status_code != 200:
        return r1
    firma = reusar or aut.firmar(r1.json()["opciones"], uv=uv, clave=clave)
    entrar.ultima = firma
    return cl.post("/api/entrar/llave", json={"credencial": firma})


reloj.pasar(31)
limpiar_frenos()
r = entrar(c, iphone)
ver("Entrar: solo Face ID", r.status_code == 200 and r.json().get("csrf"), r.text[:160])
csrf = r.json().get("csrf", "")
c.post("/api/salir", json={}, headers={"x-csrf-token": csrf})
r = entrar(c, iphone, reusar=entrar.ultima)
ver("Repetir una firma de Face ID ya usada → rechazada", r.status_code == 401)
seguridad.entrada_correcta()
limpiar_frenos()
ver("Face ID sin verificación (solo «presencia») → rechazado", entrar(c, iphone, uv=False).status_code == 401)
seguridad.entrada_correcta()
ver("Firma de otra llave → rechazada",
    entrar(c, iphone, clave=ec.generate_private_key(ec.SECP256R1())).status_code == 401)
seguridad.entrada_correcta()
otro = cliente()
ver("Otro aparato sin alta (aunque tuviera la llave por iCloud) → rechazado",
    entrar(otro, iphone).status_code == 401)
seguridad.entrada_correcta()

# ================================================================ 7. bloqueo progresivo
print("\n── bloqueo progresivo")
reloj.pasar(31)
limpiar_frenos()
telegram.clear()
codigos = [entrar(c, iphone, clave=ec.generate_private_key(ec.SECP256R1())).status_code for _ in range(3)]
ver("3 Face ID falsos → bloqueo de 1 min", codigos == [401, 401, 429], str(codigos))
ver("…con aviso urgente", any("BLOQUEADA" in t for t in telegram))
ver("Bloqueado: ni con el Face ID bueno", entrar(c, iphone).status_code == 429)
reloj.pasar(61)
limpiar_frenos()
codigos = [entrar(c, iphone, clave=ec.generate_private_key(ec.SECP256R1())).status_code for _ in range(3)]
ver("Siguiente tanda de fallos → bloqueo de 5 min", codigos[-1] == 429 and 290 <= seguridad.segundos_bloqueado() <= 300,
    str(seguridad.segundos_bloqueado()))
reloj.pasar(301)
limpiar_frenos()
r = entrar(c, iphone)
ver("Pasado el bloqueo, con todo bueno, entra", r.status_code == 200, r.text[:120])
csrf = r.json().get("csrf", "")
ver("Al entrar bien, el contador vuelve a cero", int(almacen.ajuste("bloqueo_nivel", 0)) == 0)

# ================================================================ 8. sesión caducada
print("\n── sesión")
reloj.pasar(14 * 60)
ver("14 min sin usarla: sigue", c.get("/api/resumen").status_code == 200)
reloj.pasar(16 * 60)
ver("16 min sin usarla: caducada", c.get("/api/resumen").status_code == 401)
reloj.pasar(31)
limpiar_frenos()
r = entrar(c, iphone)
csrf = r.json().get("csrf", "")
vivas = 0
for _ in range(49):  # usándola cada 10 min sin parar: aguanta hasta las 8 h y ni un minuto más
    reloj.pasar(600)
    limpiar_frenos()
    if c.get("/api/seguridad").status_code == 200:
        vivas += 1
ver("Usándola sin parar, caduca a las 8 h", vivas == 48, f"{vivas} de 49 vueltas de 10 min")  # 48 × 10 min = 8 h

# ================================================================ 9. revocar y pánico
print("\n── revocar y pánico")
reloj.pasar(31)
limpiar_frenos()
r = entrar(c, iphone)
csrf = r.json().get("csrf", "")
seg = c.get("/api/seguridad").json()
este = seg["este"]
ver("Lista de aparatos y accesos", len(seg["dispositivos"]) >= 1 and seg["registro_ok"] and len(seg["accesos"]) > 5)
seguridad.revocar_dispositivo(este)  # p. ej. desde otro aparato o desde el PC
ver("Aparato revocado → su sesión muere al momento", c.get("/api/resumen").status_code == 401)
ver("…y ya no puede entrar", c.get("/api/estado").json().get("fase") == "alta")

# Alta de nuevo para probar el pánico
limpiar_frenos()
seguridad.entrada_correcta()
reloj.pasar(31)
cod = seguridad.nuevo_codigo_alta()
c = cliente()
r = c.post("/api/alta/inicio", json={"codigo": cod, "nombre": "iPhone 2"})
iphone2 = Autenticador(HOST, ORIGEN)
r = c.post("/api/alta/llave", json={"credencial": iphone2.crear(r.json()["opciones"])})
ver("Segundo alta (solo Face ID)", r.status_code == 200, r.text[:120])
csrf = r.json().get("csrf", "")
ver("Pánico sin ficha CSRF → 403", c.post("/api/panico", json={"confirmar": "PANICO"}).status_code == 403)
ver("Pánico sin confirmar → no hace nada", c.post("/api/panico", json={}, headers={"x-csrf-token": csrf}).status_code == 400)
telegram.clear()
r = c.post("/api/panico", json={"confirmar": "PANICO"}, headers={"x-csrf-token": csrf})
ver("PÁNICO", r.status_code == 200)
ver("…aviso urgente", any("PÁNICO" in t for t in telegram))
ver("…todo cerrado (423)", c.get("/api/resumen").status_code == 423 and
    c.post("/api/entrar/inicio", json={}).status_code == 423)
ver("…estado «pánico»", c.get("/api/estado").json().get("fase") == "panico")
ver("…todos los aparatos revocados", not seguridad.hay_dispositivos())
ver("…un código de alta nuevo no sirve mientras dure", (lambda k: cliente().post("/api/alta/inicio", json={"codigo": k}).status_code)(seguridad.nuevo_codigo_alta()) == 423)
seguridad.rearmar()
ver("Rearmar desde el PC → fase «alta» (hay que dar de alta otra vez)", cliente().get("/api/estado").json().get("fase") == "alta")

# ================================================================ 10. Tailscale y registro
print("\n── Tailscale y registro")
almacen.poner_ajuste("config", {"host": HOST, "puerto": 5590, "tailscale_usuario": "yo@ejemplo"})
ct = TestClient(servidor.crear_app(servidor.Contexto()), base_url=ORIGEN, headers={"origin": ORIGEN})
ver("Con usuario de Tailscale fijado: sin su cabecera → 403", ct.get("/api/estado").status_code == 403)
ver("…con otro usuario → 403", ct.get("/api/estado", headers={"tailscale-user-login": "otro@ejemplo"}).status_code == 403)
ver("…con el suyo → OK", ct.get("/api/estado", headers={"tailscale-user-login": "yo@ejemplo"}).status_code == 200)
ok, n = almacen.comprobar_registro()
ver("Registro de accesos encadenado e íntegro", ok and n > 20, f"{n} líneas")
with almacen.conexion() as con_:
    con_.execute("UPDATE accesos SET detalle = 'borrado' WHERE id = 3")
ver("Si alguien retoca una línea, se nota", almacen.comprobar_registro() == (False, 3))
with almacen.conexion() as con_:
    con_.execute("DELETE FROM accesos WHERE id = 3")
ver("Si alguien borra una línea, se nota", almacen.comprobar_registro()[0] is False)

# ================================================================ fin
shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{'TODO BIEN' if not fallos else f'{len(fallos)} FALLO(S): ' + ', '.join(fallos)}")
sys.exit(1 if fallos else 0)

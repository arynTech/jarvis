"""Mando: el servidor del Mac para la app nativa de Jarvis en el iPhone (iphone/JarvisMando).

Desde la app: hablar o escribir a Jarvis, ver qué hace (pasos en vivo), pararlo, aprobar lo delicado, ver la pantalla
del Mac, el día (el Calendario del Mac y lo programado), el historial, los permisos recordados y el botón de pánico.

Seguridad, de fuera a dentro:
1. Escucha solo en 127.0.0.1. El iPhone llega por Tailscale («tailscale serve», solo dentro de tu red privada, con
   HTTPS): desde internet no hay ningún puerto abierto.
2. Enlace con código de un solo uso (QR en el Mac, caduca en 5 min). En el enlace el iPhone manda la parte pública de
   una clave que crea en su chip seguro (Secure Enclave, protegida con Face ID): la privada no sale nunca del iPhone.
3. Cada petición va firmada con esa clave (ECDSA P-256 sobre método, ruta, hora, un número de un solo uso y el hash
   del cuerpo). Sin la firma de un aparato enlazado no se contesta nada: otro aparato de tu red Tailscale, aunque
   tenga un virus, no puede mandar órdenes. Hora a ±90 s y números de un solo uso: no se puede repetir una petición.
4. Tras 5 firmas malas seguidas, 15 min bloqueado y aviso por Telegram.
5. Lo grave se aprueba desde la app (con Face ID en el iPhone), o en el Mac / Telegram, lo que llegue antes. Si
   nadie contesta en 10 min, no se hace.
6. Botón de pánico: para a Jarvis, borra todas las claves enlazadas y avisa por Telegram.

Enlazar un iPhone:  .venv/bin/python -m jarvis.mando --enlazar
"""
from __future__ import annotations

import argparse
import base64
import collections
import datetime as dt
import hashlib
import hmac
import json
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from rich.console import Console

from . import apns, idiomas, permisos
from . import tools as T
from .config import CONFIG, DATA_DIR

console = Console()
PUERTO = 8767            # solo en 127.0.0.1
PUERTO_TAILSCALE = 8445  # el que ve el iPhone: https://<tu-mac>.<tu-red>.ts.net:8445
ARCHIVO = DATA_DIR / "mando.json"
ENLACE_S = 5 * 60        # lo que vale el código de enlace
RELOJ_S = 90             # desfase de hora admitido en una firma
APROBAR_S = 10 * 60      # sin respuesta en este tiempo, lo grave no se hace
FALLOS_MAX, BLOQUEO_S = 5, 15 * 60
MAX_CUERPO = 8 * 1024 * 1024  # una foto adjunta cabe
PREFIX = ("(Encargo del Jarvis del iPhone: él no ve el Mac. Hazlo aquí y responde en una a tres frases, sin markdown; "
          "el iPhone puede leerlo en voz alta. La música que pida suena en el iPhone, con la herramienta spotify si "
          "la tienes, salvo que diga «en el ordenador». Si quiere ir a un sitio o saber cómo llegar, herramienta "
          "waze: se abre en su iPhone; nunca le mandes la ruta por Telegram)\n")
_lock = threading.RLock()
ACTIVO: "Mando | None" = None  # el de esta sesión de Jarvis (para que avisos.py pueda mandar push)


# ---------------------------------------------------------------- datos guardados
def _leer() -> dict[str, Any]:
    try:
        d = json.loads(ARCHIVO.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    d.setdefault("aparatos", {})
    d.setdefault("registro", [])
    return d


def _escribir(d: dict[str, Any]) -> None:
    tmp = ARCHIVO.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(ARCHIVO)


def apuntar(tipo: str, texto: str) -> None:
    """Registro de actividad (lo enseña Ajustes en la app): orden, aprobación, denegación, sin conexión, enlace…"""
    with _lock:
        d = _leer()
        d["registro"] = (d["registro"] + [{"hora": time.time(), "tipo": tipo, "texto": texto[:200]}])[-300:]
        _escribir(d)


def _telegram(texto: str) -> None:
    if CONFIG.telegram_token and CONFIG.telegram_chat_id:
        try:
            from .telegram_bot import send_message
            send_message(texto)
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------- firmas
def _verificar(clave_b64: str, firma_b64: str, mensaje: bytes) -> bool:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    try:
        clave = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), base64.b64decode(clave_b64))
        clave.verify(base64.b64decode(firma_b64), mensaje, ec.ECDSA(hashes.SHA256()))
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def mensaje_firmado(metodo: str, ruta: str, hora: str, nonce: str, cuerpo: bytes) -> bytes:
    """Lo que firma el iPhone (igual en Firma.swift)."""
    return f"{metodo}\n{ruta}\n{hora}\n{nonce}\n{hashlib.sha256(cuerpo).hexdigest()}".encode()


# ---------------------------------------------------------------- etiquetas de pasos
def _etiqueta(nombre: str, args: dict[str, Any]) -> str:
    """«Mirando tu pantalla», «Abriendo una web»… (como la isla del Mac, sin los puntos suspensivos)."""
    try:
        from .overlay import TOOL_LABELS  # solo Mac; en otro sistema, el nombre de la herramienta
    except Exception:  # noqa: BLE001
        TOOL_LABELS = {}
    corto = nombre.removeprefix("mcp__jarvis__")
    if corto == "chrome":
        acc = args.get("action", "")
        obj = str(args.get("objetivo", ""))[:40]
        return {"abrir": f"Abriendo {obj or 'una web'}", "leer": "Leyendo la página", "pulsar": f"Pulsando «{obj}»",
                "descargar": "Descargando", "subir": "Subiendo archivos"}.get(acc, "Usando Chrome")
    if corto == "spotify":
        return "Poniendo música en Spotify"
    if corto == "waze":
        return "Abriendo Waze en el iPhone"
    if corto == "open":
        return f"Abriendo {str(args.get('target', ''))[:40]}".strip()
    if corto.startswith("mcp__"):
        return "Usando " + corto.split("__")[1].replace("claude_ai_", "")
    return str(TOOL_LABELS.get(corto, corto)).rstrip("…").rstrip(".")


# ---------------------------------------------------------------- el servidor
class _Servidor(ThreadingHTTPServer):
    """El iPhone corta a menudo la espera de /eventos (pasa a segundo plano, cambia de red): no es un error y no
    hace falta llenar el registro con su traza."""

    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        if isinstance(sys.exc_info()[1], (ConnectionResetError, BrokenPipeError, TimeoutError)):
            return
        super().handle_error(request, client_address)

class Mando:
    def __init__(self, make_agent: Callable[..., Any], app: Any = None) -> None:
        self.make_agent = make_agent
        self.app = app  # la ventana de Jarvis (para preguntar también en el Mac): puede ser None
        self.agent: Any = None
        self.seq = 0
        self.eventos: collections.deque[dict[str, Any]] = collections.deque(maxlen=400)
        self.cambio = threading.Condition()
        self.estado = {"estado": "reposo", "texto": ""}
        self.tareas: dict[str, dict[str, Any]] = {}
        self.actual: str | None = None
        self.turnos = threading.Lock()
        self.aprobaciones: dict[str, dict[str, Any]] = {}
        self.nonces: dict[str, float] = {}
        self.fallos = 0
        self.bloqueado_hasta = 0.0
        self.ultimo_enlace: dict[str, Any] | None = None
        self.isla_pendiente: tuple[str, str] | None = None  # el último estado aún sin mandar a la Dynamic Island
        self.isla_aviso = threading.Event()
        global ACTIVO
        ACTIVO = self
        from . import spotify
        spotify.abrir_en_movil = self._abrir_spotify

    # ------------------------------------------------------------ arranque
    def start(self) -> None:
        threading.Thread(target=self.run, daemon=True, name="mando").start()
        threading.Thread(target=self._bucle_isla, daemon=True, name="mando-isla").start()
        if not apns.configurado():
            console.print("[dim]Mando: sin clave de notificaciones (JARVIS_APNS_KEY_ID): el iPhone solo se entera con la app abierta.[/]")

    def run(self) -> None:
        try:
            servidor = _Servidor(("127.0.0.1", PUERTO), _peticiones(self))
        except OSError as e:
            console.print(f"[red]Mando del iPhone: no puedo abrir el puerto {PUERTO} ({e}).[/]")
            return
        servidor.daemon_threads = True
        console.print("[dim]Mando del iPhone listo.[/]")
        servidor.serve_forever()

    # ------------------------------------------------------------ eventos (la app los recoge con espera larga)
    def emitir(self, tipo: str, **datos: Any) -> None:
        with self.cambio:
            self.seq += 1
            self.eventos.append({"seq": self.seq, "tipo": tipo, "hora": time.time(), **datos})
            self.cambio.notify_all()

    def poner_estado(self, estado: str, texto: str = "") -> None:
        self.estado = {"estado": estado, "texto": texto}
        self.emitir("estado", **self.estado)
        self.isla_pendiente = (estado, texto)
        self.isla_aviso.set()

    # ------------------------------------------------------------ push (apns.py)
    def avisar(self, titulo: str, texto: str, categoria: str, urgente: bool = False) -> None:
        """Notificación a cada iPhone que la quiera (Ajustes › Notificaciones de la app). En otro hilo."""
        if not apns.configurado():
            return
        def mandar() -> None:
            for disp, a in list(_leer()["aparatos"].items()):
                push = a.get("push") or {}
                if push.get("token") and (push.get("avisos") or {}).get(categoria, True):
                    codigo, motivo = apns.enviar(push["token"], apns.alerta(titulo, texto, categoria=categoria, urgente=urgente),
                                                 entorno=push.get("entorno", "produccion"), colapso=categoria if categoria != "avisos" else "")
                    if codigo == 410 or motivo in ("BadDeviceToken", "Unregistered"):
                        self._olvidar_token(disp, "push")
        threading.Thread(target=mandar, daemon=True, name="mando-push").start()

    def _olvidar_token(self, disp: str, cual: str) -> None:
        with _lock:
            d = _leer()
            if disp in d["aparatos"]:
                d["aparatos"][disp].pop(cual, None)
                _escribir(d)

    def _bucle_isla(self) -> None:
        """Pone al día la Dynamic Island de los iPhone con la app en segundo plano. Como mucho un envío cada 1,5 s
        (Apple limita cuántas actualizaciones acepta): si hay varios pasos seguidos, va el último."""
        while True:
            self.isla_aviso.wait()
            self.isla_aviso.clear()
            pendiente, self.isla_pendiente = self.isla_pendiente, None
            if pendiente is None or not apns.configurado():
                continue
            estado, texto = pendiente
            terminar = estado in ("reposo", "error")
            if terminar:
                ultimo = next((e for e in reversed(self.eventos) if e["tipo"] == "mensaje" and e.get("rol") == "bot"), None)
                estado, texto = "hecho", (ultimo or {}).get("texto", "")
            for disp, a in list(_leer()["aparatos"].items()):
                isla = a.get("isla") or {}
                if not isla.get("token"):
                    continue
                codigo, motivo = apns.enviar(isla["token"], apns.actividad(estado, texto, terminar=terminar), tipo="liveactivity",
                                             entorno=isla.get("entorno", "produccion"), prioridad=10 if terminar or estado == "permiso" else 5)
                if terminar or codigo == 410 or motivo in ("BadDeviceToken", "Unregistered"):
                    self._olvidar_token(disp, "isla")
            time.sleep(1.5)

    def eventos_desde(self, desde: int, esperar: float) -> dict[str, Any]:
        if desde > self.seq:
            desde = 0  # la app viene de antes de reiniciar Jarvis (el contador empieza de nuevo): que lo reciba todo
        fin = time.monotonic() + esperar
        with self.cambio:
            while self.seq <= desde and (falta := fin - time.monotonic()) > 0:
                self.cambio.wait(falta)
            nuevos = [e for e in self.eventos if e["seq"] > desde]
        return {"seq": self.seq, "eventos": nuevos, "estado": self.estado, **self.resumen()}

    def resumen(self) -> dict[str, Any]:
        return {"mac": CONFIG.name if CONFIG.name != "Jarvis" else _nombre_mac(),
                "en_marcha": sum(1 for t in self.tareas.values() if t["estado"] == "trabajando"),
                "aprobaciones": [self._aprobacion_publica(a) for a in self.aprobaciones.values() if a["estado"] == "pendiente"]}

    # ------------------------------------------------------------ órdenes
    def mandar(self, texto: str, adjuntos: list[str] | None = None, visible: str = "") -> str:
        """`visible`: lo que se enseña como tu mensaje y título de la tarea cuando `texto` es un encargo largo
        hecho por Jarvis."""
        tid = uuid.uuid4().hex[:10]
        corto = visible or texto
        ahora = time.time()
        with _lock:
            for viejo in [k for k, t in self.tareas.items() if ahora - t["creado"] > 36 * 3600]:
                del self.tareas[viejo]
            self.tareas[tid] = {"id": tid, "titulo": corto.strip()[:80], "texto": texto, "estado": "trabajando",
                                "creado": ahora, "fin": None, "pasos": [], "resultado": "", "adjuntos": adjuntos or []}
        apuntar("orden", corto)
        self.emitir("mensaje", rol="user", texto=corto, tarea=tid)
        self.emitir("tarea", info=self._tarea_publica(self.tareas[tid]))
        threading.Thread(target=self._hacer, args=(tid,), daemon=True, name="mando-turno").start()
        return tid

    def _hacer(self, tid: str) -> None:
        t = self.tareas[tid]
        with self.turnos:
            if t["estado"] != "trabajando":  # parada antes de empezar
                return
            self.actual = tid
            self.poner_estado("pensando", "Pensando")
            token = T.confirm_override.set(self.confirmar)
            try:
                rapida = None if t["adjuntos"] else self._musica(tid, t["texto"])
                if rapida is not None:
                    respuesta, parado = rapida, False
                else:
                    if self.agent is None:
                        self.agent = self.make_agent(confirm=self.confirmar)
                    self.agent.on_step = lambda nombre, args: self._paso(tid, nombre, args)
                    pedido = PREFIX + t["texto"]
                    if t["adjuntos"]:
                        pedido += "\n(Adjuntos que te ha mandado desde el iPhone, ya en el Mac: " + ", ".join(t["adjuntos"]) + ")"
                    respuesta = self.agent.ask(pedido) or "Hecho."
                    parado = t["estado"] == "parado"
            except Exception as ex:  # noqa: BLE001
                respuesta, parado = f"Algo ha fallado en el Mac: {ex}", False
                t["estado"] = "error"
            finally:
                T.confirm_override.reset(token)
                self.actual = None
                threading.Timer(2.0, T.clear_annotations).start()
        respuesta = idiomas.strip_tags(respuesta).strip()
        if t["estado"] == "trabajando":
            t["estado"] = "hecho"
        t["resultado"], t["fin"] = respuesta, time.time()
        self.emitir("mensaje", rol="bot", texto=respuesta, tarea=tid)
        self.emitir("tarea", info=self._tarea_publica(t))
        self.poner_estado("error" if t["estado"] == "error" else "reposo", "Parado" if parado else "")
        if not parado:  # una duda («¿cuál de las dos?») llega como pregunta: se contesta en la app o por Siri
            duda = t["estado"] == "hecho" and respuesta.rstrip().endswith("?")
            self.avisar("Jarvis te pregunta" if duda else "Jarvis ha terminado" if t["estado"] == "hecho" else "Jarvis no ha podido",
                        f"{t['titulo']}: {respuesta}" if len(t["titulo"]) < 60 else respuesta, "tarea")

    def _musica(self, tid: str, texto: str) -> str | None:
        """«Pon Estopa», «pausa», «siguiente»… dicho en el iPhone: al Spotify del iPhone (o del Mac con «en el
        ordenador») al momento, sin Claude. None si no es eso, si Spotify no está enlazado o si no encuentra la
        música: entonces lo decide Claude, que puede preguntar."""
        from . import spotify
        if not spotify.listo() or (orden := spotify.entender(texto)) is None:
            return None
        accion, args, donde = orden
        self._paso(tid, "spotify", {})
        respuesta = spotify.hacer(accion, args, donde)
        console.print(f"[dim]🎵 (Spotify, sin Claude) {texto} → {respuesta}[/]")
        if accion == "play" and respuesta.startswith("Error: no encuentro"):
            return None
        return respuesta.removeprefix("Error: ")

    def _abrir_spotify(self) -> None:
        """Spotify no está despierto en el iPhone: la app de Jarvis lo abre (si está delante; iOS no deja más)."""
        self.emitir("abrir", url="spotify:")

    def _paso(self, tid: str, nombre: str, args: dict[str, Any]) -> None:
        if nombre in ("ToolSearch",):
            return
        texto = _etiqueta(nombre, args)
        t = self.tareas.get(tid)
        if t is None or (t["pasos"] and t["pasos"][-1]["texto"] == texto):
            return
        t["pasos"].append({"texto": texto, "hora": time.time()})
        self.poner_estado("trabajando", texto)
        self.emitir("paso", tarea=tid, texto=texto)

    def parar(self, tid: str | None = None) -> bool:
        tid = tid or self.actual
        t = self.tareas.get(tid or "")
        if t is None or t["estado"] != "trabajando":
            return False
        t["estado"] = "parado"
        if self.actual == tid and self.agent is not None:
            self.agent.interrupt()
            T.clear_annotations()
        for a in self.aprobaciones.values():  # lo que esperaba permiso, ya no
            if a["estado"] == "pendiente":
                a["estado"], a["respuesta"] = "caducada", False
                a["evento"].set()
        apuntar("orden", "Parado desde el iPhone")
        self.emitir("tarea", info=self._tarea_publica(t))
        return True

    @staticmethod
    def _tarea_publica(t: dict[str, Any]) -> dict[str, Any]:
        return {k: t[k] for k in ("id", "titulo", "estado", "creado", "fin", "pasos", "resultado")}

    # ------------------------------------------------------------ aprobaciones
    def hay_iphone(self) -> bool:
        return bool(_leer()["aparatos"])

    def confirmar(self, pregunta: str, desde_mac: bool = False) -> bool | str:
        """Pregunta en la app (y a la vez en el Mac si está la ventana). Vale la primera respuesta. `desde_mac`: el
        permiso es de algo que le has dicho en el Mac (ui_app.confirm): también llega a la app, por si no estás
        delante, y al acabar la isla del iPhone vuelve a reposo (allí no había ninguna orden en marcha)."""
        lineas = [x for x in pregunta.strip().split("\n") if x.strip()]
        que = lineas[0].removeprefix("Jarvis quiere ").strip() if lineas else pregunta
        porque = " ".join(lineas[1:-1]) if len(lineas) > 2 else ""
        st = __import__("jarvis.guard", fromlist=["turn_state"]).turn_state.get() or {}
        aid = uuid.uuid4().hex[:10]
        a = {"id": aid, "que": que, "porque": porque, "comando": que, "fuera": st.get("source", "") if st.get("tainted") else "",
             "pedido": time.time(), "estado": "pendiente", "respuesta": False, "evento": threading.Event()}
        self.aprobaciones[aid] = a
        self.emitir("aprobacion", aprobacion=self._aprobacion_publica(a))
        self.poner_estado("permiso", "Necesita tu permiso")
        if not desde_mac:  # lo del Mac ya sale en el Mac y en la app: Telegram sobra
            _telegram(f"📱 Jarvis necesita tu permiso (contesta en la app): {que}")
        self.avisar("Jarvis necesita tu permiso", que, "aprobacion", urgente=True)
        if self.app is not None and sys.platform == "darwin":  # también en el Mac, por si estás delante
            def en_mac() -> None:
                from .ui_app import _dialogo_permiso
                r = _dialogo_permiso(pregunta + "\n\n(También puedes contestar en el iPhone.)", cancelar=a["evento"])
                if not a["evento"].is_set():
                    self.responder(aid, "siempre" if r == permisos.SIEMPRE else ("una" if r else "no"), "Mac")
            threading.Thread(target=en_mac, daemon=True).start()
        a["evento"].wait(APROBAR_S)
        if a["estado"] == "pendiente":
            a["estado"] = "caducada"
            apuntar("aprobación caducada", que)
        self.emitir("aprobacion", aprobacion=self._aprobacion_publica(a))
        if desde_mac and self.actual is None:
            self.poner_estado("reposo", "")
        else:
            self.poner_estado("trabajando", "Sigue") if a["respuesta"] else self.poner_estado("pensando", "")
        return a["respuesta"]

    def responder(self, aid: str, decision: str, desde: str = "iPhone") -> bool:
        a = self.aprobaciones.get(aid)
        if a is None or a["estado"] != "pendiente":
            return False
        a["respuesta"] = permisos.SIEMPRE if decision == "siempre" else decision == "una"
        a["estado"] = "permitida" if a["respuesta"] else "denegada"
        apuntar("aprobación " + ("permitida siempre" if decision == "siempre" else a["estado"]) + f" ({desde})", a["que"])
        a["evento"].set()
        return True

    @staticmethod
    def _aprobacion_publica(a: dict[str, Any]) -> dict[str, Any]:
        return {k: a[k] for k in ("id", "que", "porque", "comando", "fuera", "pedido", "estado")}

    # ------------------------------------------------------------ pánico
    def panico(self) -> None:
        if self.actual:
            self.parar(self.actual)
        with _lock:
            d = _leer()
            n = len(d["aparatos"])
            d["aparatos"] = {}
            d.pop("enlace", None)
            _escribir(d)
        apuntar("pánico", f"Acceso cortado ({n} aparatos)")
        _telegram("🚨 Botón de pánico pulsado en el iPhone: Jarvis parado y anuladas las claves de todos los aparatos. "
                  "Para volver a usar la app, enlázala de nuevo en el Mac.")


# ---------------------------------------------------------------- HTTP
def _peticiones(m: Mando) -> type[BaseHTTPRequestHandler]:
    class Peticion(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:  # noqa: N802
            self._atender("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._atender("POST")

        def do_DELETE(self) -> None:  # noqa: N802
            self._atender("DELETE")

        # ---------------------------------------------------- comprobar quién es
        def _atender(self, metodo: str) -> None:
            largo = int(self.headers.get("Content-Length") or 0)
            if largo > MAX_CUERPO:
                return self._json(413, {"error": "Demasiado grande."})
            cuerpo = self.rfile.read(largo) if largo else b""
            ruta = urlparse(self.path)
            if ruta.path == "/enlazar" and metodo == "POST":
                return self._enlazar(cuerpo)
            if ruta.path == "/hola":  # sin firma: solo dice que el Mac contesta (la app distingue Mac dormido)
                return self._json(200, {"ok": True})
            disp = self._aparato(metodo, cuerpo)
            if disp is None:
                return
            try:
                self._rutas(metodo, ruta.path, parse_qs(ruta.query), cuerpo, disp)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as e:  # noqa: BLE001
                console.print(f"[red]Mando: {e}[/]")
                self._json(500, {"error": "Algo ha fallado en el Mac."})

        def _aparato(self, metodo: str, cuerpo: bytes) -> str | None:
            if time.time() < m.bloqueado_hasta:
                self._json(429, {"error": "Bloqueado un rato por intentos fallidos."})
                return None
            disp, hora = self.headers.get("X-Jarvis-Disp", ""), self.headers.get("X-Jarvis-Hora", "")
            nonce, firma = self.headers.get("X-Jarvis-Nonce", ""), self.headers.get("X-Jarvis-Firma", "")
            aparato = _leer()["aparatos"].get(disp)
            ok = repetida = False
            if aparato and hora.isdigit() and 16 <= len(nonce) <= 64 and firma:
                fresca = abs(time.time() - int(hora) / 1000) <= RELOJ_S
                ahora = time.time()
                with _lock:
                    for n_, t_ in list(m.nonces.items()):
                        if ahora - t_ > 2 * RELOJ_S:
                            del m.nonces[n_]
                    nuevo = nonce not in m.nonces
                    if _verificar(aparato["clave"], firma, mensaje_firmado(metodo, self.path, hora, nonce, cuerpo)):
                        if fresca and nuevo:
                            m.nonces[nonce] = ahora
                            ok = True
                        else:
                            repetida = True
            if ok:
                m.fallos = 0
                return disp
            if aparato is None:
                # Solo esto le dice al iPhone que olvide su enlace (lo han quitado desde aquí o con el pánico)
                m.fallos += 1
                self._json(401, {"error": "Este iPhone no está enlazado."})
            elif repetida:
                # Firma buena pero repetida o fuera de hora: iOS reenvía la petición al volver la red (Tailscale se
                # reconecta). Se rechaza, pero no es un ataque ni un motivo para que el iPhone se desenlace
                self._json(409, {"error": "Petición repetida o fuera de hora."})
                return None
            else:
                m.fallos += 1
                self._json(401, {"error": "Firma no válida."})
            if m.fallos >= FALLOS_MAX:
                m.bloqueado_hasta, m.fallos = time.time() + BLOQUEO_S, 0
                apuntar("bloqueo", "Demasiadas firmas malas: 15 min bloqueado")
                _telegram("⚠️ Mando del iPhone: varias peticiones con firma mala. Lo bloqueo 15 min. Si no eras tú, "
                          "usa el botón de pánico o borra ~/.jarvis/mando.json.")
            return None

        def _enlazar(self, cuerpo: bytes) -> None:
            try:
                datos = json.loads(cuerpo or b"{}")
                codigo, clave = str(datos["codigo"]).strip().upper(), str(datos["clave"])
                nombre = str(datos.get("nombre") or "iPhone")[:60]
                base64.b64decode(clave, validate=True)
            except (ValueError, KeyError, TypeError):
                return self._json(400, {"error": "Petición no válida."})
            huella = hashlib.sha256(codigo.encode()).hexdigest()
            with _lock:
                d = _leer()
                # La cámara del iPhone lee el QR varias veces seguidas: si llega otra vez el código recién usado con
                # la misma clave, es el mismo enlace, no un intento fallido (antes bloqueaba 15 min sin haber fallado)
                ultimo = m.ultimo_enlace
                if (ultimo and time.time() - ultimo["hora"] < 120 and ultimo["clave"] == clave
                        and hmac.compare_digest(huella, ultimo["hash"])):
                    return self._json(200, {"disp": ultimo["disp"], "mac": m.resumen()["mac"]})
                enlace = d.get("enlace") or {}
                valido = (enlace and time.time() < enlace.get("caduca", 0)
                          and hmac.compare_digest(huella, enlace.get("hash", "")))
                if not valido:
                    m.fallos += 1
                    if m.fallos >= FALLOS_MAX:
                        m.bloqueado_hasta, m.fallos = time.time() + BLOQUEO_S, 0
                        apuntar("bloqueo", "Demasiados códigos de enlace malos: 15 min bloqueado")
                    return self._json(403, {"error": "El código no vale o ha caducado. Saca uno nuevo en el Mac."})
                disp = uuid.uuid4().hex
                m.ultimo_enlace = {"hora": time.time(), "clave": clave, "hash": huella, "disp": disp}
                m.fallos = 0
                d["aparatos"][disp] = {"clave": clave, "nombre": nombre, "desde": time.time()}
                d.pop("enlace", None)  # un solo uso
                _escribir(d)
            apuntar("enlace", f"Enlazado {nombre}")
            _telegram(f"📱 Nuevo aparato enlazado a Jarvis: {nombre}. Si no has sido tú, pulsa el botón de pánico.")
            self._json(200, {"disp": disp, "mac": m.resumen()["mac"]})

        # ---------------------------------------------------- rutas
        def _rutas(self, metodo: str, ruta: str, q: dict[str, list[str]], cuerpo: bytes, disp: str) -> None:
            datos = json.loads(cuerpo) if cuerpo and metodo == "POST" and ruta != "/adjunto" else {}
            uno = lambda k, d="": (q.get(k) or [d])[0]  # noqa: E731
            if (metodo, ruta) == ("GET", "/eventos"):
                return self._json(200, m.eventos_desde(int(uno("desde", "0") or 0), min(float(uno("esperar", "0") or 0), 25)))
            if (metodo, ruta) == ("POST", "/mensaje"):
                texto = str(datos.get("texto", "")).strip()
                if not texto:
                    return self._json(400, {"error": "Falta el mensaje."})
                return self._json(200, {"tarea": m.mandar(texto[:4000], [str(a) for a in datos.get("adjuntos") or []])})
            if (metodo, ruta) == ("POST", "/adjunto"):
                return self._json(200, {"ruta": _guardar_adjunto(uno("nombre", "adjunto"), cuerpo)})
            if (metodo, ruta) == ("POST", "/parar"):
                return self._json(200, {"parado": m.parar(datos.get("tarea"))})
            if (metodo, ruta) == ("GET", "/tareas"):
                lista = sorted(m.tareas.values(), key=lambda t: -t["creado"])
                return self._json(200, {"tareas": [m._tarea_publica(t) for t in lista]})
            if metodo == "POST" and ruta.startswith("/aprobacion/"):
                ok = m.responder(ruta.rsplit("/", 1)[1], str(datos.get("decision", "no")))
                return self._json(200 if ok else 409, {"ok": ok})
            if (metodo, ruta) == ("GET", "/pantallas"):
                return self._json(200, {"pantallas": _pantallas()})
            if (metodo, ruta) == ("GET", "/captura"):
                return self._captura(int(uno("pantalla", "1") or 1))
            if (metodo, ruta) == ("GET", "/hoy"):
                return self._json(200, _hoy())
            if metodo == "DELETE" and ruta.startswith("/programado/"):
                from . import avisos
                return self._json(200, {"ok": avisos.remove(ruta.rsplit("/", 1)[1])})
            if (metodo, ruta) == ("GET", "/historial"):
                return self._json(200, {"chats": _historial(uno("buscar"))})
            if (metodo, ruta) == ("POST", "/historial/abrir"):
                return self._json(200, _abrir_chat(m, str(datos.get("id") or "") or None))
            if (metodo, ruta) == ("GET", "/registro"):
                return self._json(200, {"registro": list(reversed(_leer()["registro"]))[:int(uno("n", "50") or 50)]})
            if (metodo, ruta) == ("POST", "/push"):
                # El token de notificaciones del iPhone y qué avisos quiere (Ajustes › Notificaciones de la app)
                with _lock:
                    d = _leer()
                    token = str(datos.get("token", ""))[:200]
                    # El mismo iPhone enlazado otra vez: su enlace viejo ya no avisa (si no, cada aviso llegaría dos veces)
                    for otro, a in d["aparatos"].items():
                        if otro != disp and token and a.get("push", {}).get("token") == token:
                            a.pop("push", None)
                    d["aparatos"][disp]["push"] = {"token": token,
                                                   "entorno": "sandbox" if datos.get("entorno") == "sandbox" else "produccion",
                                                   "avisos": {k: bool(v) for k, v in (datos.get("avisos") or {}).items()}}
                    _escribir(d)
                return self._json(200, {"ok": True, "push": apns.configurado()})
            if (metodo, ruta) == ("POST", "/isla"):
                # El token de la actividad en directo que está abierta en el iPhone (vacío = ya no hay)
                with _lock:
                    d = _leer()
                    token = str(datos.get("token", ""))[:200]
                    if token:
                        d["aparatos"][disp]["isla"] = {"token": token, "entorno": "sandbox" if datos.get("entorno") == "sandbox" else "produccion"}
                    else:
                        d["aparatos"][disp].pop("isla", None)
                    _escribir(d)
                return self._json(200, {"ok": True})
            if (metodo, ruta) == ("POST", "/nota"):
                # Un diagnóstico corto del iPhone (p. ej. por qué no ha podido escuchar sin abrir la app), al registro
                console.print(f"📱 iPhone: {str(datos.get('texto', ''))[:300]}")
                return self._json(200, {"ok": True})
            if (metodo, ruta) == ("GET", "/ubicacion"):
                # «Llévame a la ubicación que me ha mandado Ane»: la última que te han mandado por WhatsApp (de
                # quien digas). El iPhone abre Waze con ella; aquí solo se lee (whatsapp.ultima_ubicacion)
                from . import whatsapp
                u = whatsapp.ultima_ubicacion(uno("de"))
                if isinstance(u, str):
                    return self._json(404, {"error": u.removeprefix("Error: ")})
                apuntar("ubicación", f"La de {u['de']} (WhatsApp) para Waze")
                return self._json(200, u)
            if (metodo, ruta) == ("GET", "/permisos"):
                return self._json(200, {"permisos": permisos.lista()})
            if metodo == "DELETE" and ruta.startswith("/permisos/"):
                pid = ruta.rsplit("/", 1)[1]
                return self._json(200, {"ok": permisos.quitar_todos() >= 0 if pid == "todos" else permisos.quitar(pid)})
            if (metodo, ruta) == ("POST", "/desenlazar"):
                with _lock:
                    d = _leer()
                    d["aparatos"].pop(disp, None)
                    _escribir(d)
                apuntar("enlace", "iPhone desenlazado desde la app")
                return self._json(200, {"ok": True})
            if (metodo, ruta) == ("POST", "/panico"):
                self._json(200, {"ok": True})
                m.panico()
                return None
            self._json(404, {"error": "No existe."})

        def _captura(self, pantalla: int) -> None:
            with tempfile.TemporaryDirectory() as tmp:
                f = Path(tmp) / "c.jpg"
                subprocess.run(["screencapture", "-x", "-t", "jpg", f"-D{max(1, pantalla)}", str(f)],
                               capture_output=True, timeout=15)
                if not f.exists():
                    return self._json(503, {"error": "No he podido hacer la captura (¿permiso de Grabación de pantalla?)."})
                subprocess.run(["sips", "-Z", "2200", "-s", "formatOptions", "70", str(f)], capture_output=True, timeout=15)
                datos = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(datos)))
            self.send_header("X-Jarvis-Hora", str(int(time.time())))
            self.end_headers()
            self.wfile.write(datos)

        def _json(self, codigo: int, cuerpo: dict[str, Any]) -> None:
            datos = json.dumps(cuerpo, ensure_ascii=False, default=str).encode()
            self.send_response(codigo)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(datos)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(datos)

        def log_message(self, *_: Any) -> None:
            pass

    return Peticion


# ---------------------------------------------------------------- datos para las pantallas
def _nombre_mac() -> str:
    try:
        return subprocess.run(["scutil", "--get", "ComputerName"], capture_output=True, text=True, timeout=5).stdout.strip() or "Mac"
    except (OSError, subprocess.TimeoutExpired):
        return "Mac"


def _pantallas() -> list[dict[str, Any]]:
    try:
        import AppKit
        out = []
        for i, s in enumerate(AppKit.NSScreen.screens()):
            nombre = str(s.localizedName()) if hasattr(s, "localizedName") else f"Pantalla {i + 1}"
            out.append({"n": i + 1, "nombre": nombre, "principal": i == 0})
        return out
    except Exception:  # noqa: BLE001
        return [{"n": 1, "nombre": "Pantalla", "principal": True}]


def _guardar_adjunto(nombre: str, datos: bytes) -> str:
    carpeta = DATA_DIR / "tmp" / "iphone"
    carpeta.mkdir(parents=True, exist_ok=True)
    limpio = "".join(c for c in Path(nombre).name if c.isalnum() or c in "._- ")[:80] or "adjunto"
    destino = carpeta / f"{dt.datetime.now():%H%M%S}-{limpio}"
    destino.write_bytes(datos)
    return str(destino)


def _hoy() -> dict[str, Any]:
    """La agenda de hoy (el Calendario del Mac: iCloud, Google… lo que tenga añadido) y lo programado de Jarvis."""
    from . import avisos, tools
    out: dict[str, Any] = {"fecha": dt.date.today().isoformat(), "resumen": "", "cosas": [], "programado": [],
                           "agenda": True}
    try:
        for linea in (tools.calendar_events(1) or "").splitlines():
            if "—" not in linea:
                continue
            cuando, titulo = linea.split("—", 1)
            hora = re.search(r"(\d{1,2}:\d{2})", cuando)
            out["cosas"].append({"titulo": titulo.strip()[:80], "tipo": "evento",
                                 "hora": hora.group(1) if hora else "", "lugar": ""})
    except Exception as e:  # noqa: BLE001
        out["agenda"], out["error"] = False, str(e)
    for a in avisos.pending()[:30]:
        cuando = dt.datetime.fromisoformat(a["when"])
        rep = avisos.describe_repeat(a) if a.get("repeat") else ""
        out["programado"].append({"id": a["id"], "texto": a["text"][:120], "tipo": a.get("kind", "aviso"),
                                  "cuando": (rep.capitalize() + ", a las " if rep else f"{cuando:%d/%m} a las ") + f"{cuando:%H:%M}"})
    return out


def _historial(buscar: str = "") -> list[dict[str, Any]]:
    from .agent_claude_code import list_chats
    chats = list_chats(limit=60)
    if buscar:
        b = buscar.lower()
        chats = [c for c in chats if b in c["title"].lower()]
    return [{"id": c["id"], "titulo": c["title"], "cuando": c["when"], "iphone": c["iphone"],
             "telegram": c["telegram"]} for c in chats]


def _abrir_chat(m: Mando, chat: str | None) -> dict[str, Any]:
    from .agent_claude_code import chat_history
    if m.agent is None:
        m.agent = m.make_agent(confirm=m.confirmar)
    m.agent.open_chat(chat)
    mensajes = chat_history(chat, limit=60) if chat else []
    return {"mensajes": [{"rol": x["role"], "texto": idiomas.strip_tags(x["text"])} for x in mensajes]}


# ---------------------------------------------------------------- enlazar (una vez, en el Mac)
def _tailscale() -> str:
    return shutil.which("tailscale") or "/Applications/Tailscale.app/Contents/MacOS/Tailscale"


def direccion() -> str:
    estado = json.loads(subprocess.run([_tailscale(), "status", "--json"], capture_output=True, text=True,
                                       timeout=10).stdout)
    return f"https://{estado['Self']['DNSName'].rstrip('.')}:{PUERTO_TAILSCALE}"


def _qr_png(texto: str, destino: Path) -> None:
    """QR con CoreImage (sin dependencias nuevas)."""
    import Quartz
    from AppKit import NSBitmapImageRep, NSPNGFileType
    from Foundation import NSData
    filtro = Quartz.CIFilter.filterWithName_("CIQRCodeGenerator")
    filtro.setValue_forKey_(NSData.dataWithBytes_length_(texto.encode(), len(texto.encode())), "inputMessage")
    filtro.setValue_forKey_("M", "inputCorrectionLevel")
    imagen = filtro.outputImage().imageByApplyingTransform_(Quartz.CGAffineTransformMakeScale(14, 14))
    rep = NSBitmapImageRep.alloc().initWithCIImage_(imagen)
    rep.representationUsingType_properties_(NSPNGFileType, None).writeToFile_atomically_(str(destino), True)


def enlazar() -> None:
    p = subprocess.run([_tailscale(), "serve", "--bg", f"--https={PUERTO_TAILSCALE}", f"http://127.0.0.1:{PUERTO}"],
                       capture_output=True, text=True, timeout=30)
    if p.returncode != 0:
        console.print(f"[red]Tailscale: {p.stderr.strip() or p.stdout.strip()}[/]")
        sys.exit(1)
    url = direccion()
    alfabeto = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # sin 0/O ni 1/I: se escribe a mano sin dudas
    codigo = "".join(secrets.choice(alfabeto) for _ in range(8))
    with _lock:
        d = _leer()
        d["enlace"] = {"hash": hashlib.sha256(codigo.encode()).hexdigest(), "caduca": time.time() + ENLACE_S}
        _escribir(d)
    png = DATA_DIR / "tmp" / "enlazar-iphone.png"
    png.parent.mkdir(parents=True, exist_ok=True)
    _qr_png(json.dumps({"u": url, "c": codigo, "n": _nombre_mac()}, separators=(",", ":")), png)
    subprocess.run(["open", "-a", "Preview", str(png)])
    console.print(f"[green]Escanea el código en la app del iPhone[/] (o escribe a mano: dirección {url}, "
                  f"código [bold]{codigo[:4]} {codigo[4:]}[/]). Vale 5 minutos y una sola vez.")
    fin = time.time() + ENLACE_S
    while time.time() < fin and "enlace" in _leer():
        time.sleep(2)
    png.unlink(missing_ok=True)
    console.print("[green]iPhone enlazado.[/]" if "enlace" not in _leer() else "[yellow]Ha caducado sin usarse.[/]")


def main() -> None:
    ap = argparse.ArgumentParser(description="Mando del iPhone (app nativa de Jarvis)")
    ap.add_argument("--enlazar", action="store_true", help="publica el mando en Tailscale y enseña el QR de enlace")
    ap.add_argument("--aparatos", action="store_true", help="lista los aparatos enlazados")
    args = ap.parse_args()
    if args.enlazar:
        enlazar()
    elif args.aparatos:
        for k, a in _leer()["aparatos"].items():
            console.print(f"{a['nombre']} · desde {dt.datetime.fromtimestamp(a['desde']):%d/%m/%Y %H:%M} · {k[:8]}")
    else:
        ap.print_help()


if __name__ == "__main__":
    main()

"""Puente con el Jarvis del iPhone: hace en el Mac lo que desde el móvil no se puede (webs con sesión, mensajes, archivos…).

El iPhone llega por Tailscale: `tailscale serve` publica este servidor con HTTPS solo dentro de tu red (no en
internet) y él escucha solo en 127.0.0.1. Cada petición lleva la clave compartida (Llavero: jarvis-iphone-token).
Con el Funnel del 8443 en el mismo nombre, el DNS público da los servidores de Tailscale: por eso el iPhone pregunta
la IP al DNS de Tailscale (100.100.100.100) y conecta a ella con el nombre en el TLS (Mac.swift).

  POST   /encargo                {"texto": "…"} → {"id": "…"}
  GET    /encargo/<id>?esperar=25  → {"estado": "trabajando" | "hecho", "respuesta": "…"}
  DELETE /encargo/<id>             → para el encargo («para» en el iPhone)
  GET    /hola                     → comprueba la conexión

Si el iPhone no recoge la respuesta (cerraste la app), te llega por Telegram.

Enlazar el iPhone (una vez):  .venv/bin/python -m jarvis.puente_iphone --enlazar
"""
from __future__ import annotations

import argparse
import fcntl
import getpass
import hmac
import json
import secrets
import shutil
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from rich.console import Console

from . import idiomas
from . import tools as T
from .config import CONFIG, DATA_DIR, keychain

console = Console()
PUERTO = 8766            # solo en 127.0.0.1
PUERTO_TAILSCALE = 8444  # el que ve el iPhone: https://<tu-mac>.ts.net:8444
SERVICIO = "jarvis-iphone-token"
PREFIX = ("(Encargo del Jarvis del iPhone: él no ve el Mac. Hazlo aquí y responde en una a tres frases, sin markdown; "
          "el iPhone lo leerá en voz alta)\n")
GUARDA = 24 * 3600  # lo que nadie recoge se olvida al día


class PuenteIPhone:
    def __init__(self, make_agent: Callable[..., Any]) -> None:
        self.make_agent = make_agent
        self.agent: Any = None
        self.token = keychain(SERVICIO)
        self.encargos: dict[str, dict[str, Any]] = {}
        self.actual: str | None = None  # el encargo que se está haciendo
        self.lock = threading.Lock()
        self.turn_lock = threading.Lock()  # uno detrás de otro, como en Telegram

    # ------------------------------------------------------------ servidor
    def start(self) -> None:
        if self.token:  # sin enlazar no se abre nada
            threading.Thread(target=self.run, daemon=True, name="iphone").start()

    def run(self) -> None:
        self._lock = open(DATA_DIR / "iphone.lock", "w")
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            console.print("[dim]El iPhone ya lo atiende otro Jarvis abierto.[/]")
            return
        try:
            servidor = ThreadingHTTPServer(("127.0.0.1", PUERTO), _peticiones(self))
        except OSError as e:
            console.print(f"[red]iPhone: no puedo abrir el puerto {PUERTO} ({e}).[/]")
            return
        servidor.daemon_threads = True
        console.print("[dim]Puente con el iPhone listo.[/]")
        servidor.serve_forever()

    def autorizado(self, cabecera: str) -> bool:
        dada = cabecera.removeprefix("Bearer ").strip()
        return bool(dada) and hmac.compare_digest(dada.encode(), self.token.encode())

    # ------------------------------------------------------------ encargos
    def encargar(self, texto: str) -> str:
        eid = uuid.uuid4().hex[:12]
        with self.lock:
            ahora = time.time()
            for viejo in [k for k, e in self.encargos.items() if ahora - e["creado"] > GUARDA]:
                del self.encargos[viejo]
            self.encargos[eid] = {"texto": texto, "estado": "trabajando", "respuesta": "", "creado": ahora,
                                  "hecho": threading.Event(), "recogido": threading.Event()}
        threading.Thread(target=self._hacer, args=(eid,), daemon=True).start()
        return eid

    def estado(self, eid: str, esperar: float) -> dict[str, str] | None:
        e = self.encargos.get(eid)
        if e is None:
            return None
        e["hecho"].wait(esperar)  # espera larga: el iPhone se entera en cuanto acaba
        if e["estado"] == "hecho":
            e["recogido"].set()
        return {"estado": e["estado"], "respuesta": e["respuesta"]}

    def parar(self, eid: str) -> bool:
        if self.actual == eid and self.agent is not None:
            self.agent.interrupt()
            T.clear_annotations()
            return True
        return False

    def _hacer(self, eid: str) -> None:
        e = self.encargos[eid]
        with self.turn_lock:
            self.actual = eid
            token = T.confirm_override.set(self._confirmar)
            try:
                T.notify_tool("iphone", {"encargo": e["texto"][:100]})
                if self.agent is None:
                    self.agent = self.make_agent(confirm=self._confirmar)
                respuesta = self.agent.ask(PREFIX + e["texto"]) or "Hecho."
            except Exception as ex:  # noqa: BLE001
                respuesta = f"Ha fallado en el Mac: {ex}"
            finally:
                T.confirm_override.reset(token)
                self.actual = None
                # Si ha manejado el Mac, su cursor quedó en pantalla: lo quitamos al terminar.
                threading.Timer(2.0, T.clear_annotations).start()
        e["respuesta"] = idiomas.strip_tags(respuesta).strip()
        e["estado"] = "hecho"
        e["hecho"].set()
        # Si el iPhone no lo recoge enseguida (cerraste la app), te lo cuenta por Telegram
        if not e["recogido"].wait(15) and CONFIG.telegram_token and CONFIG.telegram_chat_id:
            from .telegram_bot import send_message
            try:
                send_message(f"📱 Encargo del iPhone: «{e['texto']}»\n\n{e['respuesta']}")
            except Exception:  # noqa: BLE001
                pass

    def _confirmar(self, pregunta: str) -> bool:
        # Desde el iPhone no hay a quién preguntar: lo que pida confirmación no se hace (con
        # JARVIS_AUTO_APPROVE=1 no se pregunta nada y no llega aquí)
        console.print(f"[yellow]iPhone: «{pregunta}» necesita tu confirmación; no lo hago.[/]")
        return False


def _peticiones(puente: PuenteIPhone) -> type[BaseHTTPRequestHandler]:
    class Peticion(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if not self._autorizado():
                return
            ruta = urlparse(self.path)
            if ruta.path == "/hola":
                self._json(200, {"nombre": CONFIG.name})
            elif ruta.path.startswith("/encargo/"):
                try:
                    esperar = min(max(float(parse_qs(ruta.query).get("esperar", ["0"])[0]), 0), 50)
                except ValueError:
                    esperar = 0
                if r := puente.estado(ruta.path.rsplit("/", 1)[1], esperar):
                    self._json(200, r)
                else:
                    self._json(404, {"error": "No conozco ese encargo."})
            else:
                self._json(404, {"error": "No existe."})

        def do_POST(self) -> None:  # noqa: N802
            if not self._autorizado():
                return
            if urlparse(self.path).path != "/encargo":
                self._json(404, {"error": "No existe."})
                return
            try:
                largo = min(int(self.headers.get("Content-Length") or 0), 100_000)
                datos = json.loads(self.rfile.read(largo) or b"{}")
                texto = str(datos.get("texto", "")).strip()
            except (ValueError, AttributeError):
                self._json(400, {"error": "Petición no válida."})
                return
            if not texto:
                self._json(400, {"error": "Falta el encargo."})
                return
            self._json(200, {"id": puente.encargar(texto)})

        def do_DELETE(self) -> None:  # noqa: N802
            if self._autorizado():
                self._json(200, {"parado": puente.parar(urlparse(self.path).path.rsplit("/", 1)[1])})

        def _autorizado(self) -> bool:
            if puente.autorizado(self.headers.get("Authorization", "")):
                return True
            self._json(401, {"error": "Clave incorrecta."})
            return False

        def _json(self, codigo: int, cuerpo: dict[str, Any]) -> None:
            datos = json.dumps(cuerpo, ensure_ascii=False).encode()
            self.send_response(codigo)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(datos)))
            self.end_headers()
            self.wfile.write(datos)

        def log_message(self, *_: Any) -> None:  # sin ruido en la consola
            pass

    return Peticion


# ---------------------------------------------------------------- enlazar el iPhone (una vez)

def _tailscale() -> str:
    return shutil.which("tailscale") or "/Applications/Tailscale.app/Contents/MacOS/Tailscale"


def direccion() -> str:
    """https://<este-mac>.<tu-red>.ts.net:8444, la que usa el iPhone."""
    estado = json.loads(subprocess.run([_tailscale(), "status", "--json"], capture_output=True, text=True,
                                       timeout=10).stdout)
    return f"https://{estado['Self']['DNSName'].rstrip('.')}:{PUERTO_TAILSCALE}"


def enlazar() -> None:
    token = keychain(SERVICIO)
    if not token:
        token = secrets.token_urlsafe(32)
        # Por la entrada de `security -i`, no como argumento: así la clave no aparece en la lista de procesos
        subprocess.run(["security", "-i"], input=f'add-generic-password -U -a "{getpass.getuser()}" -s {SERVICIO} '
                                                 f'-w "{token}"\n', text=True, capture_output=True, check=True)
    # Solo para tu red de Tailscale (serve, no funnel) y se queda puesto aunque reinicies
    p = subprocess.run([_tailscale(), "serve", "--bg", f"--https={PUERTO_TAILSCALE}", f"http://127.0.0.1:{PUERTO}"],
                       capture_output=True, text=True, timeout=30)
    if p.returncode != 0:
        console.print(f"[red]Tailscale: {p.stderr.strip() or p.stdout.strip()}[/]")
        sys.exit(1)
    url = direccion()
    subprocess.run(["pbcopy"], input=f"{url} {token}", text=True, check=True)
    console.print(f"[green]Listo: el iPhone llegará a {url}.[/]\nHe copiado el código de enlace. En el iPhone: "
                  "Jarvis › Ajustes › Jarvis del Mac › Pegar.\nPulsa Enter cuando lo hayas pegado (borro el portapapeles).")
    try:
        input()
    except EOFError:
        time.sleep(180)
    subprocess.run(["pbcopy"], input="", text=True)
    console.print("[dim]Portapapeles borrado. Reinicia Jarvis para que empiece a atender al iPhone.[/]")


def main() -> None:
    ap = argparse.ArgumentParser(description="Puente con el Jarvis del iPhone")
    ap.add_argument("--enlazar", action="store_true", help="crea la clave, lo publica en Tailscale y copia el código")
    args = ap.parse_args()
    if args.enlazar:
        enlazar()
    else:
        ap.print_help()


if __name__ == "__main__":
    main()

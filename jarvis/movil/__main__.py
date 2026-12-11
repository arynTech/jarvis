"""Órdenes de la web móvil, para usar EN EL PC (en la carpeta de Jarvis):

    .venv\\Scripts\\python.exe -m jarvis.movil --configurar      pone el nombre de Tailscale y publica la web en tu red
    .venv\\Scripts\\python.exe -m jarvis.movil                   arranca el servidor (deja la ventana abierta)
    .venv\\Scripts\\python.exe -m jarvis.movil --con-jarvis si   que arranque solo al abrir Jarvis (o «no»)
    .venv\\Scripts\\python.exe -m jarvis.movil --alta            código de un solo uso para dar de alta un iPhone
    .venv\\Scripts\\python.exe -m jarvis.movil --estado          cómo está todo (aparatos, bloqueos, registro…)
    .venv\\Scripts\\python.exe -m jarvis.movil --panico          cierra todo ya (sesiones, aparatos y túnel)
    .venv\\Scripts\\python.exe -m jarvis.movil --rearmar         vuelve a abrir la web después de un pánico
    .venv\\Scripts\\python.exe -m jarvis.movil --desbloquear     quita un bloqueo por intentos fallidos
    .venv\\Scripts\\python.exe -m jarvis.movil --local           solo para probar en el PC (http://localhost:5590)
"""
from __future__ import annotations

import datetime as dt
import json
import shutil
import subprocess
import sys

from . import almacen, seguridad
from .servidor import PUERTO, apagar_tunel, config, servir


def _tailscale() -> dict | None:
    exe = shutil.which("tailscale")
    if not exe:
        return None
    try:
        r = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=20)
        return json.loads(r.stdout) if r.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def configurar() -> int:
    c = config()
    st = _tailscale()
    if st is None:
        print("No encuentro Tailscale en este PC (o no has iniciado sesión). Instálalo desde tailscale.com/download,")
        print("entra con tu cuenta y vuelve a ejecutar esto.")
        return 1
    yo = st.get("Self") or {}
    host = str(yo.get("DNSName") or "").rstrip(".").lower()
    usuario = str(((st.get("User") or {}).get(str(yo.get("UserID"))) or {}).get("LoginName") or "")
    if not host.endswith(".ts.net"):
        print("Tailscale no da un nombre .ts.net para este PC. En la consola de Tailscale (login.tailscale.com),")
        print("en DNS, activa «MagicDNS» y «HTTPS Certificates» y vuelve a ejecutar esto.")
        return 1
    almacen.poner_ajuste("config", {**c, "host": host, "puerto": c["puerto"] or PUERTO,
                                    "tailscale_usuario": usuario})
    almacen.registrar("configurar", True, "", host)
    print(f"Nombre de la web: https://{host}")
    if usuario:
        print("Solo se aceptarán peticiones de tu usuario de Tailscale (el que ha iniciado sesión en este PC).")
    orden = ["tailscale", "serve", "--bg", "--https=443", f"http://127.0.0.1:{c['puerto'] or PUERTO}"]
    print("\nPara publicarla SOLO dentro de tu red de Tailscale hace falta esta orden:\n  " + " ".join(orden))
    if input("¿La ejecuto ahora? (s/n): ").strip().lower() not in ("s", "si", "sí"):
        print("Vale, no la ejecuto. Puedes hacerlo tú cuando quieras.")
        return 0
    r = subprocess.run([shutil.which("tailscale") or "tailscale", *orden[1:]], capture_output=True, text=True)
    print((r.stdout or r.stderr).strip() or ("Hecho." if r.returncode == 0 else "Tailscale ha dado un error."))
    return 0 if r.returncode == 0 else 1


def estado() -> int:
    c = config()
    print(f"Dirección: https://{c['host']}" if c["host"] else "Sin configurar (--configurar).")
    print("Arranca con Jarvis: " + ("sí" if almacen.ajuste("con_jarvis", False) else "no"))
    print("PÁNICO ACTIVADO: la web está cerrada (--rearmar)." if seguridad.en_panico() else "Pánico: no.")
    if s := seguridad.segundos_bloqueado():
        print(f"Bloqueada por fallos: {seguridad.texto_espera(s)} más (--desbloquear para quitarlo).")
    ok, n = almacen.comprobar_registro()
    print(f"Registro de accesos: {n} líneas, " + ("sin tocar." if ok else f"¡ALTERADO a partir de la línea {n}!"))
    print("Aparatos:")
    for d in seguridad.dispositivos():
        estado_ = "revocado" if d["revocado"] else ("activo" if d["activo"] else "alta a medias")
        ultimo = dt.datetime.fromtimestamp(d["ultimo"]).strftime("%d/%m %H:%M") if d["ultimo"] else "nunca"
        print(f"  - {d['nombre']} [{d['id']}] {estado_}, último acceso {ultimo}, avisos "
              + ("sí" if d["push"] else "no"))
    return 0


def main(args: list[str]) -> int:
    if "--configurar" in args:
        return configurar()
    if "--alta" in args:
        if seguridad.en_panico():
            print("La web está en pánico. Primero: --rearmar")
            return 1
        codigo = seguridad.nuevo_codigo_alta()
        almacen.registrar("codigo_alta", True, "", "creado en el PC")
        print(f"Código de alta (vale 10 minutos y una sola vez):  {codigo}")
        print("Escríbelo en la web del iPhone, ya instalada en la pantalla de inicio.")
        return 0
    if "--estado" in args:
        return estado()
    if "--panico" in args:
        n = seguridad.activar_panico("el PC")
        print(f"Pánico: sesiones cerradas y {n} aparato(s) revocado(s). {apagar_tunel()}")
        print("Para volver a abrirla: --rearmar y, luego, dar de alta otra vez el iPhone (--alta).")
        return 0
    if "--rearmar" in args:
        seguridad.rearmar()
        print("Web rearmada. Los aparatos se revocaron con el pánico: da de alta el iPhone otra vez con --alta.")
        if c := config():
            if c["host"]:
                print(f"Si quitaste el túnel, vuelve a publicarla: tailscale serve --bg --https=443 "
                      f"http://127.0.0.1:{c['puerto']}")
        return 0
    if "--desbloquear" in args:
        almacen.poner_ajuste("bloqueo_hasta", 0)
        seguridad.entrada_correcta()
        almacen.registrar("desbloquear", True, "", "desde el PC")
        print("Bloqueo quitado.")
        return 0
    if "--sin-usuario-tailscale" in args:  # por si Tailscale no manda la cabecera de usuario y la web da 403
        almacen.poner_ajuste("config", {**config(), "tailscale_usuario": ""})
        almacen.registrar("configurar", True, "", "sin comprobar el usuario de Tailscale")
        print("Ya no se comprueba el usuario de Tailscale (sigue haciendo falta estar en tu red). Reinicia la web.")
        return 0
    if "--con-jarvis" in args:
        i = args.index("--con-jarvis")
        si = (args[i + 1] if i + 1 < len(args) else "si").lower() in ("si", "sí", "s", "on")
        almacen.poner_ajuste("con_jarvis", si)
        print("Arrancará sola al abrir Jarvis." if si else "Ya no arrancará con Jarvis.")
        return 0
    if "--ayuda" in args or "-h" in args or "--help" in args:
        print(__doc__)
        return 0
    return servir(local="--local" in args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

"""Comprueba, sin abrir nada ni gastar Claude, que Jarvis carga bien en este PC y que lo de Windows está en su sitio.

    runtime\\python.exe pruebas\\probar_entorno.py

Nunca enseña claves: de la de ElevenLabs solo dice si está.
"""
from __future__ import annotations

import os
import platform
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
fallos: list[str] = []


def ver(nombre: str, ok: bool, detalle: str = "") -> None:
    print(f"{'OK   ' if ok else 'FALLO'} {nombre}{f'  ({detalle})' if detalle else ''}")
    if not ok:
        fallos.append(nombre)


def info(nombre: str, valor: object) -> None:
    print(f"·     {nombre}: {valor}")


t = time.time()
from jarvis import agent, cdp, chrome, tools  # noqa: E402
from jarvis.config import CONFIG, DATA_DIR, PROJECT_DIR, keychain  # noqa: E402

print(f"Jarvis cargado en {time.time() - t:.1f} s · Python {sys.version.split()[0]} · {platform.platform()}")
info("código", PROJECT_DIR / "jarvis")
info("datos", DATA_DIR)
ver("es Windows", sys.platform == "win32")
FAMILIA = CONFIG.perfil == "familia"  # sin perfil, el completo; «familia», la versión sencilla
info("perfil", "familia" if FAMILIA else "completo")
info("modelo", f"{CONFIG.cc_model} (esfuerzo {CONFIG.effort})")

names = sorted(t["name"] for t in tools.TOOLS)
info(f"{len(names)} herramientas", ", ".join(names))
ver("herramienta chrome", "chrome" in names)
# Las del Mac (calendario de Apple, WhatsApp de escritorio) no van en Windows con ningún perfil; «modelo» solo
# se quita en el perfil familia.
quitar = {"calendar_events", "whatsapp_me", "whatsapp_send"} | ({"modelo"} if FAMILIA else set())
mac = sorted(set(names) & quitar)
ver("sin herramientas del Mac" + (" ni las avanzadas" if FAMILIA else ""), not mac, ", ".join(mac))
win = {"click", "type_text", "press_keys", "scroll", "point_at", "highlight", "choose_files", "play_music",
       "music_control", "add_to_playlist"}
ver("clics, teclado, señalar, selector y música de Windows", win <= set(names), ", ".join(sorted(win - set(names))))
from jarvis import guard  # noqa: E402
ver("guardián: «Remove-Item -Recurse» siempre pregunta",
    bool(guard.critical_reason("run_shell", {"command": "Remove-Item -Recurse C:\\x"})))
ver("guardián: «Get-Process» no pregunta", guard.reason_for("run_shell", {"command": "Get-Process"}) is None)
try:
    from jarvis import winhotkey, winoverlay  # noqa: F401
    ver("atajo global", winhotkey.describe(CONFIG.hotkey) != CONFIG.hotkey, winhotkey.describe(CONFIG.hotkey))
except Exception as e:  # noqa: BLE001
    ver("atajo global y capas", False, str(e))
for mod in ("av", "yt_dlp", "pypdf"):
    try:
        __import__(mod)
        ver(f"paquete {mod}", True)
    except ImportError as e:
        ver(f"paquete {mod}", False, str(e))
ver("chrome.py usa cdp.py", chrome._js.__module__ == "jarvis.cdp", chrome._js.__module__)
desc = next((t["description"] for t in tools.TOOLS if t["name"] == "chrome"), "")
ver("descripción de chrome para Windows", "Un Chrome propio de Jarvis" in desc and "archivos del Mac" not in desc)
prompt = agent.STABLE_SYSTEM
ver("prompt con la nota de Windows", "EN WINDOWS (esto manda" in prompt)
if FAMILIA:
    ver("prompt sin herramientas avanzadas", "whatsapp_me" not in prompt)
info("prompt", f"{len(prompt):,} caracteres")

ver("Chrome (o Edge) instalado", bool(cdp._exe()), cdp._exe() or "no encuentro ninguno")
info("perfil del Chrome de Jarvis", f"{cdp.PROFILE} ({'existe' if cdp.PROFILE.exists() else 'aún no se ha creado'})")
info("¿Chrome de Jarvis abierto ahora?", cdp._running())

from jarvis import backend, voice  # noqa: E402
info("cerebro", backend.provider_name() if backend.provider() else "sin configurar (se elige al abrir Jarvis)")
ver("cerebro configurado", backend.missing_key_message() is None, backend.missing_key_message() or "")
info("voz", voice.motor_tts())
info("clave de ElevenLabs", "sí" if keychain("jarvis-elevenlabs-api-key") else "no (habla la voz gratuita)")
info("¿pide revisar la clave?", (DATA_DIR / "volver_a_entrar").exists())

# Jarvis.exe le pone la carpeta del modelo; si no (Jarvis arrancado a mano), el .env dice «small» y lo bajaría
# (portable). En la forma de código, Instalar.bat lo baja a la caché de Hugging Face.
w = os.environ.get("JARVIS_WHISPER", "")
whisper = Path(w) if w and Path(w).is_absolute() else PROJECT_DIR.parent / "modelos" / "whisper-small"
if not (whisper / "model.bin").exists():
    hub = Path.home() / ".cache" / "huggingface" / "hub" / "models--Systran--faster-whisper-small" / "snapshots"
    whisper = next(iter(sorted(hub.glob("*"))), hub) if hub.exists() else whisper
ver("modelo de Whisper", (whisper / "model.bin").exists(), str(whisper))
apps = DATA_DIR / "apps_windows.json"
info("apps del menú Inicio guardadas", f"{apps} ({'sí' if apps.exists() else 'no'})")

try:
    import sounddevice as sd
    entrada, salida = sd.default.device
    info("micrófono por defecto", sd.query_devices(entrada)["name"] if entrada is not None and entrada >= 0 else "ninguno")
    info("altavoz por defecto", sd.query_devices(salida)["name"] if salida is not None and salida >= 0 else "ninguno")
except Exception as e:  # noqa: BLE001
    ver("audio", False, str(e))

if sys.platform == "win32":
    import winreg
    webview2 = ""
    for root, key in ((winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients"),
                      (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\EdgeUpdate\Clients")):
        try:
            with winreg.OpenKey(root, key + r"\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}") as k:
                webview2 = winreg.QueryValueEx(k, "pv")[0]
                break
        except OSError:
            pass
    ver("WebView2 (la ventana de Jarvis)", bool(webview2), webview2 or "no instalado: la ventana saldría en blanco")

print()
print("Todo bien." if not fallos else f"{len(fallos)} fallos: {', '.join(fallos)}")
sys.exit(1 if fallos else 0)

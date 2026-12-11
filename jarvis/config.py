"""Configuración de Jarvis. Todo se puede cambiar desde el archivo .env."""
from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

# Todo lo que crea Jarvis (capturas, memoria, avisos, registros) es privado: solo tu usuario lo lee.
os.umask(0o077)

PROJECT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path.home() / ".jarvis"
DATA_DIR.mkdir(mode=0o700, exist_ok=True)
# Carpeta de trabajo de Jarvis: ahí crea, copia y borra sin pedirte permiso (se vacía sola con el tiempo)
WORK_DIR = DATA_DIR / "tmp"
WORK_DIR.mkdir(mode=0o700, exist_ok=True)

load_dotenv(PROJECT_DIR / ".env")
# Lo que eliges en la ventana de configuración (jarvis-config) se guarda aquí, sin secretos, y manda sobre .env
AJUSTES_FILE = DATA_DIR / "ajustes.env"
load_dotenv(AJUSTES_FILE, override=True)
# La app a la que macOS da los permisos (micrófono, pantalla, accesibilidad): Jarvis.app (lanzador/construir.sh
# le pone com.jarvis.lanzador) o Terminal
PERMISSIONS_APP = "Jarvis" if os.environ.get("__CFBundleIdentifier") == "com.jarvis.lanzador" else "Terminal"


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default).strip() or default


def leer_texto(path: Path) -> str:
    """Lee un archivo de ~/.jarvis como UTF-8. Lo comparten el Mac y Windows (compartido.py) y siempre se escribe en
    UTF-8; si viene de una versión de Windows que lo guardó con la codificación del sistema (cp1252), también vale."""
    raw = path.read_bytes()
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def guardar_secreto(service: str, secret: str) -> bool:
    """Guarda (o sustituye) un secreto en el Llavero del Mac o en el Administrador de credenciales de Windows.
    Nunca va a un archivo ni a la línea de comandos (en el Mac se le pasa a `security` por su entrada)."""
    secret = secret.strip()
    if not secret or any(c in secret for c in "\n\r'\\"):
        return False
    if sys.platform == "win32":
        from . import wincred
        return wincred.write(service, secret)
    if sys.platform != "darwin":
        return False
    user = os.environ.get("USER") or "jarvis"
    try:
        r = subprocess.run(["security", "-i"], input=f"add-generic-password -U -a '{user}' -s '{service}' -w '{secret}'\n",
                           capture_output=True, text=True, timeout=10)
        return r.returncode == 0 and keychain(service) == secret
    except Exception:  # noqa: BLE001
        return False


def keychain(service: str) -> str:
    """Un secreto del Llavero del Mac o, en Windows, del Administrador de credenciales ("" si no está).
    Se lee al usarlo; nunca se escribe en archivos."""
    if sys.platform == "win32":
        from . import wincred
        return wincred.read(service)
    if sys.platform != "darwin":
        return ""
    try:
        return subprocess.run(["security", "find-generic-password", "-s", service, "-w"],
                              capture_output=True, text=True, timeout=5).stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


_TLS: object = None


def tls_verify() -> object:
    """Con qué comprobar los certificados HTTPS (el `verify` de httpx, el `ssl` de websockets). En Windows, el
    almacén del sistema: httpx y yt-dlp traen su propia lista (certifi), y con un antivirus que revisa el HTTPS
    (Avast, ESET…) fallaban con CERTIFICATE_VERIFY_FAILED. En el Mac, True (lo de siempre)."""
    global _TLS
    if sys.platform != "win32":
        return True
    if _TLS is None:
        import ssl
        _TLS = ssl.create_default_context()  # en Windows lee los certificados raíz del sistema
    return _TLS


_KNOWN_FOLDERS = {"Documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7", "Downloads": "374DE290-123F-4565-9164-39C4925E467B"}


def user_folder(name: str) -> Path:
    """La carpeta Documents o Downloads de verdad. En Windows pueden estar en OneDrive o en otro disco, así que se le
    pregunta a Windows (SHGetKnownFolderPath); en el Mac (o si falla) es ~/<name>."""
    if sys.platform == "win32" and name in _KNOWN_FOLDERS:
        import ctypes
        import uuid
        u = uuid.UUID(_KNOWN_FOLDERS[name])
        guid = (ctypes.c_ubyte * 16).from_buffer_copy(u.bytes_le)  # el GUID tal como lo guarda Windows en memoria
        out = ctypes.c_void_p()
        try:
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(out)) == 0:
                path = ctypes.wstring_at(out.value)
                if path:
                    return Path(path)
        except Exception:  # noqa: BLE001
            pass
        finally:
            if out.value:
                ctypes.windll.ole32.CoTaskMemFree(out)
    return Path.home() / name


@dataclass
class Config:
    # --- Modelo ---
    # Con una clave de API (anthropic, openai, gemini, openrouter, ollama…): el modelo de ese proveedor.
    # Vacío = el recomendado de cada uno (backend.PROVEEDORES)
    model: str = _env("JARVIS_MODEL", "")
    # Con JARVIS_PROVIDER=claude-code (Claude Code): sonnet (rápido) | opus (más listo) | haiku
    cc_model: str = _env("JARVIS_CC_MODEL", "sonnet")
    # Modo mixto: este modelo para manejar el ordenador o tareas de muchos pasos (vacío = siempre cc_model)
    cc_model_pro: str = _env("JARVIS_CC_MODEL_PRO", "")
    # Con JARVIS_PROVIDER=codex (tu cuenta de ChatGPT): el modelo de Codex; vacío = el suyo por defecto
    codex_model: str = _env("JARVIS_CODEX_MODEL", "")
    # Con un proveedor «compatible con OpenAI» propio (JARVIS_PROVIDER=compatible): su dirección
    base_url: str = _env("JARVIS_BASE_URL", "")
    # Conectores MCP que Jarvis puede usar con Claude Code (los de `claude mcp list`), separados por comas;
    # "*" = todos, "none" = ninguno
    mcp_servers: str = _env("JARVIS_MCP_SERVERS", "none")
    # 1 = cargar las herramientas de las apps solo cuando hagan falta (mucho menos consumo del plan)
    tool_search: bool = _env("JARVIS_TOOL_SEARCH", "1") == "1"
    # Proyectos (proyectos.py): cuánto texto de sus documentos va entero en cada chat del proyecto (caracteres,
    # ~4 por token); lo que no cabe lo lee cuando hace falta. Más = sabe más de entrada, pero cada paso va más lento.
    proyecto_max: int = int(_env("JARVIS_PROYECTO_MAX", "40000"))
    effort: str = _env("JARVIS_EFFORT", "medium")  # low | medium | high | xhigh | max (Claude)
    reasoning: str = _env("JARVIS_REASONING", "none")  # OpenAI: none | low | medium | high
    max_tokens: int = int(_env("JARVIS_MAX_TOKENS", "8000"))
    max_history_turns: int = int(_env("JARVIS_HISTORY_TURNS", "30"))

    # --- Perfil ---
    # "familia" = instalación sencilla para alguien que solo quiere hablarle: sin conectores, WhatsApp,
    # Telegram ni cambio de modelo.
    perfil: str = _env("JARVIS_PERFIL", "").lower()

    # --- Personalidad ---
    name: str = _env("JARVIS_NAME", "Jarvis")
    user_name: str = _env("JARVIS_USER", "")
    language: str = _env("JARVIS_LANG", "es")

    # --- Voz (salida) ---
    voice: str = _env("JARVIS_VOICE", "Mónica")  # voz del sistema (respaldo sin internet): `say -v '?'` para verlas
    voice_rate: int = int(_env("JARVIS_VOICE_RATE", "185"))
    speak: bool = _env("JARVIS_SPEAK", "1") == "1"
    # auto = la gratuita (edge: neuronal, sin cuenta; sin internet, la del sistema) salvo que haya clave de
    # ElevenLabs. Opciones: edge | elevenlabs | openai | kokoro | piper | qwen | say
    tts: str = _env("JARVIS_TTS", "auto")
    # Voz gratuita por defecto (edge-tts). Lista: `python -m edge_tts --list-voices`. es-ES-AlvaroNeural (hombre),
    # es-ES-ElviraNeural (mujer), es-MX-JorgeNeural, es-MX-DaliaNeural, en-US-AndrewNeural…
    edge_voice: str = _env("JARVIS_EDGE_VOICE", "")
    qwen_speaker: str = _env("JARVIS_QWEN_SPEAKER", "ryan")  # ryan, aiden (hombre) · vivian, serena, sohee (mujer)
    qwen_model: str = _env("JARVIS_QWEN_MODEL", "0.6b")  # 0.6b (fluida) | 1.7b (más expresiva, justa en CPU) | ruta
    elevenlabs_voice: str = _env("JARVIS_ELEVENLABS_VOICE", "JBFqnCBsd6RMkjVDRZzb")  # id de la voz (tu biblioteca)
    elevenlabs_model: str = _env("JARVIS_ELEVENLABS_MODEL", "eleven_multilingual_v2")  # o eleven_flash_v2_5 (más rápida)
    kokoro_voice: str = _env("JARVIS_KOKORO_VOICE", "em_alex")  # em_alex, em_santa (hombre) · ef_dora (mujer)
    piper_voice: str = _env("JARVIS_PIPER_VOICE", "es_ES-davefx-medium")
    tts_voice: str = _env("JARVIS_TTS_VOICE", "onyx")  # onyx, echo, ash, verse, alloy, nova, shimmer…
    tts_model: str = _env("JARVIS_TTS_MODEL", "gpt-4o-mini-tts")
    tts_style: str = _env("JARVIS_TTS_STYLE", "Habla en español de España con voz masculina, profesional y segura, pero animada: ritmo ágil y ligeramente rápido, entonación expresiva y cálida, con energía y una sonrisa en la voz. Nada monótono ni apagado, pero sin exagerar ni sonar infantil.")
    tts_speed: float = float(_env("JARVIS_TTS_SPEED", "1.12"))  # 1.0 normal; 1.1–1.3 más rápido

    # --- Micrófono / reconocimiento ---
    mic: str = _env("JARVIS_MIC", "auto")  # nombre parcial del dispositivo o "auto"
    # Solo Windows: el micro se queda abierto con el último medio segundo guardado (voice._MicListo). Abrirlo al
    # pulsar tarda ~0,45 s y se comía la primera palabra («abre…»). 0 = abrirlo al pulsar, como en el Mac.
    mic_listo: bool = _env("JARVIS_MIC_LISTO", "1") == "1"
    whisper_model: str = _env("JARVIS_WHISPER", "small")  # tiny | base | small | medium | large-v3-turbo
    # Hilos para Whisper (faster-whisper usa 4 si no se dice; más de 8 no lo acelera)
    whisper_threads: int = int(_env("JARVIS_WHISPER_THREADS", str(min(8, os.cpu_count() or 4))))
    # Transcripción en streaming de ElevenLabs (Scribe v2 Realtime) al tocar o mantener el atajo: el texto está
    # ~0,2 s después de soltar en vez de los ~2,7 s de Whisper. "whisper" para usar solo Whisper (local, gratis)
    # "auto" = ElevenLabs si hay clave; si no, Whisper.
    stt: str = _env("JARVIS_STT", "auto")
    wake_word: str = _env("JARVIS_WAKE_WORD", "jarvis")
    handsfree: bool = _env("JARVIS_HANDSFREE", "0") == "1"  # 1 = escuchar «oye Jarvis» desde el arranque
    accept_commands: bool = _env("JARVIS_ACCEPT_COMMANDS", "1") == "1"  # órdenes claras sin decir el nombre
    follow_up_seconds: int = int(_env("JARVIS_FOLLOW_UP", "60"))
    # Atajo global para hablarle: dos modificadoras (ctrl, option, cmd, shift, fn) o "none"
    hotkey: str = _env("JARVIS_HOTKEY", "ctrl+option")
    # Extra: el mismo atajo con una tecla más manda tu pantalla de ese momento junto con lo que digas (sin
    # esperar a que Claude pida la captura). "none" lo quita; el atajo de siempre no cambia.
    hotkey_screen: str = _env("JARVIS_HOTKEY_SCREEN", "ctrl+option+cmd")
    island: bool = _env("JARVIS_ISLAND", "1") == "1"  # isla negra arriba al hablarle
    # Windows: si cambia el código (jarvis\*.py, la ventana o .env), Jarvis se reinicia solo en cuanto está libre
    recarga: bool = _env("JARVIS_RECARGA", "1") == "1"
    silence_threshold: float = float(_env("JARVIS_SILENCE_THRESHOLD", "0.006"))
    silence_seconds: float = float(_env("JARVIS_SILENCE_SECONDS", "0.9"))
    max_utterance_seconds: int = int(_env("JARVIS_MAX_UTTERANCE", "40"))

    # --- Seguridad ---
    auto_approve: bool = _env("JARVIS_AUTO_APPROVE", "0") == "1"
    # 1 = hace las tareas de principio a fin sin pedir permiso para cada comando; solo pregunta lo grave o
    # irreversible (borrar, administrador, discos, seguridad, enviar o publicar, secretos, su propio código).
    autonomous: bool = _env("JARVIS_AUTONOMO", "1") == "1"
    # 1 = lo que se ve en pantalla también cuenta como contenido de fuera (más seguro, pero pregunta en
    # cada tarea de clics). 0 = solo correos, Notion y webs activan el modo desconfiado.
    strict_screen: bool = _env("JARVIS_STRICT_SCREEN", "0") == "1"
    allowed_dirs: list[str] = field(
        default_factory=lambda: [
            p for p in re.split(r"[;:](?![\\/])", _env("JARVIS_ALLOWED_DIRS", str(Path.home()))) if p
        ]
    )

    # --- Telegram (hablar con Jarvis desde el móvil) ---
    telegram_token: str = _env("TELEGRAM_BOT_TOKEN", "")
    telegram_chat_id: str = _env("TELEGRAM_CHAT_ID", "")
    # Al arrancar, los mensajes que llegaron con Jarvis apagado se atienden si son de hace menos de esto (lo que
    # escribes mientras cambias del Mac a Windows o al revés); los más viejos se descartan
    telegram_pendientes_min: int = int(_env("JARVIS_TELEGRAM_PENDIENTES_MIN", "15"))
    # Equipo (equipo.py): por Telegram te atiende un jefe que reparte las tareas entre trabajadores en paralelo,
    # así puedes corregir o pedir otra cosa mientras trabajan. 0 = como antes (un mensaje detrás de otro).
    equipo: bool = _env("JARVIS_EQUIPO", "1") == "1"
    trabajadores: int = max(1, min(4, int(_env("JARVIS_TRABAJADORES", "2"))))
    # Modo escucha (vigilante.py, /escucha on|off por Telegram, solo Mac): Whisper con el que transcribe lo que oye
    # en la habitación. large-v3-turbo entiende mucho mejor la voz lejana del micro que small, y en el Mac va sobrado.
    vigilante_whisper: str = _env("JARVIS_VIGILANTE_WHISPER", "large-v3-turbo")
    # Días que se guardan las grabaciones de los momentos con voces (~/.jarvis/vigilante/grabaciones)
    vigilante_dias: int = int(_env("JARVIS_VIGILANTE_DIAS", "30"))

    # --- Archivos ---
    memory_file: Path = DATA_DIR / "memory.md"
    log_file: Path = DATA_DIR / "usage.log"
    screenshots_dir: Path = DATA_DIR / "screenshots"


CONFIG = Config()
if CONFIG.perfil == "familia":
    # Perfil sencillo: sin Telegram ni conectores aunque se cuelen en el .env
    CONFIG.telegram_token = CONFIG.telegram_chat_id = ""
    CONFIG.mcp_servers = "none"
if sys.platform == "win32":
    # Windows: el token del bot es un secreto y va en el Administrador de credenciales (nunca en .env); el id del
    # chat no lo es, y se guarda en .jarvis\telegram_chat_id. Los pone `jarvis-telegram --configurar`. Esto va
    # después del perfil familia: aquí lo decide quien lo instala en este PC, no un .env que venga de fuera.
    CONFIG.telegram_token = keychain("jarvis-telegram-bot-token")
    try:
        CONFIG.telegram_chat_id = (DATA_DIR / "telegram_chat_id").read_text().strip()
    except OSError:
        CONFIG.telegram_chat_id = ""
CONFIG.screenshots_dir.mkdir(exist_ok=True)

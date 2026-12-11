"""Ventana de configuración de Jarvis: qué cerebro usa (proveedor de IA, con clave de API o inicio de sesión) y
con qué voz habla.

Sale sola la primera vez (mientras falte algo para poder pensar) y cuando el proveedor rechaza las credenciales.
También se abre a mano con `jarvis-config` o con el botón de ajustes de la ventana de Jarvis.

Lo que se elige se guarda en ~/.jarvis/ajustes.env (sin secretos; manda sobre `.env`). Las claves van al Llavero del
Mac o al Administrador de credenciales de Windows: nunca a un archivo.
"""
from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path
from typing import Any

from rich.console import Console

from . import backend
from .config import AJUSTES_FILE, CONFIG, DATA_DIR, guardar_secreto

console = Console()
VOLVER = DATA_DIR / "volver_a_entrar"    # el proveedor rechazó las credenciales (agent_claude_code)
ABRIR = DATA_DIR / "abrir_configuracion"  # se pidió con el botón de ajustes de la ventana de Jarvis
HTML = Path(__file__).parent / "ui" / "configurar.html"
ICONO = Path(__file__).parent / "ui" / "icon.ico"
REINICIAR = 75  # código de salida: en Windows, Jarvis.exe vuelve a abrir Jarvis

# Lo que escribe esta ventana en ajustes.env → el campo de CONFIG que cambia en caliente
_CAMPOS = {"JARVIS_PROVIDER": None, "JARVIS_MODEL": "model", "JARVIS_CC_MODEL": "cc_model",
           "JARVIS_BASE_URL": "base_url", "JARVIS_TTS": "tts", "JARVIS_EDGE_VOICE": "edge_voice",
           "JARVIS_ELEVENLABS_VOICE": "elevenlabs_voice", "JARVIS_USER": "user_name", "JARVIS_LANG": "language"}
_VOCES_EDGE = [  # por si no se puede pedir la lista
    ("es-ES-AlvaroNeural", "Álvaro (España, hombre)"), ("es-ES-ElviraNeural", "Elvira (España, mujer)"),
    ("es-ES-XimenaNeural", "Ximena (España, mujer)"), ("es-MX-JorgeNeural", "Jorge (México, hombre)"),
    ("es-MX-DaliaNeural", "Dalia (México, mujer)"), ("en-US-AndrewMultilingualNeural", "Andrew (inglés, hombre)"),
    ("en-US-AvaMultilingualNeural", "Ava (inglés, mujer)"),
]
_MODELOS = {  # por si el proveedor no deja listar
    "claude-code": ["sonnet", "opus", "haiku", "fable"],
    "anthropic": ["claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5", "claude-fable-5-2"],
    "openai": ["gpt-5.2", "gpt-5.1", "gpt-5", "gpt-5-mini", "gpt-4.1"],
}


def hace_falta() -> bool:
    return VOLVER.exists() or ABRIR.exists() or backend.missing_key_message() is not None


def _leer_ajustes() -> dict[str, str]:
    out: dict[str, str] = {}
    with contextlib.suppress(OSError):
        for line in AJUSTES_FILE.read_text(encoding="utf-8").splitlines():
            k, sep, v = line.partition("=")
            if sep and not k.strip().startswith("#"):
                out[k.strip()] = v.strip()
    return out


def _guardar_ajustes(cambios: dict[str, str]) -> None:
    """Fusiona con lo que hubiera, lo aplica a este proceso (entorno y CONFIG) y lo escribe."""
    actual = _leer_ajustes()
    for k, v in cambios.items():
        v = " ".join(str(v).split())  # una línea, sin saltos
        if v:
            actual[k] = os.environ[k] = v
        else:
            actual.pop(k, None)
            os.environ.pop(k, None)
        if (campo := _CAMPOS.get(k)) and v:
            setattr(CONFIG, campo, v)
    if "JARVIS_MODEL" in cambios and not cambios["JARVIS_MODEL"]:
        CONFIG.model = ""
    if "JARVIS_BASE_URL" in cambios and not cambios["JARVIS_BASE_URL"]:
        CONFIG.base_url = ""
    if "JARVIS_EDGE_VOICE" in cambios and not cambios["JARVIS_EDGE_VOICE"]:
        CONFIG.edge_voice = ""
    texto = "# Lo que elegiste en la ventana de configuración de Jarvis (jarvis-config). Sin secretos.\n"
    texto += "".join(f"{k}={v}\n" for k, v in sorted(actual.items()))
    AJUSTES_FILE.write_text(texto, encoding="utf-8")


def _codex_entrado() -> bool | None:
    """¿Hay una cuenta de ChatGPT en el Codex de Jarvis? None si no hay Codex."""
    from .agent_codex import CODEX_HOME, codex_bin
    binary = codex_bin()
    if not binary:
        return None
    try:
        CODEX_HOME.mkdir(parents=True, exist_ok=True)
        r = subprocess.run([binary, "login", "status"], capture_output=True, text=True, timeout=20,
                           env={**os.environ, "CODEX_HOME": str(CODEX_HOME)}, cwd=str(DATA_DIR))
        out = (r.stdout + r.stderr).lower()
        return "logged in" in out and "not logged in" not in out
    except Exception:  # noqa: BLE001
        return False


class Api:
    def __init__(self) -> None:
        self._window: Any = None
        self.ok = False
        self._speaker: Any = None

    # ------------------------------------------------------------ lo que hay
    def estado(self) -> dict[str, Any]:
        from . import voice
        provs = []
        for p in backend.PROVEEDORES.values():
            provs.append({"id": p.id, "nombre": p.nombre, "acceso": p.acceso, "web": bool(p.web_clave),
                          "modelo": p.modelo, "tiene_clave": bool(backend.clave(p.id)),
                          "pide_url": p.id in ("compatible", "ollama")})
        actual = backend.provider()
        return {
            "nombre": CONFIG.name, "usuario": CONFIG.user_name, "idioma": CONFIG.language,
            "proveedores": provs, "proveedor": actual,
            "modelo": (CONFIG.cc_model if actual == "claude-code" else CONFIG.model),
            "base_url": CONFIG.base_url,
            "claude_code": backend._claude_code_instalado(),  # noqa: SLF001
            "voz": {"motor": voice.motor_tts(), "edge": voice.edge_voice(),
                    "elevenlabs_clave": bool(voice._elevenlabs_key()),  # noqa: SLF001
                    "elevenlabs_voz": CONFIG.elevenlabs_voice,
                    "openai_clave": bool(backend.clave("openai"))},
            "falta": backend.missing_key_message() or "",
            "caducada": VOLVER.exists(),
            "guardado_seguro": sys.platform in ("darwin", "win32"),
        }

    def modelos(self, pid: str, clave: str = "", base: str = "") -> list[str]:
        """Los modelos que se pueden elegir con ese proveedor (con la clave que se acaba de escribir, si la hay)."""
        clave = (clave or "").strip() or backend.clave(pid)
        ids: list[str] = []
        try:
            if pid == "anthropic" and clave:
                import anthropic
                ids = [m.id for m in anthropic.Anthropic(api_key=clave, timeout=8.0, max_retries=0).models.list(limit=50)]
            elif pid == "openai" and clave:
                import openai
                ids = sorted((m.id for m in openai.OpenAI(api_key=clave, timeout=8.0, max_retries=0).models.list()
                              if m.id.startswith(("gpt-", "o1", "o3", "o4")) and not any(
                                  w in m.id for w in ("audio", "tts", "transcribe", "realtime", "image", "search"))),
                             reverse=True)
            elif pid in backend.PROVEEDORES and backend.PROVEEDORES[pid].tipo == "compatible":
                from .agent_compat import modelos
                ids = modelos(pid, clave, (base or "").strip())
        except Exception:  # noqa: BLE001
            ids = []
        return ids or _MODELOS.get(pid, [])

    def voces(self) -> list[list[str]]:
        """Voces gratuitas del idioma de Jarvis (y unas pocas en inglés)."""
        try:
            import asyncio
            import edge_tts
            lang = CONFIG.language.split("-")[0]
            todas = asyncio.run(asyncio.wait_for(edge_tts.list_voices(), 8))
            out = [[v["ShortName"], f"{v['ShortName'].split('-')[2].removesuffix('Neural').removesuffix('Multilingual')} "
                                    f"({v['Locale']}, {'hombre' if v['Gender'] == 'Male' else 'mujer'})"]
                   for v in todas if v["Locale"].startswith(lang + "-")]
            out.sort(key=lambda x: (not x[0].startswith(f"{lang}-{lang.upper()}"), x[0]))
            return out or [list(v) for v in _VOCES_EDGE]
        except Exception:  # noqa: BLE001
            return [list(v) for v in _VOCES_EDGE]

    # ------------------------------------------------------------ guardar y probar
    def guardar(self, d: dict[str, Any]) -> dict[str, Any]:
        """d: {proveedor, clave, modelo, base_url, usuario, voz: {motor, edge, elevenlabs_clave, elevenlabs_voz}}.
        Guarda, y prueba que el cerebro contesta de verdad."""
        pid = str(d.get("proveedor") or "").strip().lower()
        p = backend.PROVEEDORES.get(pid)
        if p is None:
            return {"ok": False, "msg": "Elige un proveedor de IA."}
        clave = str(d.get("clave") or "").strip()
        if clave:
            servicio = backend.servicio("anthropic" if pid == "claude-code" else pid)
            if not guardar_secreto(servicio, clave):
                return {"ok": False, "msg": "No he podido guardar la clave en el almacén seguro del sistema. "
                                            f"Ponla en el archivo .env como {p.env_clave}=… y vuelve a abrirme."}
            backend.olvidar_claves()
        modelo = str(d.get("modelo") or "").strip()
        cambios = {"JARVIS_PROVIDER": pid, "JARVIS_BASE_URL": str(d.get("base_url") or "").strip(),
                   "JARVIS_USER": str(d.get("usuario") or "").strip()}
        if pid == "claude-code":
            cambios["JARVIS_CC_MODEL"] = modelo or "sonnet"
        elif pid != "codex":
            cambios["JARVIS_MODEL"] = modelo
        voz = d.get("voz") or {}
        motor = str(voz.get("motor") or "edge")
        if ek := str(voz.get("elevenlabs_clave") or "").strip():
            if not guardar_secreto("jarvis-elevenlabs-api-key", ek):
                return {"ok": False, "msg": "No he podido guardar la clave de ElevenLabs en el almacén seguro del "
                                            "sistema. Ponla en .env como ELEVENLABS_API_KEY=…"}
        cambios["JARVIS_TTS"] = motor if motor in ("edge", "elevenlabs", "openai", "say") else "edge"
        cambios["JARVIS_EDGE_VOICE"] = str(voz.get("edge") or "").strip()
        if ev := str(voz.get("elevenlabs_voz") or "").strip():
            cambios["JARVIS_ELEVENLABS_VOICE"] = ev
        try:
            _guardar_ajustes(cambios)
        except OSError as e:
            return {"ok": False, "msg": f"No he podido guardar los ajustes ({e})."}
        with contextlib.suppress(Exception):
            from . import voice
            voice._elevenlabs_key.cache_clear()  # noqa: SLF001
        if falta := backend.missing_key_message():
            return {"ok": False, "msg": falta}
        if fallo := self._probar(pid):
            return {"ok": False, "msg": fallo}
        VOLVER.unlink(missing_ok=True)
        self.ok = True
        return {"ok": True, "msg": f"Listo: pienso con {backend.model_label()}."}

    def _probar(self, pid: str) -> str | None:
        """Una pregunta de verdad: None si contesta; si no, qué ha pasado."""
        if pid == "codex":
            estado = _codex_entrado()
            if estado is None:
                from .agent_codex import NO_CODEX
                return NO_CODEX
            return None if estado else "Todavía no has entrado con tu cuenta de ChatGPT: pulsa «Entrar con ChatGPT»."
        box: dict[str, Any] = {}

        def run() -> None:
            try:
                box["r"] = backend.texto("Eres una prueba de conexión.", "Responde solo con la palabra: ok", timeout=60)
            except Exception as e:  # noqa: BLE001
                box["e"] = e

        t = threading.Thread(target=run, daemon=True)
        t.start()
        t.join(90)
        if t.is_alive():
            return f"{backend.provider_name()} no contesta. Mira que tengas internet y prueba otra vez."
        if e := box.get("e"):
            msg = str(e)
            low = msg.lower()
            if any(w in low for w in ("401", "403", "api key", "api_key", "authentic", "unauthorized", "permission")):
                if pid == "claude-code" and not backend.clave(pid):
                    return ("Claude Code no tiene una sesión válida y no hay clave de API. Pega una clave de API "
                            "de Anthropic.")
                return f"{backend.provider_name()} no acepta esa clave. Revísala y prueba otra vez."
            if "11434" in low or ("connect" in low and pid == "ollama"):
                return "No encuentro Ollama. Ábrelo (o instálalo desde ollama.com) y prueba otra vez."
            if "model" in low and any(w in low for w in ("not found", "404", "does not exist", "not_found")):
                return f"Ese modelo no existe en {backend.provider_name()}. Elige otro de la lista."
            return f"{backend.provider_name()} ha contestado con un error: {msg[:300]}"
        return None if (box.get("r") or "").strip() else f"{backend.provider_name()} no ha devuelto nada."

    def entrar_chatgpt(self) -> dict[str, Any]:
        """Inicio de sesión de ChatGPT con el Codex oficial (abre el navegador; la sesión queda en ~/.jarvis/codex)."""
        from .agent_codex import CODEX_HOME, NO_CODEX, codex_bin
        binary = codex_bin()
        if not binary:
            return {"ok": False, "msg": NO_CODEX}
        try:
            CODEX_HOME.mkdir(parents=True, exist_ok=True)
            env = {k: v for k, v in os.environ.items() if k not in ("OPENAI_API_KEY", "CODEX_API_KEY")}
            subprocess.run([binary, "login"], env={**env, "CODEX_HOME": str(CODEX_HOME)}, cwd=str(DATA_DIR),
                           capture_output=True, timeout=600)
        except subprocess.TimeoutExpired:
            return {"ok": False, "msg": "No se ha completado el inicio de sesión. Prueba otra vez."}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "msg": f"No he podido abrir el inicio de sesión de ChatGPT ({e})."}
        if _codex_entrado():
            return {"ok": True, "msg": "Cuenta de ChatGPT conectada."}
        return {"ok": False, "msg": "No se ha completado el inicio de sesión. Prueba otra vez."}

    def probar_voz(self, voz: dict[str, Any]) -> dict[str, Any]:
        """Dice una frase con la voz elegida (sin guardarla todavía)."""
        from . import voice
        motor = str(voz.get("motor") or "edge")
        frase = f"Hola, soy {CONFIG.name}. Así sueno con esta voz."
        try:
            if ek := str(voz.get("elevenlabs_clave") or "").strip():
                os.environ["ELEVENLABS_API_KEY"] = ek  # solo en este proceso, para la prueba
                voice._elevenlabs_key.cache_clear()  # noqa: SLF001
            antes = (CONFIG.tts, CONFIG.edge_voice, CONFIG.elevenlabs_voice, CONFIG.speak)
            CONFIG.tts, CONFIG.speak = motor, True
            CONFIG.edge_voice = str(voz.get("edge") or "")
            if ev := str(voz.get("elevenlabs_voz") or "").strip():
                CONFIG.elevenlabs_voice = ev
            try:
                if motor == "elevenlabs" and not voice._elevenlabs_key():  # noqa: SLF001
                    return {"ok": False, "msg": "Falta la clave de ElevenLabs."}
                if self._speaker is not None:
                    self._speaker.stop()
                self._speaker = voice.Speaker()
                self._speaker.say(frase)
                self._speaker.wait(30)
            finally:
                CONFIG.tts, CONFIG.edge_voice, CONFIG.elevenlabs_voice, CONFIG.speak = antes
                if voz.get("elevenlabs_clave"):
                    os.environ.pop("ELEVENLABS_API_KEY", None)
                voice._elevenlabs_key.cache_clear()  # noqa: SLF001
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "msg": f"No he podido probar la voz ({e})."}
        return {"ok": True, "msg": ""}

    def abrir(self, pid: str) -> None:
        """La página donde se crea la clave de ese proveedor (solo las de la tabla de backend.py)."""
        webs = {p.id: p.web_clave for p in backend.PROVEEDORES.values() if p.web_clave}
        webs.update({"elevenlabs": "https://elevenlabs.io/app/settings/api-keys", "ollama": "https://ollama.com/download"})
        if url := webs.get(pid):
            webbrowser.open(url)

    def empezar(self) -> None:
        if self._speaker is not None:
            with contextlib.suppress(Exception):
                self._speaker.stop()
        if self._window is not None:
            self._window.destroy()


def run() -> bool:
    """Enseña la configuración hasta que queda guardada y probada (True) o se cierra la ventana (False)."""
    import webview
    ABRIR.unlink(missing_ok=True)
    api = Api()
    api._window = webview.create_window(f"{CONFIG.name}: configuración", str(HTML), js_api=api, width=820, height=760,
                                        min_size=(600, 560), background_color="#ECECEA")
    webview.start(icon=str(ICONO) if sys.platform == "win32" and ICONO.exists() else None)
    return api.ok


def reabrir() -> None:
    """Vuelve a arrancar Jarvis con lo recién configurado. En Windows lo hace el lanzador (código de salida 75)."""
    sys.stdout.flush()
    if sys.platform == "win32":
        os._exit(REINICIAR)
    os.execv(sys.executable, [sys.executable, *sys.argv])


def main() -> None:
    """`jarvis-config`: abre la configuración aunque no haga falta."""
    ok = run()
    console.print("[green]Configuración guardada.[/]" if ok else "Sin cambios.")
    if ok and (DATA_DIR / "jarvis-ui.lock").exists():
        console.print("Si Jarvis está abierto, ciérralo y vuelve a abrirlo para que use los ajustes nuevos.")


if __name__ == "__main__":
    main()

"""Telegram: habla con Jarvis desde el móvil (texto o notas de voz).

Solo atiende al chat de TELEGRAM_CHAT_ID; cualquier otro se ignora. Las acciones que piden
confirmación se preguntan en el propio chat con botones Sí/No, no en el Mac.

Vincular tu chat (una vez):  .venv/bin/jarvis-telegram --vincular
Solo el bot, sin ventana:    .venv/bin/jarvis-telegram
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import tempfile
import threading
import time
import uuid
from typing import Any, Callable

import httpx
import numpy as np
from rich.console import Console

from . import idiomas
from . import tools as T
from .config import CONFIG, DATA_DIR, PROJECT_DIR

console = Console()
API = "https://api.telegram.org"
# En Windows, httpx usa la lista de certificados de certifi y no la del sistema: con un antivirus que revisa el
# HTTPS (Avast, etc.) falla con CERTIFICATE_VERIFY_FAILED. ssl.create_default_context() sí lee el almacén de Windows.
if sys.platform == "win32":
    import ssl
    _VERIFY: Any = ssl.create_default_context()
else:
    _VERIFY = True
PREFIX = "(Mensaje por Telegram: responde por escrito, breve y sin markdown)\n"


class TelegramError(RuntimeError):
    def __init__(self, code: int, description: str) -> None:
        super().__init__(description)
        self.code = code


def _api(method: str, http_timeout: float = 20, **params: Any) -> Any:
    """Llama a la API de bots. Ojo: `timeout` en params es el del long polling de Telegram."""
    r = httpx.post(f"{API}/bot{CONFIG.telegram_token}/{method}", json=params, timeout=http_timeout,
                   verify=_VERIFY)
    data = r.json()
    if not data.get("ok"):
        raise TelegramError(data.get("error_code", r.status_code), data.get("description", "error de Telegram"))
    return data["result"]


def send_message(text: str, chat_id: str | None = None, **extra: Any) -> Any:
    chat = chat_id or CONFIG.telegram_chat_id
    text = idiomas.strip_tags(text).strip() or "…"  # las marcas de idioma son solo para la voz
    result = None
    for i in range(0, len(text), 4000):  # límite de Telegram: 4096 caracteres por mensaje
        result = _api("sendMessage", chat_id=chat, text=text[i:i + 4000], **extra)
    return result


def send_file(path: str, caption: str = "", chat_id: str | None = None) -> Any:
    """Manda un archivo al chat: los vídeos y las imágenes se ven en el propio Telegram; lo demás, como documento."""
    from pathlib import Path
    p = Path(path)
    ext = p.suffix.lower()
    method, field = (("sendVideo", "video") if ext in (".mp4", ".mov", ".m4v") else
                     ("sendPhoto", "photo") if ext in (".jpg", ".jpeg", ".png") else ("sendDocument", "document"))
    data = {"chat_id": chat_id or CONFIG.telegram_chat_id}
    if caption:
        data["caption"] = idiomas.strip_tags(caption)[:1000]
    if method == "sendVideo":
        data["supports_streaming"] = "true"
    with open(p, "rb") as f:
        r = httpx.post(f"{API}/bot{CONFIG.telegram_token}/{method}", data=data, files={field: (p.name, f)},
                       timeout=180, verify=_VERIFY)
    out = r.json()
    if not out.get("ok"):
        raise TelegramError(out.get("error_code", r.status_code), out.get("description", "error de Telegram"))
    return out["result"]


def send_audio(path: str, caption: str = "", title: str = "", chat_id: str | None = None) -> Any:
    """Manda un audio (.m4a o .mp3) que se escucha en el propio Telegram (las grabaciones del modo escucha)."""
    from pathlib import Path
    data = {"chat_id": chat_id or CONFIG.telegram_chat_id, "performer": CONFIG.name}
    if caption:
        data["caption"] = idiomas.strip_tags(caption)[:1000]
    if title:
        data["title"] = title
    with open(path, "rb") as f:
        r = httpx.post(f"{API}/bot{CONFIG.telegram_token}/sendAudio", data=data,
                       files={"audio": (Path(path).name, f)}, timeout=180, verify=_VERIFY)
    out = r.json()
    if not out.get("ok"):
        raise TelegramError(out.get("error_code", r.status_code), out.get("description", "error de Telegram"))
    return out["result"]


def _al_arrancar() -> tuple[int, list[dict[str, Any]], int]:
    """Lo que llegó con Jarvis apagado: (offset, mensajes recientes, cuántos viejos se descartan).
    El Mac y Windows comparten el bot y nunca están encendidos a la vez (es el mismo PC): lo que escribes mientras
    cambias de sistema se atiende al arrancar el otro. Lo de hace más de CONFIG.telegram_pendientes_min no: una
    orden vieja no debe ejecutarse tarde. Los botones Sí/No viejos tampoco (su pregunta ya no espera)."""
    ups = _api("getUpdates", offset=0, timeout=0, allowed_updates=["message", "callback_query"])
    if not ups:
        return 0, [], 0
    limite = time.time() - CONFIG.telegram_pendientes_min * 60
    recientes = [u for u in ups if "message" in u and u["message"].get("date", 0) >= limite]
    viejos = sum(1 for u in ups if "message" in u) - len(recientes)
    offset = ups[-1]["update_id"] + 1
    _api("getUpdates", offset=offset, timeout=0)  # confirma: que no vuelvan a llegar
    return offset, recientes, viejos


class TelegramBridge:
    def __init__(self, make_agent: Callable[..., Any],
                 transcribe: Callable[[np.ndarray], str] | None = None, equipo: Any = None) -> None:
        self.make_agent = make_agent
        self.transcribe = transcribe
        self.agent: Any = None
        self.offset = 0
        self.pending: dict[str, dict[str, Any]] = {}  # confirmaciones abiertas: id → {event, ok}
        self.turn_lock = threading.Lock()
        self._whisper: Any = None
        self.equipo: Any = None  # jefe + trabajadores en paralelo (equipo.py); None = un mensaje detrás de otro
        from .backend import provider
        if equipo is not None:  # el de la app: el mismo equipo para todo
            self.equipo = equipo
            equipo.conectar("telegram", send_message, self._confirm)
        elif CONFIG.equipo and provider() == "claude-code":
            from .equipo import Equipo
            self.equipo = Equipo(make_agent, avisar=send_message, confirm=self._confirm)

    # ------------------------------------------------------------ bucle
    def start(self) -> None:
        threading.Thread(target=self.run, daemon=True, name="telegram").start()

    def run(self) -> None:
        # Telegram solo deja a un proceso leer los mensajes del bot: si ya lo hace otro Jarvis, nos apartamos.
        self._lock = open(DATA_DIR / "telegram.lock", "w")
        try:
            if sys.platform == "win32":  # sin fcntl: un byte bloqueado del archivo hace lo mismo
                import msvcrt
                msvcrt.locking(self._lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            console.print("[dim]Telegram ya lo atiende otro Jarvis abierto.[/]")
            return
        recientes: list[dict[str, Any]] = []
        try:
            # Lo que llegó con Jarvis apagado: lo reciente se atiende; lo viejo se descarta (_al_arrancar)
            self.offset, recientes, viejos = _al_arrancar()
            if viejos and CONFIG.telegram_chat_id:
                send_message(f"Estaba apagado: descarto {viejos} mensaje(s) de hace más de "
                             f"{CONFIG.telegram_pendientes_min} min. Si aún hace falta, repítemelo.")
        except TelegramError as e:
            console.print(f"[red]Telegram: {e} (revisa TELEGRAM_BOT_TOKEN).[/]")
            return
        except httpx.HTTPError:
            pass
        console.print("[dim]Telegram conectado.[/]")
        if sys.platform == "darwin":
            # Modo escucha (solo Mac): solo en el Jarvis que atiende Telegram (así nunca hay dos vigilantes). Micro
            # Remoto se arranca siempre, para que puedas escuchar el micro desde el móvil aunque no estés vigilando.
            try:  # un fallo del vigilante nunca debe dejarte sin Telegram
                from .vigilante import VIGILANTE, asegurar_micro_remoto
                VIGILANTE.enviar = send_message
                VIGILANTE.enviar_audio = send_audio  # las grabaciones de los momentos con voces
                threading.Thread(target=asegurar_micro_remoto, daemon=True, name="micro-remoto").start()
                threading.Thread(target=VIGILANTE.restaurar, daemon=True, name="vigilante-restaurar").start()
            except Exception as e:  # noqa: BLE001
                console.print(f"[red]Modo escucha no disponible: {e}[/]")
        for up in recientes:  # lo que escribiste mientras cambiabas de sistema
            try:
                self._handle(up)
            except Exception as e:  # noqa: BLE001
                console.print(f"[red]Telegram: {e}[/]")
        while True:
            try:
                updates = _api("getUpdates", 45, offset=self.offset, timeout=30,
                               allowed_updates=["message", "callback_query"])
            except TelegramError as e:
                if e.code == 401:
                    console.print("[red]Telegram: el token no es válido; desactivo el bot.[/]")
                    return
                if e.code == 409:
                    console.print("[yellow]Telegram: otro Jarvis ya está atendiendo este bot.[/]")
                    time.sleep(30)
                else:
                    time.sleep(5)
                continue
            except (httpx.HTTPError, ValueError):
                time.sleep(5)
                continue
            for up in updates:
                self.offset = up["update_id"] + 1
                try:
                    self._handle(up)
                except Exception as e:  # noqa: BLE001
                    console.print(f"[red]Telegram: {e}[/]")

    def _handle(self, up: dict[str, Any]) -> None:
        if "callback_query" in up:
            self._on_button(up["callback_query"])
            return
        msg = up.get("message") or {}
        chat_id = str(msg.get("chat", {}).get("id", ""))
        if not chat_id:
            return
        if not CONFIG.telegram_chat_id:
            send_message(f"Hola. Este chat aún no está vinculado a Jarvis. Tu chat id es {chat_id}. "
                         "Ejecuta «jarvis-telegram --configurar» en el ordenador.", chat_id)
            return
        if chat_id != CONFIG.telegram_chat_id:
            console.print(f"[yellow]Telegram: mensaje ignorado de un chat no autorizado ({chat_id}).[/]")
            return
        text = (msg.get("text") or "").strip()
        if text in ("/start", "/ayuda"):
            send_message(f"Soy {CONFIG.name}. Escríbeme o mándame una nota de voz. «para» detiene lo que esté "
                         "haciendo y /nueva empieza una conversación nueva."
                         + (" /escucha vigila la habitación por el micro del Mac y te avisa aquí si entra alguien."
                            if sys.platform == "darwin" else ""))
            return
        orden = None
        if text:
            try:
                from .vigilante import VIGILANTE
                orden = VIGILANTE.interpretar(text)
            except Exception as e:  # noqa: BLE001
                console.print(f"[red]Modo escucha no disponible: {e}[/]")
            if orden is not None and sys.platform != "darwin":  # el vigilante escucha con el micro del Mac
                send_message("El modo escucha solo funciona en el Mac: ahora estoy en Windows.")
                return
            if orden is not None:  # /escucha on|off…: al momento, sin Claude (en su hilo: puede tardar unos s)
                threading.Thread(target=lambda: send_message(VIGILANTE.comando(orden)), daemon=True,
                                 name="vigilante-orden").start()
                return
        if text.lower().strip(" .!¡") in ("/parar", "/stop", "para", "parar", "stop", "detente", "basta"):
            # Se atiende aquí mismo (no espera a que acabe la petición en curso)
            if self.equipo is not None:
                send_message("⏹ Parados todos." if self.equipo.parar_todo() else "No estaba haciendo nada.")
                T.clear_annotations()
            elif self.agent is not None and self.turn_lock.locked():
                self.agent.interrupt()
                T.clear_annotations()
                send_message("⏹ Parado.")
            else:
                send_message("No estaba haciendo nada.")
            return
        if text == "/nueva":
            if self.equipo is not None:
                self.equipo.reset()
            if self.agent is not None:
                self.agent.reset()
            send_message("Conversación nueva.")
            return
        voice = msg.get("voice") or msg.get("audio")
        if not text and not voice:
            return
        # Con agentes trabajando, al jefe (corregir, preguntar, más tareas); si no, el Jarvis de siempre, que
        # reparte él lo largo (repartir_tareas)
        target = self._turn_equipo if self.equipo is not None and self.equipo.ocupado() else self._turn
        threading.Thread(target=target, args=(text, voice), daemon=True).start()

    def _turn_equipo(self, text: str, voice: dict[str, Any] | None) -> None:
        """Con equipo: el jefe contesta en segundos y reparte; las tareas siguen en segundo plano."""
        stop = threading.Event()
        threading.Thread(target=self._typing, args=(stop,), daemon=True).start()
        try:
            if voice:
                text = self._voice_to_text(voice["file_id"])
                if not text:
                    send_message("No he entendido la nota de voz.")
                    return
                send_message(f"🎙 «{text}»")
            if self._atajo(text):
                return
            T.notify_tool("telegram", {"mensaje": text[:100]})
            from .equipo import DIRECTO
            reply = self.equipo.jefe.mensaje(text)
            if reply == DIRECTO:  # algo simple: lo hace el Jarvis de siempre
                stop.set()
                self._turn(text, None)
                return
            send_message(reply or "Vale.")
        except Exception as e:  # noqa: BLE001
            send_message(f"Error: {e}")
        finally:
            stop.set()

    # ------------------------------------------------------------ turno
    def _turn(self, text: str, voice: dict[str, Any] | None) -> None:
        with self.turn_lock:
            stop = threading.Event()
            threading.Thread(target=self._typing, args=(stop,), daemon=True).start()
            token = T.confirm_override.set(self._confirm)
            try:
                if voice:
                    text = self._voice_to_text(voice["file_id"])
                    if not text:
                        send_message("No he entendido la nota de voz.")
                        return
                    send_message(f"🎙 «{text}»")
                if self._atajo(text):
                    return
                T.notify_tool("telegram", {"mensaje": text[:100]})
                if self.agent is None:
                    self.agent = self.make_agent(confirm=self._confirm)
                    if isinstance(getattr(self.agent, "turn", None), dict):
                        self.agent.turn["origen"] = "telegram"  # lo que reparta, el aviso vuelve aquí
                ctx = self.equipo.contexto() if self.equipo is not None else ""  # lo de sus agentes
                reply = self.agent.ask(PREFIX + ctx + text)
                send_message(reply or "Hecho.")
            except Exception as e:  # noqa: BLE001
                send_message(f"Error: {e}")
                from . import avisos
                if (canal := avisos.canal_si_falla(text)) and canal != "telegram":  # «si falla, avísame por audio»
                    avisos.avisar_fallo(canal, f"No he podido terminar lo que me pediste por Telegram: {str(e)[:200]}")
            finally:
                T.confirm_override.reset(token)
                stop.set()
                # Si ha manejado el Mac desde aquí, su cursor quedó en pantalla: lo quitamos al terminar.
                threading.Timer(2.0, T.clear_annotations).start()

    @staticmethod
    def _atajo(text: str) -> bool:
        """«Abre WhatsApp», «cierra Chrome»: al momento con el atajo, como en el Mac (sin Claude ni agentes)."""
        cmd = T.parse_app_command(text)
        if cmd is None:
            return False
        action, app = cmd
        try:
            with T.input_lock:
                result = T.quick_app(action, app)
        except Exception as e:  # noqa: BLE001
            result = f"Error: {e}"
        if result.startswith("Error"):
            return False  # que lo intente Claude, que tiene más maneras
        if action == "abrir":
            T.user_opened(app)
        T.note_app_used(app)
        send_message(f"📱 {result}")
        return True

    def _typing(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                _api("sendChatAction", chat_id=CONFIG.telegram_chat_id, action="typing")
            except Exception:  # noqa: BLE001
                pass
            stop.wait(4.5)

    def _voice_to_text(self, file_id: str) -> str:
        from faster_whisper import decode_audio

        path = _api("getFile", file_id=file_id)["file_path"]
        data = httpx.get(f"{API}/file/bot{CONFIG.telegram_token}/{path}", timeout=60, verify=_VERIFY).content
        # delete=False: en Windows no se puede abrir otra vez un temporal que sigue abierto
        with tempfile.NamedTemporaryFile(suffix=".ogg", delete=False) as f:
            f.write(data)
            name = f.name
        try:
            audio = decode_audio(name, sampling_rate=16000)
        finally:
            try:
                os.unlink(name)
            except OSError:
                pass
        if self.transcribe:
            return self.transcribe(audio)
        if self._whisper is None:
            from faster_whisper import WhisperModel
            self._whisper = WhisperModel(CONFIG.whisper_model, device="cpu", compute_type="int8",
                                         cpu_threads=CONFIG.whisper_threads)
        segments, _ = self._whisper.transcribe(audio, language=CONFIG.language, beam_size=2, vad_filter=True)
        return " ".join(s.text.strip() for s in segments).strip()

    # ------------------------------------------------------------ confirmaciones
    def _confirm(self, prompt: str, cancelar: threading.Event | None = None, espera_s: float = 180) -> bool | str:
        """Pregunta Sí/No en el chat. En Windows, con la web móvil, el aviso le llega por ahí (urgente) y el mensaje
        de Telegram va en silencio: él contesta aquí, pero el aviso es uno solo. `cancelar`: ya se ha contestado en
        otro sitio (la ventana del PC) y esta pregunta se da por cerrada."""
        from . import avisos
        cid = uuid.uuid4().hex[:12]
        entry: dict[str, Any] = {"event": threading.Event(), "ok": False}
        self.pending[cid] = entry
        en_web = avisos.solo_movil()
        if en_web:
            from . import movil
            en_web = not movil.avisar(f"Necesito tu confirmación (contesta en Telegram): {prompt}"[:1000],
                                      urgente=True, titulo="Jarvis · confirmación", origen="confirmacion")
        msg = send_message(prompt, reply_markup={"inline_keyboard": [[
            {"text": "✅ Una vez", "callback_data": f"ok:{cid}"},
            {"text": "♾️ Siempre", "callback_data": f"siempre:{cid}"},
            {"text": "❌ No", "callback_data": f"no:{cid}"}]]}, **({"disable_notification": True} if en_web else {}))
        fin = time.monotonic() + espera_s
        answered = False
        while not answered and time.monotonic() < fin and not (cancelar is not None and cancelar.is_set()):
            answered = entry["event"].wait(0.5)
        self.pending.pop(cid, None)
        if not answered:
            if cancelar is not None and cancelar.is_set():
                try:  # contestado en el PC: los botones de aquí ya no valen
                    _api("editMessageText", chat_id=CONFIG.telegram_chat_id, message_id=msg["message_id"],
                         text=idiomas.strip_tags(prompt) + "\n\n💻 Contestado en el PC")
                except Exception:  # noqa: BLE001
                    pass
            else:
                send_message("Sin respuesta a tiempo: no lo hago.")
        if answered and entry["ok"] == "siempre":
            from . import permisos
            return permisos.SIEMPRE
        return answered and bool(entry["ok"])

    def _on_button(self, q: dict[str, Any]) -> None:
        chat_id = str(q.get("message", {}).get("chat", {}).get("id", ""))
        action, _, cid = (q.get("data") or "").partition(":")
        entry = self.pending.get(cid)
        ok = action in ("ok", "siempre")
        hecho = "♾️ Permitido siempre" if action == "siempre" else "✅ Permitido" if ok else "❌ Rechazado"
        try:
            _api("answerCallbackQuery", callback_query_id=q["id"],
                 text=hecho.split(" ", 1)[1] if entry else "Ya no está pendiente")
            if entry:
                msg = q["message"]
                _api("editMessageText", chat_id=chat_id, message_id=msg["message_id"],
                     text=msg.get("text", "") + "\n\n" + hecho)
        except TelegramError:
            pass
        if entry and chat_id == CONFIG.telegram_chat_id:
            entry["ok"] = "siempre" if action == "siempre" else ok
            entry["event"].set()


# ---------------------------------------------------------------- comando jarvis-telegram

def _set_env(name: str, value: str) -> None:
    if sys.platform == "win32" and name == "TELEGRAM_CHAT_ID":  # ver config.py: en Windows va aparte
        (DATA_DIR / "telegram_chat_id").write_text(value)
        return
    env = PROJECT_DIR / ".env"
    text = env.read_text() if env.exists() else ""
    line = f"{name}={value}"
    if re.search(rf"^{name}=.*$", text, flags=re.M):
        text = re.sub(rf"^{name}=.*$", line, text, flags=re.M)
    else:
        text = text.rstrip("\n") + f"\n{line}\n"
    env.write_text(text)


def link_chat() -> None:
    """Espera el primer mensaje al bot y guarda ese chat como el único autorizado."""
    try:
        me = _api("getMe")
        last = _api("getUpdates", offset=-1, timeout=0)
    except (TelegramError, httpx.HTTPError) as e:
        console.print(f"[red]No puedo conectar con el bot: {e}. Revisa TELEGRAM_BOT_TOKEN en .env.[/]")
        sys.exit(1)
    offset = last[-1]["update_id"] + 1 if last else 0
    console.print(f"Abre Telegram y envía cualquier mensaje a [bold]@{me['username']}[/]. Esperando…")
    deadline = time.time() + 300
    while time.time() < deadline:
        for up in _api("getUpdates", 40, offset=offset, timeout=30, allowed_updates=["message"]):
            offset = up["update_id"] + 1
            chat = up.get("message", {}).get("chat", {})
            if chat.get("id"):
                _set_env("TELEGRAM_CHAT_ID", str(chat["id"]))
                who = chat.get("first_name") or chat.get("title") or chat["id"]
                CONFIG.telegram_chat_id = str(chat["id"])
                send_message(f"Vinculado. Soy {CONFIG.name}: ya puedes escribirme o mandarme notas de voz.")
                console.print(f"[green]Vinculado con {who}. Guardado en .env.[/]")
                return
    console.print("[red]No ha llegado ningún mensaje en 5 minutos.[/]")
    sys.exit(1)


def configure() -> None:
    """Windows: pide el token del bot (sin mostrarlo), lo guarda en el Administrador de credenciales y vincula el chat."""
    import getpass
    from . import wincred
    token = getpass.getpass("Pega el token de @BotFather (no se ve al pegarlo) y pulsa Intro: ").strip()
    if not re.fullmatch(r"\d{6,}:[\w-]{30,}", token):
        console.print("[red]Eso no parece un token de Telegram (algo como 123456789:AAF…).[/]")
        sys.exit(1)
    if not wincred.write("jarvis-telegram-bot-token", token):
        console.print("[red]No he podido guardar el token en el Administrador de credenciales.[/]")
        sys.exit(1)
    CONFIG.telegram_token = token
    link_chat()


def main() -> None:
    ap = argparse.ArgumentParser(description="Jarvis por Telegram")
    ap.add_argument("--vincular", action="store_true", help="vincula tu chat de Telegram con Jarvis")
    ap.add_argument("--configurar", action="store_true",
                    help="(Windows) guarda el token del bot y vincula tu chat, todo de una vez")
    args = ap.parse_args()
    if args.configurar:
        configure()
        return
    if not CONFIG.telegram_token:
        console.print("[red]Falta TELEGRAM_BOT_TOKEN en .env (créalo con @BotFather en Telegram).[/]")
        sys.exit(1)
    if args.vincular:
        link_chat()
        return
    if not CONFIG.telegram_chat_id:
        console.print("[yellow]Primero vincula tu chat: jarvis-telegram --vincular[/]")
        sys.exit(1)
    from .avisos import Avisador
    from .backend import make_agent
    Avisador().start()  # sin ventana también te llegan los avisos y los del calendario
    console.print(f"[cyan]{CONFIG.name} escuchando en Telegram. Ctrl+C para salir.[/]")
    try:
        TelegramBridge(make_agent).run()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

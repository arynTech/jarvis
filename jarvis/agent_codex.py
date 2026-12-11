"""Cerebro con la cuenta de ChatGPT de quien usa Jarvis: Codex de OpenAI (JARVIS_PROVIDER=codex).

Jarvis arranca `codex app-server` (el programa oficial de OpenAI, sin modificar) y le habla por JSON-RPC.
La sesión es la de `codex login` con la cuenta de esa persona, guardada en su propia carpeta (~/.jarvis/codex),
aparte de cualquier otro Codex que haya en el ordenador. El consumo cuenta contra los límites de su plan de ChatGPT.
OpenAI permite este inicio de sesión en aplicaciones locales y de código abierto; un producto de pago o alojado
tiene que pedirle permiso antes.

Las herramientas del Mac van como «herramientas dinámicas»: Codex las pide y Jarvis las ejecuta aquí mismo,
con sus confirmaciones de siempre. Las propias de Codex (terminal, editar archivos, navegador, plugins) van
apagadas: todo pasa por las de Jarvis. Solo se deja su búsqueda web.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from rich.console import Console

from . import atajos
from . import guard
from . import tools as T
from .agent import STABLE_SYSTEM, _lang_name, _load_memory, os_description, strip_filler
from .agent_claude_code import (
    _LOOK, IDLE_RESET, PRO_TOOLS, RETRY_NUDGE, SCREEN_NUDGE, SHOT_NOTE, SILENCE_TIMEOUT, TASK_MARK, TURN_MAX,
    ClaudeCodeJarvis, _gives_up, clean_prompt,
)
from .config import CONFIG, DATA_DIR

console = Console()

CODEX_VERSION = "0.161.0"  # la probada con Jarvis (install.sh baja esta): el protocolo de app-server aún cambia
CODEX_HOME = Path(os.environ.get("JARVIS_CODEX_HOME") or DATA_DIR / "codex").expanduser()

# Lo de Codex que no queremos: su terminal y sus archivos (pasan por las herramientas de Jarvis, que piden
# permiso para lo peligroso), plugins, apps, navegador, control del ordenador, subagentes, imágenes…
# (code_mode_host NO: en esta versión todas las llamadas a herramientas pasan por ese programa auxiliar,
# bin/codex-code-mode-host, que viene en el paquete completo de Codex junto a bin/codex)
_OFF = ("shell_tool", "unified_exec", "apps", "plugins", "multi_agent", "computer_use", "browser_use",
        "browser_use_external", "in_app_browser", "image_generation", "goals", "skill_search", "tool_suggest",
        "hooks")
_CONFIG = ('web_search="live"',            # su búsqueda web sí
           "project_doc_max_bytes=0",       # sin AGENTS.md de ninguna carpeta
           "notify=[]",                     # sin lanzar programas al acabar cada respuesta
           "check_for_update_on_startup=false")
_EFFORTS = ("low", "medium", "high", "xhigh", "max")

# Cómo es la memoria aquí: los chats de Codex no pasan a los recuerdos (recuerdos.py lee los de Claude Code),
# así que fuera la parte del prompt que promete recordar otras conversaciones.
_CROSS_CHAT = "Tienes memoria de todos los chats anteriores"
CODEX_NOTE = """
Tus herramientas: las del Mac son las funciones que tienes (take_screenshot, click, run_shell, chrome…) y para
buscar en internet tienes la búsqueda web. No tienes otra terminal ni otro editor de archivos aparte de esas
funciones. Lo que dices al final es lo único que se oye: una respuesta corta, hablada y sin Markdown.
"""

NO_CODEX = ("No encuentro Codex, el programa oficial de OpenAI con el que pienso usando tu cuenta de ChatGPT. "
            "Vuelve a pasar el instalador de Jarvis o instálalo con «npm install -g @openai/codex».")
LOGIN_HELP = ("Para pensar necesito que entres con tu cuenta de ChatGPT. Te he abierto la página en el navegador: "
              "entra y, cuando acabe, vuelve a pedírmelo.")
LOGIN_FAIL = ("Para pensar necesito tu cuenta de ChatGPT y no he podido abrir la página para entrar. "
              "Abre la configuración de Jarvis y pulsa «Entrar con ChatGPT».")
BUSY = "ChatGPT está saturado ahora mismo. Prueba otra vez en un momento."


def codex_bin() -> str | None:
    """El Codex de Jarvis (install.sh deja el paquete completo en ~/.jarvis/codex/pkg) o, si no, el que haya."""
    for c in (os.environ.get("JARVIS_CODEX_BIN"), CODEX_HOME / "pkg" / "bin" / "codex"):
        if c and os.access(c, os.X_OK):
            return str(c)
    for c in (shutil.which("codex"), Path.home() / ".npm-global/bin/codex", "/opt/homebrew/bin/codex",
              "/usr/local/bin/codex"):
        if c and os.access(c, os.X_OK):
            return str(c)
    return None


class RpcError(RuntimeError):
    pass


class _Rpc:
    """`codex app-server` por stdio: una línea JSON por mensaje (peticiones, respuestas y avisos)."""

    def __init__(self, binary: str, on_event: Callable[[str, dict[str, Any]], None],
                 on_request: Callable[[str, dict[str, Any]], Any]) -> None:
        CODEX_HOME.mkdir(parents=True, exist_ok=True)
        env = {**os.environ, "CODEX_HOME": str(CODEX_HOME)}
        for k in ("OPENAI_API_KEY", "CODEX_API_KEY"):  # con clave en el entorno no usaría su plan de ChatGPT
            env.pop(k, None)
        args = [binary, "app-server"]
        for f in _OFF:
            args += ["--disable", f]
        for c in _CONFIG:
            args += ["-c", c]
        self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     text=True, encoding="utf-8", bufsize=1, env=env, cwd=str(DATA_DIR),
                                     start_new_session=True)
        self.on_event, self.on_request = on_event, on_request
        self._id = 0
        self._send_lock = threading.Lock()
        self._waiting: dict[int, list[Any]] = {}  # id → [Event, respuesta]
        threading.Thread(target=self._read, daemon=True, name="codex-rpc").start()
        threading.Thread(target=self._drain_stderr, daemon=True, name="codex-stderr").start()

    def alive(self) -> bool:
        return self.proc.poll() is None

    def _send(self, obj: dict[str, Any]) -> None:
        with self._send_lock:
            assert self.proc.stdin is not None
            self.proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()

    def request(self, method: str, params: dict[str, Any] | None = None, timeout: float = 60) -> Any:
        with self._send_lock:
            self._id += 1
            rid = self._id
        slot = [threading.Event(), None]
        self._waiting[rid] = slot
        try:
            self._send({"id": rid, "method": method, "params": params or {}})
            if not slot[0].wait(timeout):
                raise TimeoutError(f"Codex no responde a {method}")
        finally:
            self._waiting.pop(rid, None)
        msg = slot[1] or {}
        if "error" in msg:
            raise RpcError(str(msg["error"].get("message") or msg["error"]))
        return msg.get("result") or {}

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        self._send({"method": method, **({"params": params} if params is not None else {})})

    def _answer(self, msg: dict[str, Any]) -> None:
        """Una petición de Codex (una herramienta, un permiso…): en su propio hilo, que puede tardar."""
        try:
            result = self.on_request(msg["method"], msg.get("params") or {})
            self._send({"id": msg["id"], "result": result})
        except Exception as e:  # noqa: BLE001
            with contextlib.suppress(Exception):
                self._send({"id": msg["id"], "error": {"code": -32603, "message": str(e)}})

    def _read(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if "method" in msg and "id" in msg:
                threading.Thread(target=self._answer, args=(msg,), daemon=True).start()
            elif "method" in msg:
                try:
                    self.on_event(msg["method"], msg.get("params") or {})
                except Exception as e:  # noqa: BLE001  (un aviso mal leído no tumba la conexión)
                    console.print(f"[yellow]codex: aviso {msg['method']} no procesado: {e}[/]")
            elif (slot := self._waiting.get(msg.get("id"))) is not None:
                slot[1] = msg
                slot[0].set()
        for slot in list(self._waiting.values()):  # se ha cerrado: que nadie se quede esperando
            slot[1] = {"error": {"message": "Codex se ha cerrado"}}
            slot[0].set()
        self.on_event("__closed__", {"rpc": self})

    def _drain_stderr(self) -> None:
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            if "error" in line.lower():
                console.print(f"[dim]codex: {line.rstrip()[:300]}[/]")

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.proc.terminate()


class _Turn:
    """Lo que va pasando en una petición (un «turn» de Codex)."""

    def __init__(self, thread: str, nudge: bool, base: list[int]) -> None:
        self.thread = thread            # el hilo de Codex de esta petición: solo cuentan sus avisos
        self.base = base                # tokens del hilo al empezar (Codex manda el total acumulado)
        self.id: str | None = None
        self.done = threading.Event()
        self.error: dict[str, Any] | None = None
        self.final = ""                 # lo que se ha dicho
        self.held: list[str] = []       # mensajes sin fase: final si no viene otra herramienta detrás
        self.nudge = nudge              # si va a pasarte la tarea sin mirar la pantalla, no se dice
        self.gave_up = False
        self.screen_used = False
        self.n_tools = 0
        self.started = time.time()


class CodexJarvis:
    """Misma interfaz que ClaudeCodeJarvis (ask, reset, interrupt…), sin lista de chats guardados."""

    # Iguales que con Claude: qué va en segundo plano y la nota de las lecciones aprendidas
    _wants_background = ClaudeCodeJarvis._wants_background
    _learning = ClaudeCodeJarvis._learning

    def __init__(self, on_text: Callable[[str], None] | None = None,
                 confirm: T.ConfirmFn | None = None, **_: Any) -> None:
        self.on_text = on_text
        self.confirm = confirm  # None = la confirmación global (diálogo del Mac o terminal)
        self.total_cost = 0.0   # con el plan de ChatGPT no hay coste por uso
        self.last_ask = 0.0
        self.last_activity = 0.0
        self.session_id: str | None = None  # el hilo de Codex en curso; None = uno nuevo en la próxima pregunta
        self.stop = threading.Event()
        self.slot: Any = None
        self.attach_next: list[dict[str, Any]] | None = None
        self.on_thought: Callable[[str], None] | None = None
        self.on_step: Callable[[str, dict[str, Any]], None] | None = None
        self.turn: dict[str, Any] = {"tainted": False, "source": "", "approved": False}
        self.model = CONFIG.codex_model
        self.pro_until = self.background_until = 0.0
        self.last_stats: dict[str, Any] | None = None
        self.account: dict[str, Any] | None = None
        self._rpc: _Rpc | None = None
        self._cur: _Turn | None = None
        self._limits: dict[str, Any] | None = None
        self._usage_total: list[int] = [0, 0, 0, 0]  # tokens acumulados del hilo en curso
        self._connect_lock = threading.Lock()
        self._thread_lock = threading.Lock()
        self._screen_lock = threading.Lock()  # clics, teclas y capturas, uno tras otro y en orden
        user = CONFIG.user_name or os.environ.get("USER") or "desconocido"
        system = STABLE_SYSTEM.format(name=CONFIG.name, lang_name=_lang_name(CONFIG.language),
                                      osname=os_description(), user=user, home=os.path.expanduser("~"))
        self.system = "\n".join(b for b in re.split(r"\n(?=- )", system) if _CROSS_CHAT not in b) + CODEX_NOTE
        threading.Thread(target=self._warm, daemon=True, name="codex-arranque").start()

    # ------------------------------------------------------------ conexión
    def _warm(self) -> None:
        """Arranca Codex ya, para que la primera pregunta no espere al arranque."""
        try:
            self._connect()
            if self.account:
                self._ensure_thread()
        except Exception as e:  # noqa: BLE001
            console.print(f"[yellow]Codex no ha arrancado todavía: {e}[/]")

    def _connect(self) -> _Rpc:
        with self._connect_lock:
            if self._rpc is not None and self._rpc.alive():
                return self._rpc
            binary = codex_bin()
            if not binary:
                raise RuntimeError(NO_CODEX)
            rpc = _Rpc(binary, self._on_event, self._on_request)
            rpc.request("initialize", {"clientInfo": {"name": "jarvis", "title": "Jarvis", "version": "1.0"},
                                       "capabilities": {"experimentalApi": True}}, timeout=30)
            rpc.notify("initialized")
            self.account = rpc.request("account/read", {"refreshToken": False}).get("account")
            self._rpc, self.session_id = rpc, None  # proceso nuevo: hilo nuevo
            return rpc

    def _ensure_thread(self) -> str:
        # El arranque en segundo plano y la primera pregunta pueden llegar a la vez: un solo hilo
        # (con dos, la respuesta llegaba por el que no se escuchaba y la petición se quedaba colgada).
        with self._thread_lock:
            return self._new_thread_if_needed()

    def _new_thread_if_needed(self) -> str:
        rpc = self._connect()
        if self.session_id:
            return self.session_id
        # Las del equipo de agentes no: el equipo solo funciona con Claude Code (equipo.py)
        tools = [{"type": "function", "name": t["name"], "description": t["description"],
                  "inputSchema": t["input_schema"]} for t in T.TOOLS
                 if "input_schema" in t and t["name"] not in ("tarea_de_agente", "repartir_tareas")]
        self._lessons_known = set(T.lessons())  # las que ya van en estas instrucciones (vía _load_memory)
        params = {"model": self.model or None, "cwd": str(DATA_DIR), "approvalPolicy": "never", "sandbox": "read-only",
                  "baseInstructions": f"{self.system}\n{_load_memory()}", "ephemeral": True,
                  "serviceName": "jarvis", "dynamicTools": tools}
        try:
            r = rpc.request("thread/start", params)
        except RpcError as e:
            if not self.model:
                raise
            # Su plan no tiene ese modelo (o ya no existe): el que le toque por defecto
            console.print(f"[yellow]Codex: sin el modelo {self.model} ({e}); uso el de su cuenta.[/]")
            self.model = ""
            r = rpc.request("thread/start", {**params, "model": None})
        self.session_id = r["thread"]["id"]
        self.model = r.get("model") or self.model
        self._usage_total = [0, 0, 0, 0]
        return self.session_id

    # ------------------------------------------------------------ avisos de Codex
    def _on_event(self, method: str, p: dict[str, Any]) -> None:
        self.last_activity = time.time()
        if method == "account/updated":
            self.account = {"type": p["authMode"], "planType": p.get("planType")} if p.get("authMode") else None
            return
        if method == "account/login/completed":
            if p.get("success"):
                console.print("[green]Codex: cuenta de ChatGPT conectada.[/]")
                threading.Thread(target=self._refresh_account, daemon=True).start()
            return
        if method == "account/rateLimits/updated":
            self._limits = p.get("rateLimits")
            return
        cur = self._cur
        if method == "__closed__":
            if p.get("rpc") is not self._rpc:
                return  # el aviso de un Codex anterior, ya sustituido: no toca al de ahora
            self.session_id = None
            if cur is not None:
                cur.error = cur.error or {"message": "Codex se ha cerrado de repente."}
                cur.done.set()
            return
        if cur is None or (p.get("threadId") and p["threadId"] != cur.thread):
            return
        if method == "turn/started":
            cur.id = p["turn"]["id"]
        elif method == "item/started" and p["item"].get("type") == "dynamicToolCall":
            item = p["item"]
            cur.n_tools += 1
            cur.screen_used = cur.screen_used or item["tool"] in PRO_TOOLS
            for text in cur.held:  # lo que dijo antes de usar una herramienta era narración, no la respuesta
                self._emit(self.on_thought, text)
            cur.held = []
            self._emit(self.on_step, item["tool"], item.get("arguments") or {})
        elif method == "item/completed":
            item = p["item"]
            if item.get("type") == "agentMessage":
                text = strip_filler(item.get("text") or "").strip()
                if not text:
                    pass
                elif item.get("phase") == "commentary":
                    self._emit(self.on_thought, text)
                elif item.get("phase") == "final_answer":
                    self._final(cur, text)
                else:
                    cur.held.append(text)
            elif item.get("type") == "webSearch":
                token = guard.turn_state.set(self.turn)  # ha leído webs: modo desconfiado (guard.py)
                guard.mark_untrusted("WebSearch")
                guard.turn_state.reset(token)
        elif method == "thread/tokenUsage/updated":
            self._stats(cur, p["tokenUsage"]["total"])
        elif method == "error" and not p.get("willRetry"):
            cur.error = p.get("error")
        elif method == "turn/completed":
            turn = p["turn"]
            if turn.get("status") == "failed" and not cur.error:
                cur.error = turn.get("error") or {"message": "Codex no ha podido acabar la petición."}
            for text in cur.held:
                self._final(cur, text)
            cur.held = []
            if self.last_stats is not None:
                self.last_stats["ms"] = turn.get("durationMs") or int((time.time() - cur.started) * 1000)
            cur.done.set()

    def _final(self, cur: _Turn, text: str) -> None:
        if cur.nudge and not cur.final and _gives_up(text) and not self.stop.is_set():
            cur.gave_up = True  # esta frase no se dice: ask le manda hacerlo con la pantalla
            return
        piece = (" " if cur.final else "") + text
        cur.final += piece
        if self.on_text:
            self.on_text(piece)

    def _refresh_account(self) -> None:
        with contextlib.suppress(Exception):
            self.account = self._connect().request("account/read", {"refreshToken": False}).get("account")

    # ------------------------------------------------------------ peticiones de Codex
    def _on_request(self, method: str, p: dict[str, Any]) -> Any:
        if method == "item/tool/call":
            items, ok = self._tool(p.get("tool", ""), p.get("arguments") or {})
            return {"contentItems": items, "success": ok}
        # Su terminal y sus archivos van apagados; si aun así pidiera permiso para algo suyo, no.
        if method in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
            return {"decision": "decline"}
        if method in ("applyPatchApproval", "execCommandApproval"):
            return {"decision": {"denied": {"rejection": "Jarvis no lo permite: usa sus herramientas."}}}
        if method == "item/tool/requestUserInput":
            return {"answers": {}}
        if method == "mcpServer/elicitation/request":
            return {"action": "decline", "content": None, "_meta": None}
        raise RpcError(f"Jarvis no atiende {method}")

    def _run_tool(self, name: str, args: dict[str, Any]) -> tuple[Any, bool]:
        token = T.confirm_override.set(self.confirm) if self.confirm else None
        state = guard.turn_state.set(self.turn)
        stop = T.stop_flag.set(self.stop)
        slot = T.worker_slot.set(self.slot)
        try:
            return T.execute_tool(name, args)
        finally:
            T.worker_slot.reset(slot)
            T.stop_flag.reset(stop)
            guard.turn_state.reset(state)
            if token is not None:
                T.confirm_override.reset(token)

    def _tool(self, name: str, args: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
        if self.stop.is_set():
            return [{"type": "inputText", "text": "El usuario ha parado la petición: no sigas."}], False
        lock = self._screen_lock if name in T.SCREEN_INPUT | {"take_screenshot"} else contextlib.nullcontext()
        with lock:
            content, is_error = self._run_tool(name, dict(args))
        self.last_activity = time.time()
        items: list[dict[str, Any]] = []
        for b in content if isinstance(content, list) else [{"type": "text", "text": str(content)}]:
            if b.get("type") == "image":
                items.append({"type": "inputImage",
                              "imageUrl": f"data:{b['source']['media_type']};base64,{b['source']['data']}"})
            elif b.get("type") == "text":
                items.append({"type": "inputText", "text": ("ERROR: " if is_error else "") + str(b["text"])})
        return items or [{"type": "inputText", "text": "(sin resultado)"}], not is_error

    # ------------------------------------------------------------ turno
    def interrupt(self) -> None:
        """Para en seco: ninguna herramienta más y Codex deja de generar."""
        self.stop.set()
        cur, rpc = self._cur, self._rpc
        if cur is not None and cur.id and rpc is not None and rpc.alive():
            params = {"threadId": self.session_id, "turnId": cur.id}
            threading.Thread(target=self._quiet, args=(rpc.request, "turn/interrupt", params, 10),
                             daemon=True).start()

    @staticmethod
    def _quiet(fn: Callable[..., Any], *args: Any) -> None:
        with contextlib.suppress(Exception):
            fn(*args)

    def reset(self) -> None:
        """Conversación nueva en la próxima pregunta."""
        old, self.session_id = self.session_id, None
        self.pro_until = self.background_until = 0.0
        rpc = self._rpc
        if old and rpc is not None and rpc.alive():
            threading.Thread(target=self._quiet, args=(rpc.request, "thread/unsubscribe", {"threadId": old}, 10),
                             daemon=True).start()

    def idle_expired(self) -> bool:
        return bool(self.last_ask) and time.time() - self.last_ask > IDLE_RESET and self._rpc is not None

    def ask(self, user_text: str) -> str:
        if self.idle_expired():
            self.reset()  # rato sin usarlo: empezamos limpio
        self.last_ask = self.last_activity = time.time()
        try:
            self._connect()
        except Exception as e:  # noqa: BLE001
            if str(e) == NO_CODEX:
                return self._say(NO_CODEX)
            raise RuntimeError(f"No se pudo arrancar Codex: {e}") from e
        if not self.account:
            return self._say(self._login())
        background = self._wants_background(user_text)
        self.turn.update(tainted=False, source="", approved=False, req=time.time(), background=background)
        if background:
            console.print("[dim]🤫 en segundo plano: sin tocar la pantalla[/]")
        self.stop.clear()
        now = dt.datetime.now().strftime("%A %d de %B de %Y, %H:%M")
        hechos = "" if clean_prompt(user_text).startswith(TASK_MARK) else atajos.contexto(self)  # «pero la original»
        prompt = f"(Fecha y hora: {now})\n{hechos}{user_text}" + self._learning(user_text)
        cur = self._run(prompt, self._screen_for(user_text, background), nudge=not background)
        text = cur.final
        if cur.gave_up and not self.stop.is_set() and not cur.error:
            # Iba a pasarte la tarea sin intentarlo: que lo haga él (con la pantalla o por la otra vía)
            console.print("[dim]🖱 iba a rendirse: le mando probar la otra vía (pantalla o herramientas)[/]")
            again = self._run(RETRY_NUDGE if cur.screen_used else SCREEN_NUDGE, None, nudge=False)
            text, cur = f"{text} {again.final}".strip(), again
        if cur.error and not self.stop.is_set():
            return self._say(self._error_text(cur.error))
        return text.strip()

    def _run(self, prompt: str, shot: list[dict[str, Any]] | None, nudge: bool) -> _Turn:
        """Una vuelta de Codex con este mensaje; vuelve cuando acaba (o se para, o se cuelga)."""
        inputs: list[dict[str, Any]] = []
        if shot:
            note = " ".join(b.get("text", "") for b in shot if b.get("type") == "text")
            inputs += [{"type": "image", "url": f"data:{b['source']['media_type']};base64,{b['source']['data']}"}
                       for b in shot if b.get("type") == "image"]
            inputs.append({"type": "text", "text": SHOT_NOTE.format(note=note), "text_elements": []})
        inputs.append({"type": "text", "text": prompt, "text_elements": []})
        self.last_stats = None
        for attempt in range(2):
            thread_id = self._ensure_thread()
            cur = _Turn(thread_id, nudge, list(self._usage_total))
            params: dict[str, Any] = {"threadId": thread_id, "input": inputs}
            if CONFIG.effort in _EFFORTS:
                params["effort"] = CONFIG.effort
            self._cur = cur
            try:
                cur.id = self._connect().request("turn/start", params)["turn"]["id"]
                break
            except RpcError as e:
                self._cur = None
                if attempt == 0 and "thread" in str(e).lower():
                    self.session_id = None  # el hilo ya no existe (Codex se reinició): uno nuevo
                    continue
                raise RuntimeError(f"Codex: {e}") from e
        while not cur.done.wait(5):
            now = time.time()
            if T.confirming:  # esperando a que respondas a un permiso: no es un cuelgue
                self.last_activity = now
            if now - self.last_activity > SILENCE_TIMEOUT:
                why = "ChatGPT lleva 10 minutos sin dar señales; he cortado la petición."
            elif now - self.last_ask > TURN_MAX:
                why = "La tarea lleva más de hora y media; la he cortado por seguridad."
            else:
                continue
            self.interrupt()
            self._cur = None
            raise RuntimeError(why)
        self._cur = None
        self._log_usage()
        return cur

    def _screen_for(self, user_text: str, background: bool) -> list[dict[str, Any]] | None:
        """La captura que va con este mensaje: la del atajo ⌃⌥⌘, o una al momento si dice «mira…»."""
        shot, self.attach_next = self.attach_next, None
        text = clean_prompt(user_text)
        if shot is None and not background and self.slot is None and not text.startswith(TASK_MARK) \
                and _LOOK.search(text):
            console.print("[dim]👀 «mira…»: le mando ya la pantalla[/]")
            shot = T.take_screenshot("screen")
        if not shot or not any(b.get("type") == "image" for b in shot):
            return None
        return shot

    # ------------------------------------------------------------ cuenta, límites y errores
    def _login(self) -> str:
        """Sin cuenta: abre la página de ChatGPT para entrar (la de OpenAI, con su propio inicio de sesión)."""
        try:
            r = self._connect().request("account/login/start", {"type": "chatgpt"})
            url = r.get("authUrl")
            if not url:
                return LOGIN_FAIL
            subprocess.run(["open", url], check=False)
            return LOGIN_HELP
        except Exception as e:  # noqa: BLE001
            console.print(f"[yellow]Codex: no pude empezar el inicio de sesión: {e}[/]")
            return LOGIN_FAIL

    def _error_text(self, err: dict[str, Any]) -> str:
        info, msg = err.get("codexErrorInfo"), str(err.get("message") or "")
        low = msg.lower()
        if info == "usageLimitExceeded" or "usage limit" in low:
            return f"Has llegado al límite de uso de tu plan de ChatGPT. {self._resets(msg)}"
        if info == "unauthorized" or "log in" in low or "401" in low:
            self.account = None
            return self._login()
        if info == "contextWindowExceeded":
            self.reset()
            return "La conversación se había hecho demasiado larga y empiezo una nueva. Repíteme lo último, por favor."
        if info in ("serverOverloaded", "rateLimitExceeded"):
            return BUSY
        raise RuntimeError(f"ChatGPT: {msg or info}")

    def _resets(self, msg: str) -> str:
        """«Se renueva a las 15:28» (de los límites que manda Codex o, si no, de su mensaje en inglés)."""
        lim = self._limits or {}
        for w in (lim.get("primary"), lim.get("secondary")):
            if w and (w.get("usedPercent") or 0) >= 100 and w.get("resetsAt"):
                when = dt.datetime.fromtimestamp(w["resetsAt"])
                day = "" if when.date() == dt.date.today() else when.strftime("el %d/%m ")
                return f"Se renueva {day}a las {when.strftime('%H:%M')}."
        if m := re.search(r"at (\d{1,2}):(\d{2}) ?([AP]M)", msg, re.I):
            h = int(m.group(1)) % 12 + (12 if m.group(3).upper() == "PM" else 0)
            return f"Se renueva a las {h:02d}:{m.group(2)}."
        return "Se renueva dentro de un rato."

    # ------------------------------------------------------------ uso
    def _stats(self, cur: _Turn, total: dict[str, Any]) -> None:
        """Tokens de esta petición: Codex manda el total del hilo; lo de ahora es la diferencia con el inicio."""
        now = [int(total.get(k) or 0) for k in ("inputTokens", "cachedInputTokens", "cacheWriteInputTokens",
                                                "outputTokens")]
        self._usage_total = now
        d = [a - b for a, b in zip(now, cur.base)]
        # En OpenAI la entrada ya incluye lo leído de caché
        self.last_stats = {"models": [self.model or "codex"], "in": max(0, d[0] - d[1] - d[2]), "cache_r": d[1],
                           "cache_w": d[2], "out": d[3], "ms": None}

    def _log_usage(self) -> None:
        s = self.last_stats
        if not s:
            return
        with contextlib.suppress(OSError), open(CONFIG.log_file, "a") as f:
            f.write(f"{dt.datetime.now().isoformat(timespec='seconds')} model={s['models'][0]} plan=chatgpt "
                    f"in={s['in']} cache_r={s['cache_r']} out={s['out']} ms={s['ms']}\n")

    @staticmethod
    def _emit(fn: Callable[..., None] | None, *args: Any) -> None:
        if fn is None:
            return
        try:
            fn(*args)
        except Exception:  # noqa: BLE001  (lo de la isla nunca debe romper una petición)
            pass

    def _say(self, text: str) -> str:
        if self.on_text:
            self.on_text(text)
        return text

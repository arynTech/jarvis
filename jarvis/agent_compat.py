"""Cerebro para cualquier API compatible con la de OpenAI (Chat Completions) con las mismas herramientas:
Google Gemini, OpenRouter, Groq, Mistral, DeepSeek, xAI, Ollama (modelos locales) o la dirección que se ponga en
JARVIS_BASE_URL. Qué proveedor, qué modelo y qué clave se usan lo decide `backend.py`."""
from __future__ import annotations

import datetime as dt
import json
import os
import threading
import time
from typing import Any, Callable

import openai
from rich.console import Console

from . import backend
from .agent import STABLE_SYSTEM, _lang_name, _load_memory, os_description
from .config import CONFIG
from .tools import TOOLS, execute_tool

console = Console()

MAX_STEPS = 16  # herramientas seguidas en una misma petición


def _tools() -> list[dict[str, Any]]:
    return [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                              "parameters": t["input_schema"]}}
            for t in TOOLS if "input_schema" in t]


class CompatJarvis:
    def __init__(self, on_text: Callable[[str], None] | None = None,
                 on_sentence_end: Callable[[], None] | None = None, **_: Any) -> None:
        p = backend.proveedor()
        self.proveedor = p.nombre if p else "la API"
        self.model = backend.modelo()
        # Ollama y otros servidores locales no piden clave, pero el SDK exige que haya algo
        key = (backend.clave(p.id) if p else "") or "sin-clave"
        self.client = openai.OpenAI(base_url=backend.base_url() or None, api_key=key, timeout=120.0, max_retries=0)
        self.on_text = on_text
        self.on_sentence_end = on_sentence_end
        self.total_cost = 0.0  # cada proveedor cobra distinto: aquí solo se cuentan los tokens
        self.messages: list[dict[str, Any]] = []
        self.stop = threading.Event()  # «para»
        self.stable_system = STABLE_SYSTEM.format(
            name=CONFIG.name, lang_name=_lang_name(CONFIG.language), osname=os_description(),
            user=CONFIG.user_name or os.environ.get("USER") or os.environ.get("USERNAME", "desconocido"),
            home=os.path.expanduser("~"),
        )
        self.tools: list[dict[str, Any]] | None = _tools()
        self._imagenes = True  # se apaga si el modelo no admite imágenes

    # ------------------------------------------------------------ utilidades
    def _system(self) -> str:
        now = dt.datetime.now().strftime("%A %d de %B de %Y, %H:%M")
        return f"{self.stable_system}\n\n{_load_memory()}\n\nFecha y hora actual: {now}."

    def _trim_history(self) -> None:
        """Recorta por turnos del usuario, sin partir una llamada a herramienta de su resultado."""
        idx = [i for i, m in enumerate(self.messages)
               if m["role"] == "user" and isinstance(m["content"], str)]
        if len(idx) > CONFIG.max_history_turns:
            self.messages = self.messages[idx[-CONFIG.max_history_turns]:]

    def _log_usage(self, usage: Any) -> None:
        if usage is None:
            return
        inp = getattr(usage, "prompt_tokens", 0) or 0
        out = getattr(usage, "completion_tokens", 0) or 0
        try:
            with open(CONFIG.log_file, "a") as f:
                f.write(f"{dt.datetime.now().isoformat(timespec='seconds')} model={self.model} in={inp} out={out}\n")
        except OSError:
            pass

    def reset(self) -> None:
        self.messages = []

    def interrupt(self) -> None:
        self.stop.set()

    # ------------------------------------------------------------ conversación
    def ask(self, user_text: str) -> str:
        from . import chrome
        chrome.new_request()  # chrome reutiliza su pestaña dentro de una misma petición
        self.messages.append({"role": "user", "content": user_text})
        self._trim_history()
        self.stop.clear()
        final_text = ""
        for _ in range(MAX_STEPS):
            if self.stop.is_set():
                break
            text, calls = self._call()
            final_text += text
            msg: dict[str, Any] = {"role": "assistant", "content": text or None}
            if calls:
                msg["tool_calls"] = [{"id": c["id"], "type": "function",
                                      "function": {"name": c["name"], "arguments": c["arguments"] or "{}"}}
                                     for c in calls]
            self.messages.append(msg)
            if not calls:
                break
            images: list[dict[str, Any]] = []
            for c in calls:
                try:
                    args = json.loads(c["arguments"] or "{}")
                except json.JSONDecodeError:
                    args = {}
                content, is_error = execute_tool(c["name"], args if isinstance(args, dict) else {})
                if isinstance(content, list):  # captura de pantalla: bloques imagen + texto
                    texts = [b["text"] for b in content if b.get("type") == "text"]
                    for b in content:
                        if b.get("type") == "image":
                            images.append({"type": "image_url", "image_url": {
                                "url": f"data:{b['source']['media_type']};base64,{b['source']['data']}"}})
                    content = " ".join(texts) or "Imagen adjunta en el siguiente mensaje."
                self.messages.append({"role": "tool", "tool_call_id": c["id"],
                                      "content": ("ERROR: " if is_error else "") + str(content)})
            if images and self._imagenes:
                self.messages.append({"role": "user", "content": [
                    {"type": "text", "text": "Esta es la captura que pediste."}, *images]})
            elif images:
                self.messages.append({"role": "user", "content":
                                      "(Este modelo no admite imágenes: no puedes ver la captura. Dilo y busca otra vía.)"})
        return final_text.strip()

    def _sin_imagenes(self) -> None:
        self._imagenes = False
        for m in self.messages:
            if isinstance(m.get("content"), list):
                m["content"] = "(Aquí había una captura, pero este modelo no admite imágenes.)"

    def _call(self) -> tuple[str, list[dict[str, str]]]:
        """Una respuesta del modelo: su texto y las herramientas que pide."""
        for attempt in range(5):
            kwargs: dict[str, Any] = dict(
                model=self.model, stream=True,
                messages=[{"role": "system", "content": self._system()}, *self.messages])
            if self.tools:
                kwargs["tools"] = self.tools
            try:
                return self._stream(kwargs)
            except openai.RateLimitError:
                console.print("[yellow]Límite de peticiones; espero 10s…[/]")
                time.sleep(10)
            except openai.APIConnectionError:
                if attempt >= 2:
                    raise RuntimeError(f"No hay conexión con {self.proveedor}"
                                       + (" (¿está Ollama abierto?)" if "11434" in str(self.client.base_url) else "")
                                       + ".") from None
                console.print("[yellow]Sin conexión; reintento en 3s…[/]")
                time.sleep(3)
            except (openai.BadRequestError, openai.NotFoundError, openai.UnprocessableEntityError) as e:
                msg = str(e).lower()
                if self._imagenes and any(isinstance(m.get("content"), list) for m in self.messages) \
                        and any(w in msg for w in ("image", "vision", "multimodal", "content must be a string")):
                    self._sin_imagenes()
                    continue
                if self.tools and ("tool" in msg or "function" in msg):
                    # Modelo sin herramientas (algunos locales): conversa, pero no puede actuar en el ordenador.
                    console.print(f"[yellow]El modelo {self.model} no admite herramientas: solo podrá conversar.[/]")
                    self.tools = None
                    self.messages = [m for m in self.messages if m["role"] != "tool" and not m.get("tool_calls")]
                    continue
                raise
        raise RuntimeError(f"No se pudo contactar con {self.proveedor} tras varios intentos.")

    def _stream(self, kwargs: dict[str, Any]) -> tuple[str, list[dict[str, str]]]:
        text = ""
        calls: dict[int, dict[str, str]] = {}
        usage = None
        with self.client.chat.completions.create(**kwargs) as stream:
            for chunk in stream:
                if self.stop.is_set():
                    break
                usage = getattr(chunk, "usage", None) or usage
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                if delta is None:
                    continue
                if piece := (delta.content or ""):
                    text += piece
                    if self.on_text:
                        self.on_text(piece)
                    if self.on_sentence_end and piece.rstrip().endswith((".", "!", "?", ":", ";")):
                        self.on_sentence_end()
                for tc in delta.tool_calls or []:
                    c = calls.setdefault(tc.index or 0, {"id": "", "name": "", "arguments": ""})
                    if tc.id:
                        c["id"] = tc.id
                    if tc.function is not None:
                        if tc.function.name:
                            c["name"] = tc.function.name
                        if tc.function.arguments:
                            c["arguments"] += tc.function.arguments
        self._log_usage(usage)
        out = []
        for i in sorted(calls):
            c = calls[i]
            if c["name"]:
                c["id"] = c["id"] or f"call_{i}_{int(time.time() * 1000)}"
                out.append(c)
        return text, out


def modelos(pid: str, clave: str = "", base: str = "") -> list[str]:
    """Los modelos que ofrece ese proveedor (para el desplegable de la ventana de configuración). [] si no se
    pueden listar; nunca lanza."""
    p = backend.PROVEEDORES.get(pid)
    if p is None or p.tipo != "compatible":
        return []
    url = base or backend.base_url(pid)
    if not url:
        return []
    try:
        client = openai.OpenAI(base_url=url, api_key=clave or backend.clave(pid) or "sin-clave",
                               timeout=8.0, max_retries=0)
        ids = sorted(m.id.removeprefix("models/") for m in client.models.list())
    except Exception:
        return []
    if pid == "gemini":
        ids = [m for m in ids if m.startswith("gemini") and not any(
            w in m for w in ("embedding", "tts", "image", "audio", "live", "robotics", "computer-use"))]
    return ids[:300]

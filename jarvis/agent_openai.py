"""Backend alternativo: API de OpenAI (Responses API) con las mismas herramientas."""
from __future__ import annotations

import base64
import datetime as dt
import json
import time
from typing import Any, Callable

import openai
from rich.console import Console

from .agent import STABLE_SYSTEM, _lang_name, _load_memory, os_description
from .config import CONFIG
from .tools import TOOLS, execute_tool

console = Console()

# USD por millón de tokens (entrada, salida). Modelos no listados se registran a coste 0 (desconocido).
PRICES = {
    "gpt-5": (1.25, 10.0), "gpt-5-mini": (0.25, 2.0), "gpt-5-nano": (0.05, 0.40),
    "gpt-5.1": (1.25, 10.0), "gpt-5.2": (1.75, 14.0),
    "gpt-4.1": (2.0, 8.0), "gpt-4.1-mini": (0.40, 1.60), "gpt-4.1-nano": (0.10, 0.40),
    "gpt-4o": (2.5, 10.0), "gpt-4o-mini": (0.15, 0.60),
}


def _openai_tools() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for t in TOOLS:
        if "input_schema" in t:
            out.append({"type": "function", "name": t["name"], "description": t["description"],
                        "parameters": t["input_schema"]})
    out.append({"type": "web_search"})
    return out


class OpenAIJarvis:
    def __init__(self, on_text: Callable[[str], None] | None = None, **_: Any) -> None:
        self.client = openai.OpenAI()
        self.on_text = on_text
        self.total_cost = 0.0
        self.previous_response_id: str | None = None
        self.turns = 0
        self.stop = __import__("threading").Event()  # «para»
        import os, platform
        self.stable_system = STABLE_SYSTEM.format(
            name=CONFIG.name, lang_name=_lang_name(CONFIG.language), osname=os_description(),
            user=CONFIG.user_name or os.environ.get("USER") or os.environ.get("USERNAME", "desconocido"),
            home=os.path.expanduser("~"),
        )
        self.tools = _openai_tools()
        self._reasoning_chain = [CONFIG.reasoning, "low", None]  # se degrada si el modelo rechaza un valor
        self._verbosity = "low"

    def _instructions(self) -> str:
        now = dt.datetime.now().strftime("%A %d de %B de %Y, %H:%M")
        return f"{self.stable_system}\n\n{_load_memory()}\n\nFecha y hora actual: {now}."

    def _log_usage(self, usage: Any) -> None:
        inp = getattr(usage, "input_tokens", 0) or 0
        out = getattr(usage, "output_tokens", 0) or 0
        cached = 0
        details = getattr(usage, "input_tokens_details", None)
        if details is not None:
            cached = getattr(details, "cached_tokens", 0) or 0
        pin, pout = PRICES.get(CONFIG.model, (0.0, 0.0))
        cost = ((inp - cached) * pin + cached * pin * 0.1 + out * pout) / 1e6
        self.total_cost += cost
        with open(CONFIG.log_file, "a") as f:
            f.write(f"{dt.datetime.now().isoformat(timespec='seconds')} model={CONFIG.model} "
                    f"in={inp} cached={cached} out={out} cost=${cost:.5f}\n")

    def reset(self) -> None:
        self.previous_response_id = None
        self.turns = 0

    def interrupt(self) -> None:
        self.stop.set()

    def ask(self, user_text: str) -> str:
        from . import chrome
        chrome.new_request()  # chrome reutiliza su pestaña dentro de una misma petición
        # Cada N turnos empezamos hilo nuevo para que el contexto no crezca sin límite.
        self.turns += 1
        if self.turns > CONFIG.max_history_turns:
            self.reset()
            self.turns = 1
        input_items: list[dict[str, Any]] = [{"role": "user", "content": user_text}]
        final_text = ""
        self.stop.clear()
        for _ in range(12):
            if self.stop.is_set():
                break
            resp = self._call(input_items)
            self.previous_response_id = resp.id
            final_text += "".join(
                c.text for item in resp.output if item.type == "message"
                for c in item.content if getattr(c, "type", "") == "output_text")
            calls = [item for item in resp.output if item.type == "function_call"]
            if not calls:
                break
            input_items = []
            images: list[dict[str, Any]] = []
            for call in calls:
                try:
                    args = json.loads(call.arguments or "{}")
                except json.JSONDecodeError:
                    args = {}
                content, is_error = execute_tool(call.name, args)
                if isinstance(content, list):  # captura de pantalla: bloques imagen + texto
                    texts = [b["text"] for b in content if b.get("type") == "text"]
                    for b in content:
                        if b.get("type") == "image":
                            images.append({"type": "input_image", "detail": "auto",
                                           "image_url": f"data:{b['source']['media_type']};base64,{b['source']['data']}"})
                    content = " ".join(texts) or "Imagen adjunta en el siguiente mensaje."
                input_items.append({"type": "function_call_output", "call_id": call.call_id,
                                    "output": ("ERROR: " if is_error else "") + str(content)})
            if images:
                input_items.append({"role": "user", "content": images + [
                    {"type": "input_text", "text": "Esta es la captura que pediste."}]})
        return final_text.strip()

    def _call(self, input_items: list[dict[str, Any]]) -> Any:
        kwargs: dict[str, Any] = dict(
            model=CONFIG.model, instructions=self._instructions(), input=input_items,
            tools=self.tools, previous_response_id=self.previous_response_id,
            max_output_tokens=CONFIG.max_tokens, stream=True,
        )
        for attempt in range(4):
            if CONFIG.model.startswith(("gpt-5", "o")):
                effort = self._reasoning_chain[0]
                if effort:
                    kwargs["reasoning"] = {"effort": effort}
                else:
                    kwargs.pop("reasoning", None)
                if self._verbosity:
                    kwargs["text"] = {"verbosity": self._verbosity}
                else:
                    kwargs.pop("text", None)
            try:
                final = None
                with self.client.responses.stream(**{k: v for k, v in kwargs.items() if k != "stream"}) as stream:
                    for event in stream:
                        if event.type == "response.output_text.delta" and self.on_text:
                            self.on_text(event.delta)
                    final = stream.get_final_response()
                if final.usage:
                    self._log_usage(final.usage)
                return final
            except openai.RateLimitError:
                console.print("[yellow]Límite de peticiones; espero 10s…[/]")
                time.sleep(10)
            except openai.APIConnectionError:
                console.print("[yellow]Sin conexión; reintento en 3s…[/]")
                time.sleep(3)
            except openai.BadRequestError as e:
                msg = str(e).lower()
                if "reasoning" in msg and len(self._reasoning_chain) > 1:
                    console.print(f"[dim]El modelo no admite reasoning={self._reasoning_chain[0]!r}; pruebo otro.[/]")
                    self._reasoning_chain.pop(0)
                    continue
                if "verbosity" in msg and self._verbosity:
                    self._verbosity = None
                    continue
                # Si el hilo anterior ya no sirve (p. ej. expiró), empezamos de cero una vez.
                if self.previous_response_id and attempt == 0:
                    self.previous_response_id = None
                    kwargs["previous_response_id"] = None
                    continue
                raise
        raise RuntimeError("No se pudo contactar con la API de OpenAI tras varios intentos.")

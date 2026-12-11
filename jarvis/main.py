"""Punto de entrada: modos texto, pulsar-para-hablar y manos libres (palabra de activación)."""
from __future__ import annotations

import argparse
import re
import sys
import threading
import time

from rich.console import Console
from rich.panel import Panel

from . import idiomas, tools
from .backend import make_agent, missing_key_message, model_label
from .config import CONFIG, PROJECT_DIR
from .voice import Listener, SentenceStreamer, Speaker, wake_match, wake_sound, looks_like_command

console = Console()

HELP = """[bold]Comandos:[/]
  /voz        modo manos libres (di "{wake}" y tu petición)
  /pulsar     modo pulsar Enter para hablar
  /texto      modo solo teclado
  /callar     deja de hablar ahora mismo
  /nueva      olvida la conversación actual (no la memoria)
  /memoria    muestra la memoria a largo plazo
  /coste      coste aproximado de esta sesión
  /salir      cerrar
"""


def banner(mode: str) -> None:
    console.print(Panel.fit(
        f"[bold cyan]{CONFIG.name}[/] · modelo [green]{model_label()}[/] · esfuerzo {CONFIG.effort}\n"
        f"modo: [yellow]{mode}[/] · voz: {CONFIG.voice if CONFIG.speak else 'silenciada'}\n"
        f"[dim]escribe /ayuda para ver comandos[/]",
        title="🟢 en línea", border_style="cyan"))


def main() -> None:
    ap = argparse.ArgumentParser(description="Jarvis local con Claude")
    ap.add_argument("--modo", choices=["texto", "pulsar", "voz"], default="pulsar")
    ap.add_argument("--sin-voz", action="store_true", help="no leer las respuestas en voz alta")
    ap.add_argument("pregunta", nargs="*", help="una sola pregunta y salir")
    args = ap.parse_args()
    if args.sin_voz:
        CONFIG.speak = False

    msg = missing_key_message(PROJECT_DIR / ".env")
    if msg:
        console.print(Panel(msg + "\nÁbrela con: jarvis-config", title="[red]Configuración pendiente[/]",
                            border_style="red"))
        sys.exit(1)

    speaker = Speaker()
    streamer = SentenceStreamer(speaker)
    shown = idiomas.TagStripper()  # en pantalla sin las marcas de idioma (<en>…</en>), que son para la voz

    def on_text(piece: str) -> None:
        console.print(shown.feed(piece), end="", style="cyan", highlight=False, markup=False)
        streamer.feed(piece)

    jarvis = make_agent(on_text=on_text)

    # Las confirmaciones de herramientas también se hablan.
    def confirm(prompt: str) -> bool:
        speaker.say("Necesito tu confirmación.")
        return tools._ask_default(prompt)  # noqa: SLF001
    tools.set_confirm(confirm)

    def run_turn(text: str) -> None:
        console.print(f"\n[bold]Tú:[/] {text}")
        console.print(f"[bold cyan]{CONFIG.name}:[/] ", end="")
        try:
            jarvis.ask(text)
        except Exception as e:  # noqa: BLE001
            console.print(f"\n[red]Error: {e}[/]")
            speaker.say("Ha habido un error hablando con la API.")
        finally:
            streamer.flush()
            console.print(shown.flush(), style="cyan", highlight=False, markup=False)

    if CONFIG.telegram_token and CONFIG.telegram_chat_id and not args.pregunta:
        from .telegram_bot import TelegramBridge
        TelegramBridge(make_agent).start()
    if sys.platform == "darwin" and not args.pregunta:
        from .puente_iphone import PuenteIPhone
        PuenteIPhone(make_agent).start()  # solo si el iPhone está enlazado

    if args.pregunta:
        run_turn(" ".join(args.pregunta))
        speaker.wait()
        return

    mode = args.modo
    listener: Listener | None = None
    if mode != "texto":
        try:
            listener = Listener()
        except Exception as e:  # noqa: BLE001
            console.print(f"[red]No se pudo iniciar el micrófono ({e}); paso a modo texto.[/]")
            mode = "texto"
    banner(mode)
    speaker.say(f"Hola, soy {CONFIG.name}. ¿En qué te ayudo?")

    last_interaction = 0.0

    def handle_command(cmd: str) -> str | None:
        nonlocal mode
        c = cmd.strip().lower()
        if c in ("/salir", "/exit", "/quit"):
            speaker.say("Hasta luego.")
            speaker.wait(5)
            sys.exit(0)
        if c == "/ayuda":
            console.print(HELP.format(wake=CONFIG.wake_word))
        elif c == "/callar":
            speaker.stop()
        elif c == "/nueva":
            jarvis.reset()
            console.print("[dim]Conversación reiniciada.[/]")
        elif c == "/memoria":
            console.print(CONFIG.memory_file.read_text() if CONFIG.memory_file.exists() else "(vacía)")
        elif c == "/coste":
            console.print(f"Coste aproximado de la sesión: ${jarvis.total_cost:.4f}")
        elif c in ("/voz", "/pulsar", "/texto"):
            if c != "/texto" and listener is None:
                console.print("[red]El micrófono no está disponible.[/]")
            else:
                mode = c[1:]
                console.print(f"[dim]Modo {mode}.[/]")
        else:
            return "unknown"
        return None

    while True:
        try:
            if mode == "texto":
                text = console.input("[bold]Tú › [/]").strip()
                if not text:
                    continue
                if text.startswith("/") and handle_command(text) is None:
                    continue
                speaker.stop()
                run_turn(text)

            elif mode == "pulsar":
                text = console.input("[dim]Enter para hablar (o escribe) › [/]").strip()
                if text.startswith("/") and handle_command(text) is None:
                    continue
                speaker.stop()
                if not text:
                    console.print("[green]● Escuchando…[/]")
                    text = listener.listen()  # type: ignore[union-attr]
                    if not text:
                        console.print("[dim]No he oído nada.[/]")
                        continue
                run_turn(text)

            else:  # voz / manos libres
                # Mientras habla Jarvis no escuchamos (evita que se oiga a sí mismo).
                speaker.wait()
                in_window = time.time() - last_interaction < CONFIG.follow_up_seconds
                console.print(f"[dim]{'● Te escucho…' if in_window else f'○ Esperando «{CONFIG.wake_word}»…'}[/]", end="\r")
                text = listener.listen(wait_for_speech=5)  # type: ignore[union-attr]
                if not text:
                    continue
                has_wake, rest = wake_match(text)
                if not has_wake and not in_window:
                    if CONFIG.accept_commands and looks_like_command(text):
                        wake_sound()
                    else:
                        console.print(f"[dim](ignorado: {text})[/]")
                        continue
                if has_wake:
                    wake_sound()
                    text = rest
                if not text:
                    speaker.say("Dime.")
                    last_interaction = time.time()
                    continue
                if text.lower().rstrip(".!") in ("para", "cállate", "silencio", "basta"):
                    speaker.stop()
                    continue
                run_turn(text)
                last_interaction = time.time()

        except KeyboardInterrupt:
            speaker.stop()
            console.print("\n[dim]Interrumpido. /salir para cerrar.[/]")
            if mode == "voz":
                mode = "pulsar"
        except EOFError:
            sys.exit(0)


if __name__ == "__main__":
    main()

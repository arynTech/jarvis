"""«abre X» / «cierra X» sin Claude: las apps del menú Inicio, cómo entiende Jarvis las frases y, con --abrir, abrir
y cerrar el Bloc de notas de verdad.

    runtime\\python.exe pruebas\\probar_apps.py           solo mirar (no abre nada)
    runtime\\python.exe pruebas\\probar_apps.py --abrir   además abre y cierra el Bloc de notas
"""
from __future__ import annotations

import sys
import time

sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
from jarvis import tools  # noqa: E402

fallos: list[str] = []


def ver(nombre: str, ok: bool, detalle: str = "") -> None:
    print(f"{'OK   ' if ok else 'FALLO'} {nombre}{f'  ({detalle})' if detalle else ''}")
    if not ok:
        fallos.append(nombre)


t = time.time()
apps = tools.refresh_windows_apps()  # lo mismo que hace Jarvis al arrancar (Get-StartApps)
ver("Get-StartApps", bool(apps), f"{len(apps)} apps en {time.time() - t:.1f} s")
print("·     algunas:", ", ".join(sorted(apps)[:25]), "…")

t = time.time()
for frase in ("abre chrome", "abre la calculadora", "abre el bloc de notas", "abre ajustes", "abre el explorador",
              "abre whatsapp", "abre spotify", "cierra chrome", "cierra la calculadora",
              "abre el documento de la uni", "qué tiempo hace"):
    print(f"·     «{frase}» → {tools.parse_app_command(frase)}")
print(f"·     (11 frases en {(time.time() - t) * 1000:.0f} ms)")
ver("«abre chrome» va sin Claude", (tools.parse_app_command("abre chrome") or ("", ""))[0] == "abrir")
ver("«qué tiempo hace» no es abrir una app", tools.parse_app_command("qué tiempo hace") is None)

if "--abrir" in sys.argv:
    cmd = tools.parse_app_command("abre el bloc de notas")
    ver("«abre el bloc de notas» se entiende", cmd is not None, str(cmd))
    if cmd:
        app = cmd[1]
        t = time.time()
        print("·    ", tools.quick_app("abrir", app), f"({time.time() - t:.2f} s)")
        time.sleep(3)
        t = time.time()
        out = tools.quick_app("cerrar", app)
        ver("cerrar el Bloc de notas", not out.startswith("Error"), f"{out} ({time.time() - t:.2f} s)")
        time.sleep(1.5)
        out = tools.quick_app("cerrar", app)
        ver("ya no queda ninguna ventana", out.startswith("Error"), out)

print()
print("Todo bien." if not fallos else f"{len(fallos)} fallos: {', '.join(fallos)}")
sys.exit(1 if fallos else 0)

"""Ratón, teclado y atajo global en Windows (winput.py, winhotkey.py), sin Claude.

    <py> pruebas\\probar_entrada.py            solo mirar (no mueve ni pulsa nada)
    <py> pruebas\\probar_entrada.py --notas    abre el Bloc de notas, escribe en él con type_text/press_keys,
                                               lo lee del portapapeles y lo cierra SIN guardar
    <py> pruebas\\probar_entrada.py --atajo    durante 20 s dice qué hace el atajo (mantén Ctrl + Alt izquierdo,
                                               tócalo, pulsa Esc)

<py> es runtime\\python.exe (portable) o .venv\\Scripts\\python.exe (código).
"""
from __future__ import annotations

import ctypes
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
from jarvis import winhotkey, winput  # noqa: E402

fallos: list[str] = []


def ver(nombre: str, ok: bool, detalle: str = "") -> None:
    print(f"{'OK   ' if ok else 'FALLO'} {nombre}{f'  ({detalle})' if detalle else ''}")
    if not ok:
        fallos.append(nombre)


winput.ensure_dpi_aware()
ver("estructura INPUT de 64 bits", ctypes.sizeof(winput.INPUT) == 40, f"{ctypes.sizeof(winput.INPUT)} bytes")
x, y, w, h = winput.virtual_screen()
ver("pantallas", w > 0 and h > 0, f"origen ({x}, {y}), {w}×{h} píxeles físicos")
try:
    from PIL import ImageGrab
    img = ImageGrab.grab(all_screens=True)
    ver("la captura mide lo mismo que las pantallas", img.size == (w, h), f"captura {img.size[0]}×{img.size[1]}")
except Exception as e:  # noqa: BLE001
    ver("captura", False, str(e))
for tecla in ("a", "Enter", "F5", "+", "@", "ñ"):
    try:
        print(f"·     tecla «{tecla}» → {winput._vk_for(tecla)}")
    except ValueError as e:
        print(f"·     tecla «{tecla}»: {e}")
ver("atajo por defecto", winhotkey.describe("ctrl+option") == "Ctrl + Alt izquierdo", winhotkey.describe("ctrl+option"))
print("·     delante ahora:", winput.foreground())

if "--notas" in sys.argv:
    import subprocess
    p = subprocess.Popen(["notepad.exe"])
    time.sleep(2.5)
    titulo, _ = winput.foreground()
    ver("el Bloc de notas está delante", bool(titulo), titulo)
    texto = "Hola, señor Jarvis: ¿qué tal? 12 € @ #ñandú 🎵"
    winput.type_text(texto)
    winput.press("ctrl+a")
    winput.press("ctrl+c")
    time.sleep(0.5)
    leido = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Clipboard"], capture_output=True,
                           text=True, encoding="utf-8").stdout.strip()
    ver("type_text escribe tildes, ñ, € y emojis", leido == texto, repr(leido))
    winput.press("ctrl+z")
    p.kill()  # sin guardar: nada de «¿Quieres guardar?»

if "--atajo" in sys.argv:
    print("·     20 s: mantén Ctrl + Alt izquierdo, tócalo o pulsa Esc…")
    hk = winhotkey.ChordHotkey("ctrl+option", on_tap=lambda: print("      → toque"),
                               on_hold_start=lambda: print("      → empieza a grabar"),
                               on_hold_end=lambda: print("      → suelta: envía"),
                               on_hold_cancel=lambda: print("      → cancelado (otra tecla)"))
    hk.on_escape = lambda: print("      → Esc")
    hk.start()
    time.sleep(20)
    hk.stop()

print()
print("Todo bien." if not fallos else f"{len(fallos)} fallos: {', '.join(fallos)}")
sys.exit(1 if fallos else 0)

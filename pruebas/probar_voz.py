"""La voz de Jarvis: qué voz usaría y, con --hablar, dice una frase por los altavoces.

    runtime\\python.exe pruebas\\probar_voz.py            solo mirar
    runtime\\python.exe pruebas\\probar_voz.py --hablar   dice una frase (gasta un poco de ElevenLabs)

Nunca enseña la clave de ElevenLabs.
"""
from __future__ import annotations

import sys
import time

sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
from jarvis import voice  # noqa: E402
from jarvis.config import CONFIG  # noqa: E402

print(f"·     voz configurada: {CONFIG.tts} (voz {CONFIG.elevenlabs_voice if CONFIG.tts == 'elevenlabs' else '-'})")
eleven = voice._elevenlabs_available()
print(f"{'OK   ' if eleven else 'AVISO'} ElevenLabs {'disponible' if eleven else 'no disponible: hablará la voz de Windows'}")

if "--hablar" in sys.argv:
    s = voice.Speaker()
    t = time.time()
    s.say("Hola, soy Jarvis. Esto es una prueba de voz.")
    s.wait(60)
    print(f"·     dicho en {time.time() - t:.1f} s (desde pedirlo hasta acabar de hablar)")

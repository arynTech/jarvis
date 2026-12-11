"""La isla y el señalador de Windows (winoverlay.py), sin Claude.

    <py> pruebas\\probar_capas.py          dibuja cada estado en PNG (en %TEMP%\\jarvis-capas) y dice dónde
    <py> pruebas\\probar_capas.py --ver    además las enseña de verdad unos segundos: isla escuchando, pensando,
                                          hablando, un punto con etiqueta y un recuadro (pasa el ratón por la isla:
                                          sale la X)
    <py> pruebas\\probar_capas.py --caras  las caras de los agentes con un equipo de mentira, unos 20 s: pasa el
                                          ratón por una cara (sale su ficha) y haz clic dos veces para pararla

<py> es runtime\\python.exe (portable) o .venv\\Scripts\\python.exe (código).
"""
from __future__ import annotations

import math
import sys
import tempfile
import time
from collections import deque
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
from jarvis import winoverlay as w  # noqa: E402

out = Path(tempfile.gettempdir()) / "jarvis-capas"
out.mkdir(exist_ok=True)
lv = deque([abs(math.sin(i / 2.5)) * 0.8 for i in range(w.BARS)], w.BARS)
estados = {
    "escuchando": {"mode": "listening", "label": "Te escucho", "color": w.CYAN, "levels": lv},
    "herramienta": {"mode": "thinking", "label": "Buscando en internet…", "color": w.VIOLET},
    "hablando": {"mode": "speaking", "label": "", "color": w.ORANGE, "synthetic": True},
    "error": {"mode": "error", "label": "No tengo micrófono", "color": w.RED},
    "raton-encima": {"mode": "thinking", "label": "Pensando…", "color": w.CYAN, "hover": True, "hover_x": True},
}
for nombre, st in estados.items():
    w.render_island(st, 1.5, 1.0).save(out / f"isla-{nombre}.png")
for nombre, mk in {"punto": {"kind": "point", "x": 200, "y": 120, "label": "Este botón", "angle": 0.8},
                   "recuadro": {"kind": "box", "x": 150, "y": 100, "w": 260, "h": 70, "label": "Aquí"}}.items():
    w.render_pointer(mk, 1.5)[0].save(out / f"senalador-{nombre}.png")
ahora = time.time() * 1000
_A = [{"num": 2, "nombre": "Explorador", "color": "#A78BFA", "estado": "trabajando", "titulo": "Vuelos a Roma",
       "pensamiento": "Entro en Skyscanner para comparar precios", "inicio": ahora - 83000, "fin": 0},
      {"num": 3, "nombre": "Programador", "color": "#FB923C", "estado": "en_pausa", "titulo": "Hoteles",
       "pensamiento": "Espero mi turno: otro está usando la pantalla", "inicio": ahora - 40000, "fin": 0},
      {"num": 4, "nombre": "Cartero", "color": "#34D399", "estado": "terminado", "titulo": "Resumen",
       "resultado": "Te he dejado el resumen en Documentos.", "inicio": ahora - 60000, "fin": ahora - 1000}]
caras = {
    "caras": {"mode": "agents", "faces": _A},
    "caras-raton-encima": {"mode": "agents", "faces": _A, "hover_num": 2},
    "caras-escuchando": {"mode": "agents", "faces": _A[:2], "mic": True, "levels": list(lv)},
    "caras-aviso": {"mode": "agents", "faces": _A[2:], "notice": _A[2]},
}
for nombre, st in caras.items():
    w.render_agents(st, 1.5, 1.0).save(out / f"isla-{nombre}.png")
print(f"OK    dibujos en {out}")

if "--ver" in sys.argv:
    ov = w.Overlays()
    print("OK    capas creadas" if ov._ready.is_set() else "FALLO capas")
    ov.island_call("listen")
    for i in range(40):
        ov.island_call("level", 0.03 + 0.03 * math.sin(i / 3))
        time.sleep(0.05)
    ov.island_call("tool", "Buscando en internet…")
    time.sleep(2)
    ov.island_call("answer")
    ov.island_call("speaking", True, False)
    time.sleep(2)
    ov.annotate("point", {"x": 400, "y": 300, "label": "Aquí"})
    time.sleep(2.5)
    ov.annotate("box", {"x": 300, "y": 400, "w": 300, "h": 80, "label": "Este recuadro"})
    time.sleep(2.5)
    ov.annotate("clear", {})
    ov.island_call("finish", 500)
    time.sleep(1.5)
    ov.close()
    print("OK    fin (¿se han visto la isla arriba, el avión con «Aquí» y el recuadro?)")

if "--caras" in sys.argv:
    from types import SimpleNamespace

    class _Trabajador:
        def __init__(self, num: int) -> None:
            self.num = num

        def cancelar(self) -> str:
            print(f"OK    clic doble: parado el {self.num}")
            vista[:] = [a for a in vista if a["num"] != self.num]
            equipo.cambio()
            return "ok"

    vista: list = []
    equipo = SimpleNamespace(on_cambio=[], principal=None, estado=lambda: list(vista),
                             trabajador=lambda n: _Trabajador(n))
    equipo.cambio = lambda: [f(list(vista)) for f in equipo.on_cambio]
    ov = w.Overlays()
    ov.attach_equipo(equipo)
    ov.island_call("pending", True)
    time.sleep(1.5)
    ov.island_call("think")
    ov.island_call("tool", "Buscando en internet…")
    vista[:] = [dict(a, inicio=time.time() * 1000) for a in _A[:2]]
    ov.island_call("pending", False)
    equipo.cambio()
    print("      caras en la isla: pasa el ratón por una (sale su ficha) y haz clic dos veces para pararla")
    time.sleep(12)
    ov.island_call("jarvisDone", "Se lo he pasado al Explorador")
    vista[:] = [dict(a, estado="terminado", resultado="Hecho.", fin=time.time() * 1000) for a in vista]
    equipo.cambio()
    time.sleep(3)
    vista[:] = []
    equipo.cambio()
    time.sleep(1.5)
    ov.close()
    print("OK    fin (¿se han visto las caras, la ficha al pasar el ratón y el aviso de «ha terminado»?)")

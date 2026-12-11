"""Memoria de los atajos: lo que Jarvis hace al momento sin pasar por Claude (poner música, abrir o cerrar apps…). Claude no los veía pasar, así que «pero la original» o «escríbele que ya voy» justo después le llegaban
sin saber de qué iban. Cada atajo se apunta en el agente que los ve (el de la ventana y la voz) y su siguiente
petición a Claude, o al jefe del equipo, lleva lo que se hizo desde la última. Solo es texto: no cuesta tiempo."""
from __future__ import annotations

import re
import time
from typing import Any

MAX_EDAD = 30 * 60  # lo de hace más de media hora ya no es «lo de antes»
MAX_ATAJOS = 6
FIN = "(Fin de los recuerdos)\n"  # = recuerdos.CONTEXT_END: clean_prompt lo quita de títulos e historial

CABECERA = ("(Atajos de hace un momento: esto lo hizo Jarvis al instante, sin pasar por ti, y aún no lo sabías. Si "
            "lo que dice ahora es corto o no se entiende solo («pero la original», «la otra», «súbele», «escríbele "
            "que ya voy»), va de lo último de aquí: sigue desde ahí sin preguntarle de qué habla. Si pide «la "
            "original» de una canción, es la del artista que la sacó primero (no una versión): ponla con play_music "
            "y en `query` «Título - Artista original»; si no estás seguro de quién es, búscalo antes (no adivines).)\n")


def _limpio(texto: str) -> str:
    """Sin las marcas de idioma de la voz («<en>Rain Song</en>») ni saltos de línea."""
    return re.sub(r"\s+", " ", re.sub(r"</?[a-z]{2}>", "", texto)).strip()


def apuntar(agente: Any, pedido: str, resultado: str) -> None:
    """Un atajo acaba de hacer algo: que la próxima petición a Claude lo sepa."""
    if agente is None:
        return
    lista = getattr(agente, "atajos", None)
    if lista is None:
        try:
            agente.atajos = lista = []
        except AttributeError:
            return
    lista.append((time.time(), _limpio(pedido)[:200], _limpio(resultado)[:300]))
    del lista[:-MAX_ATAJOS]


def contexto(agente: Any, consumir: bool = True) -> str:
    """Los atajos desde la última petición, listos para ir delante de la siguiente ('' si no hay).
    consumir=False: también los llevará la próxima (el jefe solo reparte; si te lo devuelve, Jarvis los necesita)."""
    lista = getattr(agente, "atajos", None) or []
    ahora = time.time()
    vivos = [a for a in lista if ahora - a[0] < MAX_EDAD]
    if consumir and lista:
        lista.clear()
    if not vivos:
        return ""
    lineas = "".join(f"- {time.strftime('%H:%M', time.localtime(t))} dijo «{p}» → {r}\n" for t, p, r in vivos)
    return CABECERA + lineas + FIN

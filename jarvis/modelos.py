"""Qué modelo de Claude usa Jarvis.

Por defecto, siempre el de JARVIS_CC_MODEL (Sonnet 5.5). Solo cambia si se lo pides:
- para una petición: «hazlo con Opus», «usa el modelo Opus 5.5 para esto» (la siguiente vuelve al de siempre);
- de ahora en adelante: «a partir de ahora usa Opus» (queda guardado en ~/.jarvis/modelo.json hasta que pidas volver);
- para una tarea programada: se guarda con la tarea y cada vez que toca se hace con ese modelo.
"""
from __future__ import annotations

import json
import re

from .config import CONFIG, DATA_DIR

FILE = DATA_DIR / "modelo.json"

# Familia → id del modelo (lo último de cada una)
MODELS = {"opus": "claude-opus-5-5", "sonnet": "claude-sonnet-5-5", "haiku": "claude-haiku-5-5",
          "fable": "claude-fable-5-2"}
_NAMES = {"claude-opus-5-5": "Opus 5.5", "claude-sonnet-5-5": "Sonnet 5.5", "claude-haiku-5-5": "Haiku 5.5",
          "claude-fable-5-2": "Fable 5.2"}
# Cómo pueden llegar del micrófono («sonet», «jaiku», «feibol»…)
_FAMILY = {"opus": r"h?[oó]pus", "sonnet": r"s[oó]n+[eé]t+e?|soneto", "haiku": r"[hj]ai?k[uú]",
           "fable": r"f[aeé]i?b(?:le|el|ol)"}
_FAMILY_ALT = "|".join(f"(?P<{k}>{v})" for k, v in _FAMILY.items())
_ID = re.compile(r"^claude-[a-z]+-[\d-]+$")
# Lo pide en la petición: «usa/utiliza/con/cambia a/pásate a… (el modelo) (Claude) Opus (5.5)»
_ASKED = re.compile(
    r"\b(?:usa\w*|utiliza\w*|con|cambia(?:te)?\s+a|p[aá]sate\s+a|ponte|emplea\w*|modelo)\s+"
    r"(?:[\wáéíóúñ]+\s+){0,4}?(?:claude\s+)?(?:" + _FAMILY_ALT + r")\b", re.I)
# Tarea programada con su modelo (avisos.task_prompt)
_TASK = re.compile(r"\(Tarea programada con el modelo ([\w.-]+):")


def resolver(nombre: str) -> str | None:
    """«opus», «Opus 5.5», «claude-opus-5-5», «sonet»… → id del modelo. None si no es ninguno."""
    n = (nombre or "").strip().lower()
    if not n:
        return None
    if _ID.match(n):
        return n
    if n in MODELS:
        return MODELS[n]
    m = re.search(_FAMILY_ALT, n, re.I)
    return MODELS[m.lastgroup] if m and m.lastgroup else None


def nombre(model: str) -> str:
    return _NAMES.get(model) or _NAMES.get(resolver(model) or "", model)


def base() -> str:
    """El de siempre (JARVIS_CC_MODEL: Sonnet 5.5)."""
    return CONFIG.cc_model


def guardado() -> str | None:
    """El que pediste «de ahora en adelante», si lo pediste."""
    try:
        return json.loads(FILE.read_text(encoding="utf-8")).get("modelo") or None
    except (OSError, ValueError):
        return None


def por_defecto() -> str:
    """El que usa cuando no pides otro: el guardado o, si no hay, Sonnet 5.5."""
    return guardado() or base()


def guardar(model: str | None) -> None:
    """Fija el modelo de ahora en adelante (None, o el de siempre, = volver a Sonnet)."""
    if not model or model == resolver(base()) or model == base():
        FILE.unlink(missing_ok=True)
        return
    FILE.write_text(json.dumps({"modelo": model}), encoding="utf-8")


def pedido(user_text: str) -> str | None:
    """El modelo que pide esta petición: el de su tarea programada o el que dice («hazlo con Opus»)."""
    if m := _TASK.search(user_text):
        return resolver(m.group(1))
    found = None
    for m in _ASKED.finditer(user_text):  # «no uses Opus, usa Sonnet»: manda el último
        found = MODELS[m.lastgroup] if m.lastgroup else found
    return found

"""Idiomas dentro de lo que dice Jarvis.

La voz lee en español, pero los nombres en otro idioma (una canción en inglés, un título en francés…) se
marcan con etiquetas: «Suena <en>Bohemian Rhapsody</en>, de <en>Queen</en>». Claude las pone en sus respuestas;
lo que no pasa por Claude (la música rápida, los avisos del calendario) se marca con `tag()`, que adivina el
idioma de un nombre suelto. La voz local pronuncia cada trozo con su idioma y la pantalla, Telegram y la
terminal las quitan con `strip_tags()`.
"""
from __future__ import annotations

import re
import threading

# Código de la etiqueta → idioma de espeak (lo que usan Kokoro y Piper para pronunciar)
ESPEAK = {"es": "es", "en": "en-us", "eu": "eu", "fr": "fr-fr", "it": "it", "pt": "pt-br", "de": "de",
          "ca": "ca", "nl": "nl", "la": "la"}
TAG = re.compile(r"<(/?)(" + "|".join(ESPEAK) + r")>", re.I)
_PARTIAL = re.compile(r"</?[a-z]{0,2}$", re.I)  # «<e» o «</» al final de un trozo en streaming


def strip_tags(text: str) -> str:
    return TAG.sub("", text)


def segments(text: str) -> list[tuple[str | None, str]]:
    """Trozos (idioma, texto); None = el idioma normal de la voz. Una etiqueta sin cerrar llega al final."""
    out: list[tuple[str | None, str]] = []
    pos, cur = 0, None
    for m in TAG.finditer(text):
        if m.start() > pos:
            out.append((cur, text[pos:m.start()]))
        cur = None if m.group(1) else m.group(2).lower()
        pos = m.end()
    if pos < len(text):
        out.append((cur, text[pos:]))
    return out


def join(parts: list[tuple[str | None, str]]) -> str:
    return "".join(f"<{lang}>{s}</{lang}>" if lang and s.strip() else s for lang, s in parts)


def is_open(text: str) -> bool:
    """¿Queda una etiqueta abierta al final? (entonces no se corta ahí la frase)"""
    last = None
    for last in TAG.finditer(text):
        pass
    return bool(last and not last.group(1))


def balance(chunks: list[str]) -> list[str]:
    """Al partir un texto en trozos, cierra la etiqueta que quede abierta y la reabre en el siguiente."""
    out, open_ = [], None
    for c in chunks:
        if open_:
            c = f"<{open_}>{c}"
        for m in TAG.finditer(c):
            open_ = None if m.group(1) else m.group(2).lower()
        if open_:
            c += f"</{open_}>"
        out.append(c)
    return out


class TagStripper:
    """Quita las etiquetas de un texto que llega a trozos (una etiqueta puede venir partida en dos)."""

    def __init__(self) -> None:
        self.held = ""

    def feed(self, piece: str) -> str:
        text = strip_tags(self.held + piece)
        m = _PARTIAL.search(text)
        self.held = text[m.start():] if m else ""
        return text[:m.start()] if m else text

    def flush(self) -> str:
        held, self.held = self.held, ""
        return held


# ------------------------------------------------------------------ adivinar el idioma de un nombre
_detector = None
_detector_lock = threading.Lock()


def _get_detector():
    """Lingua solo con unos pocos idiomas (JARVIS_DETECT_LANGS; por defecto español e inglés): con más confunde
    títulos en español («La Bamba» → francés, «Dákiti» → portugués). Si no está instalado, no se adivina nada."""
    global _detector
    with _detector_lock:
        if _detector is None:
            try:
                import os
                from lingua import IsoCode639_1, Language, LanguageDetectorBuilder
                codes = {"es", "en"} | {c.strip().lower() for c in os.environ.get("JARVIS_DETECT_LANGS", "").split(",")
                                        if c.strip().lower() in ESPEAK}
                langs = [Language.from_iso_code_639_1(getattr(IsoCode639_1, c.upper())) for c in sorted(codes)]
                _detector = LanguageDetectorBuilder.from_languages(*langs).build()
            except Exception:  # noqa: BLE001
                _detector = False
        return _detector or None


def detect(name: str) -> str | None:
    """Idioma de un nombre suelto ("en"…), o None si parece español o no está claro.

    Conservador: ante la duda se queda en español (como antes), porque leer en inglés una palabra
    española suena mucho peor que al revés.
    """
    name = re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", name).strip()  # sin «(Remastered 2011)» ni «[Live]»
    if not name or not re.search(r"[^\W\d_]", name):
        return None
    detector = _get_detector()
    if detector is None:
        return None
    try:
        conf = {c.language.iso_code_639_1.name.lower(): c.value
                for c in detector.compute_language_confidence_values(name)}
    except Exception:  # noqa: BLE001
        return None
    top = max(conf, key=conf.get)
    if top != "es" and conf[top] >= 0.55 and conf[top] - conf.get("es", 0.0) >= 0.3:
        return top
    return None


def tag(name: str) -> str:
    """El nombre con su etiqueta de idioma si no es español: «<en>Thunderstruck</en>»."""
    if not name or TAG.search(name):
        return name
    lang = detect(name)
    return f"<{lang}>{name}</{lang}>" if lang else name


_QUOTED = re.compile(r"«([^«»]{2,80})»|“([^“”]{2,80})”|\"([^\"]{2,80})\"")


def tag_quoted(text: str) -> str:
    """Red de seguridad: los nombres entre comillas sin etiquetar («Txoriak txori») se marcan solos."""
    def fix(m: re.Match) -> str:
        inner = next(g for g in m.groups() if g is not None)
        tagged = tag(inner)
        return m.group(0) if tagged == inner else m.group(0).replace(inner, tagged, 1)
    return join([(lang, s if lang else _QUOTED.sub(fix, s)) for lang, s in segments(text)])

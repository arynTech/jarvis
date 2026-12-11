"""Capas flotantes en Windows: la isla de arriba y el señalador (el avión de papel, puntos y recuadros).

Lo mismo que overlay.py en el Mac y con la misma interfaz (Overlays: island_call, annotate, synthetic_mouse…), pero
sin WebView: en Windows pywebview no hace ventanas transparentes de verdad (WebView2 en una ventana «layered» sale en
negro). Aquí son ventanas «layered» de user32 pintadas con Pillow píxel a píxel (UpdateLayeredWindow): transparentes,
encima de todo, sin barra de tareas, sin quitar el foco y fuera de las capturas (WDA_EXCLUDEFROMCAPTURE). Lo
transparente deja pasar los clics; el señalador los deja pasar siempre, y la isla solo se queda con los de su X.

Todo lo de las ventanas va en un hilo propio con su bucle de mensajes; los demás hilos le dejan órdenes en una cola.
El dibujo (render_island, render_pointer) es Pillow puro: se puede probar en el Mac (pruebas\\probar_capas.py).
"""
from __future__ import annotations

import contextlib
import ctypes
import functools
import math
import queue
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageDraw, ImageFilter, ImageFont

_PRUEBAS = Path.home() / ".jarvis" / "pruebas"  # modo pruebas: las capas sí salen en las capturas
CYAN, VIOLET, ORANGE, RED, GREEN, GREY = "#5de4ff", "#a78bfa", "#ffb057", "#ff6b6b", "#4ade80", "#8e8e93"
PILL_BG = (9, 9, 11, 255)
# El borde claro de la isla. En el Mac se funde con la muesca; aquí cae sobre la barra de pestañas de Chrome o de
# cualquier ventana maximizada, que suele ser oscura, y sin borde no se distinguía
EDGE = (255, 255, 255, 70)
BARS = 24
ISLAND_W, ISLAND_H = 640, 64  # la ventana de la isla (lógicos); la pastilla va centrada dentro
MARKS_IDLE_CLEAR = 45.0

# Qué enseña la isla mientras Jarvis usa cada herramienta (las de overlay.py, que en Windows no se puede importar)
TOOL_LABELS = {
    "take_screenshot": "Mirando tu pantalla…", "run_applescript": "Controlando el PC…",
    "run_shell": "Ejecutando un comando…", "open": "Abriendo…", "read_file": "Leyendo el archivo…",
    "write_file": "Escribiendo el archivo…", "remember": "Apuntándolo…", "forget": "Olvidándolo…",
    "recordar": "Recordando…", "clipboard": "Usando el portapapeles…", "add_reminder": "Creando el recordatorio…",
    "play_music": "Poniendo música…", "music_control": "Ajustando la música…",
    "add_to_playlist": "Añadiendo a la playlist…", "click": "Haciendo clic…", "type_text": "Escribiendo…",
    "press_keys": "Pulsando teclas…", "choose_files": "Eligiendo los archivos…",
    "movil": "Avisando a tu móvil…",
    "scroll": "Desplazando la vista…", "chrome": "Usando Chrome…", "descargar_video": "Bajando el vídeo…",
    "proyecto": "Mirando el proyecto…", "WebSearch": "Buscando en internet…", "WebFetch": "Leyendo la web…",
    "ToolSearch": "Preparando herramientas…", "schedule_message": "Programando el aviso…",
    "schedule_task": "Programando la tarea…", "list_scheduled": "Mirando lo programado…",
    "modelo": "Cambiando de modelo…", "cancel_scheduled": "Cancelándolo…",
}
QUIET_TOOLS = {"point_at", "highlight", "clear_annotations", "notify"}


def tool_label(name: str) -> str | None:
    if name in QUIET_TOOLS:
        return None
    return TOOL_LABELS.get(name, "Trabajando…")


# ---------------------------------------------------------------- dibujo (Pillow, sin Windows)
@functools.lru_cache(maxsize=64)  # se pide en cada fotograma: sin caché, Pillow vuelve a leer el .ttf cada vez
def _font(size: int, bold: bool | str = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """bold: False, True o "semi" (Segoe UI Semibold, para los textos de las caras)."""
    names = {True: ("segoeuib.ttf", "arialbd.ttf"), "semi": ("seguisb.ttf", "segoeuib.ttf", "arialbd.ttf")}.get(
        bold, ("segoeui.ttf", "arial.ttf"))
    for name in names + ("DejaVuSans.ttf",):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size)
    except TypeError:  # Pillow antiguo
        return ImageFont.load_default()


def _rgba(color: str, alpha: int = 255) -> tuple[int, int, int, int]:
    c = color.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), alpha


def _fit(draw: ImageDraw.ImageDraw, text: str, font: Any, width: float) -> str:
    """El texto, cortado con «…» si no cabe en `width` píxeles."""
    if draw.textlength(text, font=font) <= width:
        return text
    while text and draw.textlength(text + "…", font=font) > width:
        text = text[:-1]
    return text.rstrip() + "…"


def _shadowed(size: tuple[int, int], box: tuple[float, float, float, float], radius: float, s: float) -> Image.Image:
    """Lienzo transparente con la sombra suave de una pastilla (una copia: quien la recibe pinta encima)."""
    box = tuple(round(v) for v in box)  # type: ignore[assignment]
    return _shadow_cached(size, box, round(radius), s).copy()


@functools.lru_cache(maxsize=16)  # el desenfoque es lo más lento de cada fotograma y casi nunca cambia
def _shadow_cached(size: tuple[int, int], box: tuple[float, float, float, float], radius: float, s: float) -> Image.Image:
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    sh = Image.new("RGBA", size, (0, 0, 0, 0))
    x0, y0, x1, y1 = box
    ImageDraw.Draw(sh).rounded_rectangle((x0, y0 + 6 * s, x1, y1 + 6 * s), radius, fill=(0, 0, 0, 90))
    return Image.alpha_composite(img, sh.filter(ImageFilter.GaussianBlur(9 * s)))


def island_width(st: dict[str, Any]) -> float:
    mode = st.get("mode")
    if mode == "agents":
        return agents_layout(st)["pill"][2] - agents_layout(st)["pill"][0]
    if mode == "listening":
        return 290
    if mode == "speaking":
        return 206
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    text_w = probe.textlength(st.get("label", ""), font=_font(13))
    return min(560, max(170, 16 + 10 + 12 + text_w + 16 + (30 if st.get("hover") else 0)))


def render_island(st: dict[str, Any], scale: float = 1.0, t: float | None = None) -> Image.Image:
    """La isla tal como se ve ahora: un lienzo de ISLAND_W×ISLAND_H (por `scale`) con la pastilla centrada arriba."""
    s, t = scale, time.monotonic() if t is None else t
    W, H = round(ISLAND_W * s), round(ISLAND_H * s)
    pw, ph = island_width(st) * s, 44 * s
    x0, y0 = (W - pw) / 2, 6 * s
    x1, y1 = x0 + pw, y0 + ph
    img = _shadowed((W, H), (x0, y0, x1, y1), ph / 2, s)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((x0, y0, x1, y1), ph / 2, fill=PILL_BG, outline=EDGE, width=max(1, round(s)))
    color = st.get("color", CYAN)
    cx, cy = x0 + 16 * s + 5 * s, (y0 + y1) / 2
    pulse = 0.82 + 0.18 * math.sin(t * 2 * math.pi / 1.2)  # el punto respira como en el Mac
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gr = 9 * s
    ImageDraw.Draw(glow).ellipse((cx - gr, cy - gr, cx + gr, cy + gr), fill=_rgba(color, 110))
    img.alpha_composite(glow.filter(ImageFilter.GaussianBlur(4 * s)))
    d = ImageDraw.Draw(img)
    r = 5 * s * pulse
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=_rgba(color))
    x = cx + 5 * s + 12 * s
    mode = st.get("mode")
    if mode in ("listening", "speaking"):
        levels = list(st.get("levels") or [0.0] * BARS)[-BARS:]
        bw, gap, bh = 3.6 * s, 2.6 * s, 28 * s
        for i in range(BARS):
            v = levels[i] if i < len(levels) else 0.0
            if mode == "speaking" and st.get("synthetic"):
                v = 0.35 + 0.3 * math.sin(t * 6 - i * 0.5) * math.sin(t * 2.3 + i * 0.2)
            h = max(4 * s, min(1.0, v) * bh)
            bx = x + i * (bw + gap)
            d.rounded_rectangle((bx, cy - h / 2, bx + bw, cy + h / 2), 1.5 * s, fill=_rgba(color, int(140 + 115 * min(1.0, v))))
        x += BARS * (bw + gap) + 8 * s
    label = st.get("label", "")
    if label:
        font = _font(round(13 * s))
        room = x1 - x - (16 + (30 if st.get("hover") else 0)) * s
        alpha = 184 if mode != "thinking" else int(110 + 70 * (0.5 + 0.5 * math.sin(t * 2 * math.pi / 1.8)))
        d.text((x, cy), _fit(d, label, font, room), font=font, fill=(245, 245, 247, alpha), anchor="lm")
    if st.get("hover"):  # la X para parar a Jarvis
        xr = 12 * s
        xc = x1 - 10 * s - xr
        hot = st.get("hover_x")
        d.ellipse((xc - xr, cy - xr, xc + xr, cy + xr), fill=(255, 95, 87, 255) if hot else (255, 255, 255, 34))
        k = 4.5 * s
        for a, b in (((xc - k, cy - k), (xc + k, cy + k)), ((xc - k, cy + k), (xc + k, cy - k))):
            d.line((a, b), fill=(245, 245, 247, 255), width=max(2, round(1.8 * s)))
    return img


def island_x_hit(st: dict[str, Any], px: float, py: float, scale: float) -> bool:
    """¿El punto (px, py), en píxeles dentro de la ventana de la isla, cae en la X?"""
    s = scale
    pw = island_width({**st, "hover": True}) * s
    x1 = (ISLAND_W * s + pw) / 2
    xc, cy, xr = x1 - 22 * s, (6 + 22) * s, 14 * s
    return (px - xc) ** 2 + (py - cy) ** 2 <= xr * xr


def pill_rect(st: dict[str, Any], scale: float) -> tuple[float, float, float, float]:
    s = scale
    pw = island_width(st) * s
    x0 = (ISLAND_W * s - pw) / 2
    return x0, 6 * s, x0 + pw, 50 * s


# ---------------------------------------------------------------- caras de los agentes (equipo.py)
# Lo mismo que island.html en el Mac: una cara por agente (y la azul de Jarvis, y grises mientras reparte), el micro
# azul si te escucha, y debajo la ficha del que tienes con el ratón encima o el aviso del que acaba de terminar.
# st: faces (lista de equipo.Trabajador.vista() + la de Jarvis), mic, levels, hover_num, sure (el que pide
# confirmación para pararlo), notice (aviso de «ha terminado»).
FACE, FACE_GAP, MIC_W = 34, 2, 75
SS = 2  # las caras se dibujan al doble y se reducen: así los círculos salen suaves (Pillow no suaviza)
TX, TX2, CAP, STOP_RED = (250, 250, 250, 255), (161, 161, 170, 255), (142, 142, 147, 255), (255, 105, 97, 255)
PARABLES = ("trabajando", "en_pausa")


def _wrap(text: str, font: Any, width: float, lines: int) -> list[str]:
    """El texto en como mucho `lines` líneas de `width` píxeles; la última con «…» si no cabe."""
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    out: list[str] = []
    words = " ".join(str(text or "").split()).split(" ")
    cur = ""
    for i, wd in enumerate(words):
        test = f"{cur} {wd}".strip()
        if probe.textlength(test, font=font) <= width or not cur:
            cur = test
            continue
        out.append(cur)
        cur = wd
        if len(out) == lines:
            out[-1] = _fit(probe, out[-1] + " " + " ".join(words[i:]), font, width)
            return out
    if cur:
        out.append(_fit(probe, cur, font, width))
    return out[:lines]


def _clock(a: dict[str, Any]) -> str:
    end = a["fin"] if a.get("estado") == "terminado" and a.get("fin") else time.time() * 1000
    secs = max(0, round((end - float(a.get("inicio") or end)) / 1000))
    return f"{secs // 60}:{secs % 60:02d}"


def _card(st: dict[str, Any]) -> dict[str, Any] | None:
    """La ficha de debajo de la isla (en píxeles lógicos, sin colocar): la del agente con el ratón encima o el aviso."""
    faces = st.get("faces") or []
    h = next((a for a in faces if a["num"] == st.get("hover_num")), None)
    if h is not None:
        meta = " · ".join(x for x in (h.get("titulo") or "", _clock(h)) if x)
        texto = h.get("resultado") if h.get("estado") == "terminado" else (h.get("pensamiento") or "Empiezo con la tarea")
        lines = _wrap(texto or "Hecho.", _font(14, "semi"), 290 - 28, 3)
        hint = ""
        if h.get("estado") in PARABLES:
            hint = "¿Seguro? Pulsa otra vez para pararlo" if st.get("sure") == h["num"] else "Clic en la cara para pararlo"
        alto = 11 + 18 + 6 + 18 * len(lines) + (22 if hint else 0) + 12
        return {"kind": "hover", "w": 290, "h": alto, "face": h, "meta": meta, "lines": lines, "hint": hint}
    n = st.get("notice")
    if n is not None:
        nombre = f"{n['nombre']} {'lo ha dejado' if n.get('cancelada') else 'ha terminado'}"
        res = (n.get("resultado") or "Hecho.").split("\n")[0]
        res = f"{n['titulo']} — {res}" if n.get("titulo") else res
        lines = _wrap(res, _font(13), 420 - 32 - 30 - 12, 2)
        alto = 12 + max(30, 20 + 2 + 17 * len(lines)) + 12
        return {"kind": "done", "w": 420, "h": alto, "face": {**n, "estado": "terminado"}, "name": nombre,
                "lines": lines}
    return None


def agents_layout(st: dict[str, Any]) -> dict[str, Any]:
    """Dónde va cada cosa de la isla con caras, en píxeles lógicos dentro de la ventana de la isla."""
    faces = st.get("faces") or []
    n = len(faces)
    avs_w = n * FACE + max(0, n - 1) * FACE_GAP
    inner = avs_w + ((8 + 1 + 8 + MIC_W) if st.get("mic") else 0)
    if n == 0:
        inner = MIC_W
    pw = inner + 10
    x0 = (ISLAND_W - pw) / 2
    centers = [(a["num"], x0 + 5 + FACE / 2 + i * (FACE + FACE_GAP), 28.0) for i, a in enumerate(faces)]
    card = _card(st)
    card_box = None
    if card is not None:
        cx0 = (ISLAND_W - card["w"]) / 2
        card_box = (cx0, 50 + 8, cx0 + card["w"], 50 + 8 + card["h"])
    height = ISLAND_H if card_box is None else max(ISLAND_H, card_box[3] + 14)
    return {"pill": (x0, 6.0, x0 + pw, 50.0), "centers": centers, "mic_x": x0 + 5 + avs_w + (17 if n else 0),
            "card": card, "card_box": card_box, "height": height}


def face_at(st: dict[str, Any], px: float, py: float) -> int | None:
    """El número del agente cuya cara está en (px, py) (píxeles lógicos dentro de la ventana), o None."""
    for num, cx, cy in agents_layout(st)["centers"]:
        if (px - cx) ** 2 + (py - cy) ** 2 <= (FACE / 2 + 1) ** 2:
            return num
    return None


def _draw_face(d: ImageDraw.ImageDraw, cx: float, cy: float, diam: float, a: dict[str, Any], t: float,
               k: float, eye: float = 1.0) -> None:
    """La cara (círculo de color con dos ojos) centrada en (cx, cy), `diam` lógicos, por `k` (escala × SS)."""
    estado = a.get("estado")
    color = "#3a3a3c" if estado == "pendiente" else a.get("color", CYAN)
    rgb = _rgba(color)
    if estado == "en_pausa":  # casi en gris, como el grayscale(.85) del Mac
        g = round(0.3 * rgb[0] + 0.59 * rgb[1] + 0.11 * rgb[2])
        rgb = tuple(round(g + (c - g) * 0.15) for c in rgb[:3]) + (255,)
    r = diam / 2 * k
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=rgb)
    ew, eh, gap = 3.5 * eye * k, 5 * eye * k, 4 * eye * k
    ink = (17, 17, 17, 255)
    if estado == "pendiente":  # tres puntos que hacen la ola
        for i in range(3):
            p = ((t - i * 0.14) % 1.15) / 1.15
            bump = math.sin(math.pi * p / 0.6) if p < 0.6 else 0.0
            dx, dy, rr = (i - 1) * 6 * eye * k, -3 * eye * k * bump, 1.5 * eye * k
            d.ellipse((cx + dx - rr, cy + dy - rr, cx + dx + rr, cy + dy + rr),
                      fill=(255, 255, 255, int(90 + 165 * bump)))
        return
    for side in (-1, 1):
        ex = cx + side * (gap / 2 + ew / 2)
        if estado == "terminado":  # ojos contentos: ^ ^
            w2 = 3.2 * eye * k
            d.arc((ex - w2, cy - w2 * 0.6, ex + w2, cy + w2 * 1.4), 200, 340, fill=ink, width=max(1, round(1.8 * eye * k)))
            continue
        if estado == "en_pausa":  # ojos cerrados (una raya)
            d.rounded_rectangle((ex - ew / 2, cy - 0.8 * eye * k, ex + ew / 2, cy + 0.8 * eye * k), 0.8 * eye * k, fill=ink)
            continue
        if estado == "trabajando":  # miran a un lado y a otro, como si leyeran
            ex += -2 * eye * k * math.cos(2 * math.pi * t / 3)
        p = (t % 4.6) / 4.6  # parpadeo
        sy = 1 - 0.9 * max(0.0, 1 - abs(p - 0.95) / 0.03) if 0.92 <= p <= 0.98 else 1.0
        h2 = max(0.6 * k, eh * sy / 2)
        d.rounded_rectangle((ex - ew / 2, cy - h2, ex + ew / 2, cy + h2), min(ew / 2, h2), fill=ink)


def _draw_avatar(img: Image.Image, cx: float, cy: float, a: dict[str, Any], t: float, k: float,
                 grow: float, alpha: float) -> None:
    """Un botón de cara de la fila: anillo (gira si trabaja) + cara, con su tamaño (hover) y su transparencia."""
    size = round(FACE * 1.3 * k)
    lay = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(lay)
    c, kk = size / 2, k * grow
    rr = 15 * kk
    wd = max(1, round(2.5 * kk))
    d.ellipse((c - rr, c - rr, c + rr, c + rr), outline=(255, 255, 255, 22), width=wd)
    estado = a.get("estado")
    ring = {"en_pausa": "#71717A", "pendiente": "#8e8e93"}.get(estado, a.get("color", CYAN))
    largo = {"en_pausa": 130, "terminado": 360}.get(estado, 107)
    giro = {"trabajando": 2.4, "pendiente": 1.2}.get(estado)
    start = -90 + (360 * (t % giro) / giro if giro else 0)
    if largo >= 360:
        d.ellipse((c - rr, c - rr, c + rr, c + rr), outline=_rgba(ring), width=wd)
    else:
        d.arc((c - rr, c - rr, c + rr, c + rr), start, start + largo, fill=_rgba(ring), width=wd)
    _draw_face(d, c, c, 22 * grow, a, t, k)
    if a.get("corregido"):  # le acaban de cambiar el encargo: la insignia blanca de «actualizado»
        bx, by, br = c + 11 * kk, c - 11 * kk, 6.5 * kk
        d.ellipse((bx - br, by - br, bx + br, by + br), fill=(255, 255, 255, 255))
        d.arc((bx - 3.2 * kk, by - 3.2 * kk, bx + 3.2 * kk, by + 3.2 * kk), 0, 300, fill=(0, 0, 0, 255),
              width=max(1, round(1.3 * kk)))
    if alpha < 1:
        lay.putalpha(lay.getchannel("A").point(lambda v: int(v * alpha)))
    img.alpha_composite(lay, (round(cx - size / 2), round(cy - size / 2)))


def _draw_mic(d: ImageDraw.ImageDraw, x: float, cy: float, levels: list[float], k: float) -> None:
    """El micro azul de «te escucho» dentro de la isla con caras, con tus barras de voz."""
    d.rounded_rectangle((x, cy - 16 * k, x + MIC_W * k, cy + 16 * k), 16 * k, fill=(12, 42, 51, 255))
    mx, w = x + 9 * k + 7.5 * k, max(1, round(2.2 * k * 15 / 24))
    d.rounded_rectangle((mx - 2.2 * k, cy - 6 * k, mx + 2.2 * k, cy + 1.5 * k), 2.2 * k, outline=_rgba(CYAN), width=w)
    d.arc((mx - 4.6 * k, cy - 5 * k, mx + 4.6 * k, cy + 3.8 * k), 0, 180, fill=_rgba(CYAN), width=w)
    d.line((mx, cy + 3.8 * k, mx, cy + 6 * k), fill=_rgba(CYAN), width=w)
    bx = x + (9 + 15 + 4) * k
    for v in ([0.0] * 7 + list(levels))[-7:]:  # los 7 niveles más recientes
        h = max(4, 4 + 14 * min(1.0, v)) * k
        d.rounded_rectangle((bx, cy - h / 2, bx + 3 * k, cy + h / 2), 1.5 * k, fill=_rgba(CYAN))
        bx += 5.5 * k


def render_agents(st: dict[str, Any], scale: float = 1.0, t: float | None = None) -> Image.Image:
    """La isla con caras (modo «agents»): ISLAND_W de ancho y el alto que pida la ficha de debajo."""
    s, t = scale, time.monotonic() if t is None else t
    lay = agents_layout(st)
    W, H = round(ISLAND_W * s), round(lay["height"] * s)
    x0, y0, x1, y1 = lay["pill"]
    img = _shadowed((W, H), (x0 * s, y0 * s, x1 * s, y1 * s), 22 * s, s)
    if lay["card_box"] is not None:
        cx0, cy0, cx1, cy1 = lay["card_box"]
        img.alpha_composite(_shadowed((W, H), (cx0 * s, cy0 * s, cx1 * s, cy1 * s), 20 * s, s))
    k = s * SS
    hi = Image.new("RGBA", (W * SS, H * SS), (0, 0, 0, 0))
    d = ImageDraw.Draw(hi)
    d.rounded_rectangle((x0 * k, y0 * k, x1 * k, y1 * k), 22 * k, fill=(0, 0, 0, 255), outline=EDGE,
                        width=max(1, round(k)))
    hover = st.get("hover_num")
    faces = {a["num"]: a for a in st.get("faces") or []}
    for num, cx, cy in lay["centers"]:
        grow = 1.15 if num == hover else 1.0
        _draw_avatar(hi, cx * k, cy * k, faces[num], t, k, grow, 0.5 if hover is not None and num != hover else 1.0)
    d = ImageDraw.Draw(hi)
    if st.get("mic"):
        mx = lay["mic_x"] * k
        if faces:
            d.line((mx - 9 * k, 28 * k - 11 * k, mx - 9 * k, 28 * k + 11 * k), fill=(39, 39, 42, 255), width=max(1, round(k)))
        _draw_mic(d, mx, 28 * k, list(st.get("levels") or []), k)
    card = lay["card"]
    if card is not None:
        cx0, cy0, cx1, cy1 = (v * k for v in lay["card_box"])
        d.rounded_rectangle((cx0, cy0, cx1, cy1), (20 if card["kind"] == "hover" else 26) * k, fill=(0, 0, 0, 255),
                            outline=EDGE, width=max(1, round(k)))
        if card["kind"] == "hover":
            px, py = cx0 + 14 * k, cy0 + 11 * k
            _draw_face(d, px + 9 * k, py + 9 * k, 18, card["face"], t, k, eye=0.72)
            fn, fm = _font(round(13 * k), True), _font(round(12 * k))
            d.text((px + 26 * k, py + 9 * k), card["face"]["nombre"], font=fn, fill=TX, anchor="lm")
            nx = px + 26 * k + d.textlength(card["face"]["nombre"], font=fn) + 8 * k
            d.text((nx, py + 9 * k), _fit(d, card["meta"], fm, cx1 - 14 * k - nx), font=fm, fill=TX2, anchor="lm")
            ft, ly = _font(round(14 * k), "semi"), py + 18 * k + 6 * k
            for line in card["lines"]:
                d.text((px, ly), line, font=ft, fill=TX, anchor="la")
                ly += 18 * k
            if card["hint"]:
                sure = card["hint"].startswith("¿Seguro")
                d.text((px, ly + 6 * k), card["hint"], font=_font(round(12 * k), sure), fill=STOP_RED if sure else CAP,
                       anchor="la")
        else:
            px, cy = cx0 + 16 * k, (cy0 + cy1) / 2
            _draw_face(d, px + 15 * k, cy, 30, card["face"], t, k, eye=1.2)
            tx = px + 30 * k + 12 * k
            alto = (20 + 2 + 17 * len(card["lines"])) * k
            ty = cy - alto / 2
            d.text((tx, ty), card["name"], font=_font(round(15 * k), True), fill=TX, anchor="la")
            ty += 22 * k
            for line in card["lines"]:
                d.text((tx, ty), line, font=_font(round(12.5 * k)), fill=TX2, anchor="la")
                ty += 17 * k
    img.alpha_composite(hi.resize((W, H), Image.LANCZOS))
    return img


def _plane(d: ImageDraw.ImageDraw, x: float, y: float, angle: float, s: float) -> None:
    """El avión de papel con la punta en (x, y), mirando hacia `angle` (radianes)."""
    # Del tamaño del de pointer.html (~34 px) y con borde oscuro: el de 22 px con borde blanco no se veía sobre
    # las webs y ventanas claras
    pts = [(0, 0), (-34, -14), (-25, 0), (-34, 14)]  # punta, ala, pliegue, ala
    ca, sa = math.cos(angle), math.sin(angle)
    poly = [(x + (px * ca - py * sa) * s, y + (px * sa + py * ca) * s) for px, py in pts]
    d.polygon(poly, fill=_rgba(CYAN), outline=(20, 20, 22, 255), width=max(2, round(1.6 * s)))
    fold = [poly[0], poly[2]]
    d.line(fold, fill=(20, 20, 22, 200), width=max(1, round(1.3 * s)))


def render_pointer(mk: dict[str, Any], scale: float = 1.0) -> tuple[Image.Image, int, int]:
    """La marca del señalador: (imagen, x, y) de la ventana en la pantalla (píxeles físicos).

    mk: kind = plane | point | box | tap; x, y (punta o esquina); w, h (box); label; angle; ring (0..1 del pulso);
    alpha (0..1, para desvanecer)."""
    s = scale
    kind = mk["kind"]
    label = mk.get("label", "")
    font = _font(round(13 * s), bold=True)
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    lw = probe.textlength(label, font=font) + 22 * s if label else 0
    pad = 34 * s
    if kind == "box":
        bx, by, bw, bh = mk["x"], mk["y"], mk["w"], mk["h"]
        top_room = (30 * s) if label else 0
        ox, oy = bx - pad, by - pad - top_room
        W, H = round(max(bw, lw) + 2 * pad), round(bh + 2 * pad + top_room)
    else:
        ox, oy = mk["x"] - pad - 36 * s, mk["y"] - pad - 18 * s
        W, H = round(2 * pad + 36 * s + 18 * s + lw), round(2 * pad + 36 * s)
    img = Image.new("RGBA", (max(W, 1), max(H, 1)), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    if kind == "box":
        x0, y0 = mk["x"] - ox, mk["y"] - oy
        x1, y1 = x0 + mk["w"], y0 + mk["h"]
        d.rounded_rectangle((x0, y0, x1, y1), 10 * s, fill=_rgba(CYAN, 22), outline=_rgba(CYAN),
                            width=max(2, round(3 * s)))
        if label:
            d.rounded_rectangle((x0, y0 - 30 * s, x0 + lw, y0 - 6 * s), 8 * s, fill=PILL_BG)
            d.text((x0 + 11 * s, y0 - 18 * s), label, font=font, fill=(245, 245, 247, 255), anchor="lm")
    else:
        tx, ty = mk["x"] - ox, mk["y"] - oy
        ring = mk.get("ring")
        if kind in ("point", "tap") or ring is not None:
            rr = (14 + 14 * (ring or 0)) * s
            a = int(255 * (1 - (ring or 0))) if kind == "tap" else 255
            d.ellipse((tx - rr, ty - rr, tx + rr, ty + rr), outline=_rgba(CYAN, a), width=max(2, round(2.5 * s)))
        _plane(d, tx, ty, mk.get("angle", math.radians(-135) + math.pi), s)
        if kind == "point" and label:
            lx, ly = tx + 18 * s, ty + 10 * s
            d.rounded_rectangle((lx, ly, lx + lw, ly + 26 * s), 8 * s, fill=PILL_BG)
            d.text((lx + 11 * s, ly + 13 * s), label, font=font, fill=(245, 245, 247, 255), anchor="lm")
    alpha = mk.get("alpha", 1.0)
    if alpha < 1:
        a = img.getchannel("A").point(lambda v: int(v * alpha))
        img.putalpha(a)
    return img, round(ox), round(oy)


# ---------------------------------------------------------------- Windows
if sys.platform == "win32":
    from ctypes import wintypes

    _u32 = ctypes.WinDLL("user32", use_last_error=True)  # copia propia: no pisa los argtypes de pywebview
    _g32 = ctypes.WinDLL("gdi32", use_last_error=True)
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
                    ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR), ("hIconSm", wintypes.HICON)]

    class BLENDFUNCTION(ctypes.Structure):
        _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                    ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                    ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                    ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]

    _u32.DefWindowProcW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    _u32.DefWindowProcW.restype = LRESULT
    _u32.RegisterClassExW.argtypes = (ctypes.POINTER(WNDCLASSEXW),)
    _u32.CreateWindowExW.argtypes = (wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int,
                                     ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU,
                                     wintypes.HINSTANCE, wintypes.LPVOID)
    _u32.CreateWindowExW.restype = wintypes.HWND
    _u32.UpdateLayeredWindow.argtypes = (wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT),
                                         ctypes.POINTER(wintypes.SIZE), wintypes.HDC, ctypes.POINTER(wintypes.POINT),
                                         wintypes.COLORREF, ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD)
    _u32.GetDC.argtypes = (wintypes.HWND,)
    _u32.GetDC.restype = wintypes.HDC
    _u32.ReleaseDC.argtypes = (wintypes.HWND, wintypes.HDC)
    _u32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
    _u32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                  wintypes.UINT)
    _u32.SetWindowLongPtrW.argtypes = (wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t)
    _u32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    _u32.GetWindowLongPtrW.argtypes = (wintypes.HWND, ctypes.c_int)
    _u32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    _u32.PeekMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT,
                                  wintypes.UINT)
    _u32.TranslateMessage.argtypes = (ctypes.POINTER(wintypes.MSG),)
    _u32.DispatchMessageW.argtypes = (ctypes.POINTER(wintypes.MSG),)
    _u32.MsgWaitForMultipleObjects.argtypes = (wintypes.DWORD, ctypes.c_void_p, wintypes.BOOL, wintypes.DWORD,
                                               wintypes.DWORD)
    _u32.PostThreadMessageW.argtypes = (wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    _u32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
    _u32.DestroyWindow.argtypes = (wintypes.HWND,)
    _u32.SystemParametersInfoW.argtypes = (wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT)
    _u32.SetWindowDisplayAffinity.argtypes = (wintypes.HWND, wintypes.DWORD)
    with contextlib.suppress(AttributeError):  # Windows 10 1607 o más nuevo
        _u32.GetDpiForWindow.argtypes = (wintypes.HWND,)
    _g32.CreateCompatibleDC.argtypes = (wintypes.HDC,)
    _g32.CreateCompatibleDC.restype = wintypes.HDC
    _g32.CreateDIBSection.argtypes = (wintypes.HDC, ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p),
                                      wintypes.HANDLE, wintypes.DWORD)
    _g32.CreateDIBSection.restype = wintypes.HBITMAP
    _g32.SelectObject.argtypes = (wintypes.HDC, wintypes.HGDIOBJ)
    _g32.SelectObject.restype = wintypes.HGDIOBJ
    _g32.DeleteObject.argtypes = (wintypes.HGDIOBJ,)
    _g32.DeleteDC.argtypes = (wintypes.HDC,)
    _k32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
    _k32.GetModuleHandleW.restype = wintypes.HMODULE
    _k32.GetCurrentThreadId.restype = wintypes.DWORD

WS_POPUP = 0x80000000
WS_EX_TOPMOST, WS_EX_TOOLWINDOW, WS_EX_LAYERED = 0x00000008, 0x00000080, 0x00080000
WS_EX_TRANSPARENT, WS_EX_NOACTIVATE = 0x00000020, 0x08000000
GWL_EXSTYLE = -20
WM_LBUTTONDOWN, WM_MOUSEACTIVATE, WM_APP, WM_QUIT = 0x0201, 0x0021, 0x8000, 0x0012
MA_NOACTIVATE = 3
SW_HIDE, SW_SHOWNOACTIVATE = 0, 4
HWND_TOPMOST = -1
SWP_RAISE = 0x0001 | 0x0002 | 0x0010 | 0x0040  # SWP_NOSIZE | NOMOVE | NOACTIVATE | SHOWWINDOW
WDA_EXCLUDEFROMCAPTURE = 0x11
SPI_GETWORKAREA = 0x0030


class _Layered:
    """Una ventana «layered» que enseña una imagen RGBA (con su transparencia) en un sitio de la pantalla."""

    def __init__(self, cls: str, title: str, click_through: bool) -> None:
        ex = WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_LAYERED | WS_EX_NOACTIVATE
        if click_through:
            ex |= WS_EX_TRANSPARENT
        self.hwnd = _u32.CreateWindowExW(ex, cls, title, WS_POPUP, 0, 0, 1, 1, None, None,
                                         _k32.GetModuleHandleW(None), None)
        self.visible = False
        self._raised = 0.0  # cuándo se subió arriba del todo por última vez (paint)
        if not _PRUEBAS.exists():  # Jarvis no se ve a sí mismo en las capturas (Windows 10 2004 o más nuevo)
            _u32.SetWindowDisplayAffinity(self.hwnd, WDA_EXCLUDEFROMCAPTURE)

    def set_click_through(self, on: bool) -> None:
        ex = _u32.GetWindowLongPtrW(self.hwnd, GWL_EXSTYLE)
        _u32.SetWindowLongPtrW(self.hwnd, GWL_EXSTYLE, (ex | WS_EX_TRANSPARENT) if on else (ex & ~WS_EX_TRANSPARENT))

    def paint(self, img: Image.Image, x: int, y: int, alpha: float = 1.0) -> None:
        import numpy as np
        w, h = img.size
        a = np.asarray(img.convert("RGBA"), dtype=np.uint16)
        bgra = np.empty((h, w, 4), dtype=np.uint8)  # premultiplicado y en BGRA, como lo quiere UpdateLayeredWindow
        for dst, src in ((0, 2), (1, 1), (2, 0)):
            bgra[..., dst] = (a[..., src] * a[..., 3] // 255).astype(np.uint8)
        bgra[..., 3] = a[..., 3].astype(np.uint8)
        screen = _u32.GetDC(None)
        mem = _g32.CreateCompatibleDC(screen)
        bmi = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        bits = ctypes.c_void_p()
        bmp = _g32.CreateDIBSection(mem, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        try:
            if not bmp or not bits.value:
                return
            ctypes.memmove(bits.value, bgra.tobytes(), w * h * 4)
            old = _g32.SelectObject(mem, bmp)
            blend = BLENDFUNCTION(0, 0, max(0, min(255, int(255 * alpha))), 1)  # AC_SRC_OVER, AC_SRC_ALPHA
            _u32.UpdateLayeredWindow(self.hwnd, screen, ctypes.byref(wintypes.POINT(x, y)),
                                     ctypes.byref(wintypes.SIZE(w, h)), mem, ctypes.byref(wintypes.POINT(0, 0)),
                                     0, ctypes.byref(blend), 2)  # ULW_ALPHA
            _g32.SelectObject(mem, old)
        finally:
            if bmp:
                _g32.DeleteObject(bmp)
            _g32.DeleteDC(mem)
            _u32.ReleaseDC(None, screen)
        # Al salir, y cada medio segundo mientras se ve, arriba del todo. WS_EX_TOPMOST no basta: la ventana se creó
        # al arrancar y, oculta, se va quedando debajo de las que pasan delante después (la app de Claude, Chrome…);
        # ShowWindow la enseña donde estaba, tapada. Medido en Windows 10: visible, pintada y aun así no se veía.
        now = time.monotonic()
        if not self.visible or now - self._raised > 0.5:
            _u32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_RAISE)
            self._raised = now
            self.visible = True

    def hide(self) -> None:
        if self.visible:
            _u32.ShowWindow(self.hwnd, SW_HIDE)
            self.visible = False


class Overlays:
    """Lo que ui_app espera de overlay.Overlays: isla (island_call), señalador (annotate) y clics de Jarvis."""

    def __init__(self) -> None:
        self.island = self.pointer = self.screens = None  # en el Mac son ventanas de pywebview; aquí, nativas
        self.equipo = None
        self.vista = None
        self.on_stop: Callable[[], None] | None = None
        self.island_visible = False
        self._hover = False
        self._q: queue.Queue[tuple[str, tuple]] = queue.Queue()
        self._ready = threading.Event()
        self._tid = 0
        self._marks = 0
        self._st: dict[str, Any] = {"mode": "hidden", "label": "", "color": CYAN, "levels": deque([0.0] * BARS, BARS)}
        self._hide_at = 0.0
        self._mk: dict[str, Any] | None = None   # la marca de ahora
        self._anim: dict[str, Any] | None = None  # el vuelo o el desvanecido en curso
        self._through_until = 0.0
        # Caras de los agentes (como island.html en el Mac). Solo las toca el hilo de las capas.
        self._agents: list[dict[str, Any]] = []
        self._prev_estado: dict[int, str] = {}
        self._notices: list[dict[str, Any]] = []  # «X ha terminado», unos segundos (until: monotonic)
        self._jarvis_task: dict[str, Any] | None = None  # lo que hace el propio Jarvis: su cara azul
        self._mic_on = False      # te escucha mientras hay caras: el micro azul dentro de la isla
        self._pendientes = 0      # caras grises: lo que el jefe está repartiendo
        self._hover_num: int | None = None
        self._hover_left = 0.0    # cuándo salió el ratón de la cara (un momento de gracia para llegar a la ficha)
        self._sure: int | None = None  # la cara que ya pidió «¿seguro?» para pararla
        threading.Thread(target=self._run, daemon=True, name="capas").start()
        self._ready.wait(5)

    # ------------------------------------------------------------ interfaz (cualquier hilo)
    def island_call(self, method: str, *args: Any) -> None:
        self._post("island", (method, args))

    def annotate(self, kind: str, data: dict[str, Any]) -> bool:
        if not self._ready.is_set():
            return False
        if kind != "clear":
            self._marks += 1
            threading.Timer(MARKS_IDLE_CLEAR, self._idle_clear, args=(self._marks,)).start()
        self._post("mark", (kind, dict(data)))
        return True

    def synthetic_mouse(self, on: bool) -> None:
        """Jarvis va a pulsar o desplazar: la isla deja pasar ese clic aunque el ratón pase por encima."""
        self._post("through", (on,))

    def attach_equipo(self, equipo: Any) -> None:
        """Las caras de los agentes en la isla: cada cambio del equipo llega como island_call("agents", …)."""
        self.equipo = equipo
        equipo.on_cambio.append(self._push_agents)

    def _push_agents(self, _snap: Any = None) -> None:
        data = self.equipo.estado()
        if data or self.island_visible:
            self.island_call("agents", data)

    def _detener(self, num: int) -> None:
        """Parar a un agente desde su cara (como «Detener» en el Mac). El 1 es Jarvis mismo."""
        try:
            if num == 1 and getattr(self.equipo, "principal", None) is not None:
                self.equipo.principal.cancelar()
            elif (w := self.equipo.trabajador(num)) is not None:
                w.cancelar()
        except Exception as e:  # noqa: BLE001
            print(f"capas: no he podido parar al {num} ({e})", flush=True)

    def _js(self, *_a: Any) -> None:  # lo usa el modo pruebas del Mac
        pass

    def close(self) -> None:
        if self._tid:
            _u32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)

    def _post(self, what: str, args: tuple) -> None:
        self._q.put((what, args))
        if self._tid:
            _u32.PostThreadMessageW(self._tid, WM_APP, 0, 0)  # despierta al bucle

    def _idle_clear(self, marks: int) -> None:
        if marks == self._marks:
            self.annotate("clear", {})

    # ------------------------------------------------------------ hilo de las capas
    def _wndproc(self, hwnd: Any, msg: int, wp: int, lp: int) -> int:
        if msg == WM_MOUSEACTIVATE:
            return MA_NOACTIVATE  # un clic en la isla no te saca de la app en la que estás
        if msg == WM_LBUTTONDOWN and self._isl is not None and hwnd == self._isl.hwnd:
            x, y = ctypes.c_short(lp & 0xFFFF).value, ctypes.c_short((lp >> 16) & 0xFFFF).value
            if self._st.get("mode") == "agents":  # clic en una cara: «¿seguro?» y, a la segunda, se para
                num = face_at(self._st, x / self._scale, y / self._scale)
                cara = next((a for a in self._caras() if a["num"] == num), None)
                if cara is not None and cara.get("estado") in PARABLES and self.equipo is not None:
                    if self._sure != num:
                        self._sure = num
                    else:
                        self._sure = None
                        threading.Thread(target=self._detener, args=(num,), daemon=True).start()
                return 0
            if island_x_hit(self._st, x, y, self._scale) and self.on_stop:
                threading.Thread(target=self.on_stop, daemon=True).start()
            return 0
        return _u32.DefWindowProcW(hwnd, msg, wp, lp)

    def _run(self) -> None:
        self._isl: _Layered | None = None
        try:
            self._tid = _k32.GetCurrentThreadId()
            try:
                self._scale = _u32.GetDpiForSystem() / 96
            except Exception:  # noqa: BLE001  (Windows antiguo)
                self._scale = 1.0
            self._proc = WNDPROC(self._wndproc)  # que no lo recoja el recolector mientras vive la ventana
            wc = WNDCLASSEXW(ctypes.sizeof(WNDCLASSEXW), 0, self._proc, 0, 0, _k32.GetModuleHandleW(None), None,
                             None, None, None, "JarvisCapa", None)
            _u32.RegisterClassExW(ctypes.byref(wc))
            self._isl = _Layered("JarvisCapa", "Jarvis · isla", click_through=False)
            self._ptr = _Layered("JarvisCapa", "Jarvis · señalador", click_through=True)
        except Exception as e:  # noqa: BLE001
            print(f"capas: no se han podido crear ({e})", flush=True)
            self._ready.set()
            return
        self._ready.set()
        msg = wintypes.MSG()
        while True:
            busy = self.island_visible or self._anim is not None
            _u32.MsgWaitForMultipleObjects(0, None, False, 40 if busy else 500, 0x04FF)  # QS_ALLINPUT
            while _u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):  # PM_REMOVE
                if msg.message == WM_QUIT:
                    self._isl.hide()
                    self._ptr.hide()
                    return
                _u32.TranslateMessage(ctypes.byref(msg))
                _u32.DispatchMessageW(ctypes.byref(msg))
            try:
                while True:
                    what, args = self._q.get_nowait()
                    getattr(self, f"_do_{what}")(*args)
            except queue.Empty:
                pass
            except Exception as e:  # noqa: BLE001
                print(f"capas: {e}", flush=True)
            try:
                self._tick()
            except Exception as e:  # noqa: BLE001
                print(f"capas: {e}", flush=True)

    def _island_pos(self) -> tuple[int, int]:
        rect = wintypes.RECT()
        _u32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0)  # la pantalla principal sin la barra
        return round((rect.left + rect.right - ISLAND_W * self._scale) / 2), rect.top

    # ------------------------------------------------------------ caras (lo mismo que island.html en el Mac)
    def _caras(self) -> list[dict[str, Any]]:
        """Las caras de la fila: Jarvis (azul) si está con algo, los agentes, Jarvis sonriendo mientras dura su aviso
        y una gris por cada cosa que el jefe está repartiendo."""
        ms = time.time() * 1000
        caras: list[dict[str, Any]] = []
        if self._jarvis_task is not None:
            caras.append({"num": 1, "nombre": "Jarvis", "color": CYAN, "estado": "trabajando", "titulo": "",
                          "pensamiento": self._jarvis_task["label"], "inicio": self._jarvis_task["inicio"], "fin": 0,
                          "resultado": ""})
        caras += self._agents
        now = time.monotonic()
        if self._jarvis_task is None:
            caras += [{**n, "estado": "terminado"} for n in self._notices if n["num"] == 1 and n["until"] > now]
        caras += [{"num": -1 - i, "nombre": "Repartiendo", "color": "#3a3a3c", "estado": "pendiente", "titulo": "",
                   "pensamiento": "Lo estoy repartiendo…", "inicio": ms, "fin": 0} for i in range(self._pendientes)]
        return caras

    def _has_faces(self) -> bool:
        now = time.monotonic()
        return bool(self._agents or self._jarvis_task or self._pendientes or any(n["until"] > now for n in self._notices))

    def _show_agents(self) -> None:
        self._st["mode"] = "agents"
        self._hide_at = 0.0
        self.island_visible = True

    def _set_agents(self, lista: list[dict[str, Any]]) -> None:
        now = time.monotonic()
        nuevos = []
        for a in lista or []:
            a = dict(a)
            if a.get("estado") == "cancelada":
                a.update(estado="terminado", cancelada=True)
            num, antes = a["num"], self._prev_estado.get(a["num"])
            if a["estado"] == "terminado" and antes and antes != "terminado":  # recién acabado: aviso debajo
                self._notices = [n for n in self._notices if n["num"] != num] + [{**a, "until": now + 3}]
            self._prev_estado[num] = a["estado"]
            nuevos.append(a)
        vivos = {a["num"] for a in nuevos}
        self._prev_estado = {k: v for k, v in self._prev_estado.items() if k in vivos}
        self._agents = nuevos
        mode = self._st.get("mode")
        if mode == "listening" and nuevos:  # sigue escuchando, ahora con caras
            self._mic_on = True
            self._show_agents()
            return
        if self.island_visible and mode in ("listening", "speaking", "error"):
            return  # hablando o un error: las caras esperan su turno
        if mode == "thinking" and not nuevos:
            return  # Jarvis trabaja solo: sigue la isla de siempre, con su texto
        if self._has_faces():
            self._show_agents()
        elif mode == "agents":
            self._hide_island()

    def _recoger(self, soft: bool = False) -> None:
        """island.hide del Mac: con caras, lo que se recoge es lo de la voz y las caras siguen."""
        if self.equipo is not None:
            if self._mic_on:
                self._mic_on = False
                return
            if self._st.get("mode") == "agents":
                self._jarvis_task, self._pendientes = None, 0
                return
            self._jarvis_task = None  # lo de Jarvis solo iba en la isla de siempre: se recoge con ella
            if self._has_faces():
                self._show_agents()
                return
        if soft and self._hover:
            self._hide_at = time.monotonic() + 0.8
        else:
            self._hide_island()

    def _do_island(self, method: str, args: tuple) -> None:
        st, now = self._st, time.monotonic()
        quiet = ("level", "speaking", "finish", "hide", "jarvisDone", "vista", "mouse", "hover")
        if method in quiet and not self.island_visible:
            return
        if self.equipo is not None and self._do_island_equipo(method, args):
            return
        if method == "listen":
            st.update(mode="listening", label="Te escucho", color=CYAN, synthetic=False)
            st["levels"].extend([0.0] * BARS)
        elif method == "level":
            v = float(args[0]) if args else 0.0
            st["levels"].append(min(1.0, math.sqrt(max(0.0, v) / 0.06)))
            return
        elif method == "think":
            st.update(mode="thinking", label="Pensando…", color=CYAN)
        elif method == "tool":
            if st.get("mode") == "speaking":
                return
            st.update(mode="thinking", label=str(args[0]) if args else "Trabajando…", color=VIOLET)
        elif method == "pending":
            if not (args and args[0]):
                return
            st.update(mode="thinking", label="Un momento…", color=GREY)
        elif method == "answer":
            st.update(mode="speaking", label="", color=ORANGE, synthetic=False)
            st["levels"].extend([0.0] * BARS)
        elif method == "speaking":
            on = bool(args[0]) if args else False
            st["synthetic"] = on and not (len(args) > 1 and args[1])
            if not on:
                st["levels"].extend([0.0] * BARS)
            return
        elif method == "error":
            st.update(mode="error", label=str(args[0]) if args else "Error", color=RED)
            self._hide_at = now + 4
        elif method == "jarvisDone":
            if args and args[0]:
                st.update(mode="done", label=str(args[0]), color=GREEN)
                self._hide_at = now + 3
            return
        elif method == "finish":
            delay = (float(args[0]) if args and args[0] is not None else 1800) / 1000
            self._hide_at = now + delay
            return
        elif method == "hide":
            self._recoger(bool(args[0]) if args else False)
            return
        else:
            return  # vista, mouse…: no hay vista de pantallas en Windows; el ratón lo mira _tick
        if method not in ("error",):
            self._hide_at = 0.0
        self.island_visible = True

    def _do_island_equipo(self, method: str, args: tuple) -> bool:
        """Con equipo, lo que cambia respecto a la isla de voz (island.html del Mac). True si ya está hecho; False:
        sigue como siempre (la isla de voz)."""
        now, ms = time.monotonic(), time.time() * 1000
        mode = self._st.get("mode")
        if method == "agents":
            self._set_agents(list(args[0]) if args and args[0] else [])
            return True
        if method == "listen":
            if not self._has_faces():
                return False
            self._mic_on = True
            self._st["levels"].extend([0.0] * BARS)
            self._show_agents()
            return True
        if method in ("think", "tool"):
            if method == "tool" and mode == "speaking":
                return True
            self._mic_on = False
            inicio = self._jarvis_task["inicio"] if self._jarvis_task else ms
            label = "Pensando" if method == "think" else (str(args[0]) if args else "Trabajando…")
            self._jarvis_task = {"label": label, "inicio": inicio}
            if self._agents or self._pendientes:
                self._show_agents()  # con agentes: su cara azul entre las demás
                return True
            return False  # Jarvis solo: la isla de siempre, con lo que está haciendo escrito («Abriendo…»)
        if method == "pending":
            self._mic_on = False
            self._pendientes = max(0, self._pendientes + (1 if args and args[0] else -1))
            if self._has_faces():
                self._show_agents()
            elif mode == "agents":
                self._hide_island()
            return True
        if method == "jarvisDone":  # sonríe 3 s con lo que ha hecho
            if mode != "agents":  # estaba solo (la isla de siempre): acaba como siempre
                self._jarvis_task = None
                return False
            text = str(args[0]) if args and args[0] else ""
            if self._jarvis_task is not None and text:
                self._notices = [n for n in self._notices if n["num"] != 1] + [{
                    "num": 1, "nombre": "Jarvis", "color": CYAN, "estado": "terminado", "titulo": "",
                    "resultado": text, "inicio": self._jarvis_task["inicio"], "fin": ms, "until": now + 3}]
            self._jarvis_task = None
            return True
        if method == "answer":  # responde en voz: con caras no cambia nada
            return mode == "agents" or bool(self._agents or self._pendientes)
        if method == "error":
            self._mic_on, self._jarvis_task = False, None
            return False
        if method == "finish":
            return mode == "agents"  # con caras se recoge sola cuando no queda ninguna
        return False

    def _hide_island(self) -> None:
        self.island_visible = False
        self._hover = False
        self._mic_on, self._hover_num, self._sure = False, None, None
        self._st.update(mode="hidden", hover=False, hover_x=False)
        self._hide_at = 0.0
        if self._isl:
            self._isl.hide()
        threading.Thread(target=self.annotate, args=("clear", {}), daemon=True).start()  # fuera también las marcas

    def _do_through(self, on: bool) -> None:
        if self._isl is None:
            return
        if on:
            self._through_until = time.monotonic() + 30
            self._isl.set_click_through(True)
        else:
            self._through_until = time.monotonic() + 0.4  # tras el clic, un momento más (lo que tarda en llegar)

    def _do_mark(self, kind: str, data: dict[str, Any]) -> None:
        now = time.monotonic()
        if kind == "clear":
            if self._mk is not None:
                self._anim = {"type": "fade", "t0": now, "dur": 0.6, "mk": self._mk}
            self._mk = None
            return
        if kind == "box":
            self._mk = {"kind": "box", "x": data["x"], "y": data["y"], "w": data["w"], "h": data["h"],
                        "label": data.get("label", "")}
            self._anim = {"type": "fadein", "t0": now, "dur": 0.2, "mk": self._mk}
            return
        p = wintypes.POINT()
        _u32.GetCursorPos(ctypes.byref(p))  # sale de donde está tu ratón, como en el Mac
        tx, ty = float(data["x"]), float(data["y"])
        final = {"kind": {"click": "tap", "point": "point", "move": "plane"}.get(kind, "point"), "x": tx, "y": ty,
                 "label": data.get("label", "") if kind == "point" else ""}
        self._mk = final if kind == "point" else None
        self._anim = {"type": "fly", "t0": now, "dur": 0.6, "from": (float(p.x), float(p.y)), "mk": final}

    def _tick_agents(self, px: float, py: float, mine: bool, now: float) -> bool:
        """Pone al día las caras y a cuál apunta el ratón (px, py: píxeles dentro de la ventana). ¿Está encima?"""
        st, s = self._st, self._scale
        caras = self._caras()
        st.update(faces=caras, mic=self._mic_on, notice=self._notices[-1] if self._notices else None)
        lx, ly = px / s, py / s
        num = None if mine else face_at(st, lx, ly)
        if num is not None:
            self._hover_num, self._hover_left = num, 0.0
        elif self._hover_num is not None:
            st["hover_num"] = self._hover_num
            box = agents_layout(st)["card_box"]
            if box is not None and box[0] <= lx <= box[2] and box[1] - 8 <= ly <= box[3]:
                self._hover_left = 0.0  # en su ficha: sigue abierta
            elif not self._hover_left:
                self._hover_left = now
            elif now - self._hover_left > 0.25:  # un momento de gracia para bajar de la cara a la ficha
                self._hover_num, self._hover_left = None, 0.0
        if self._hover_num is not None and not any(a["num"] == self._hover_num for a in caras):
            self._hover_num = None
        if self._sure is not None and self._sure != self._hover_num:
            self._sure = None  # el «¿seguro?» solo vale mientras sigues encima de esa cara
        st.update(hover_num=self._hover_num, sure=self._sure)
        lay = agents_layout(st)
        x0, y0, x1, y1 = lay["pill"]
        on = x0 - 8 <= lx <= x1 + 8 and y0 - 8 <= ly <= y1 + 8
        if lay["card_box"] is not None:
            cx0, cy0, cx1, cy1 = lay["card_box"]
            on = on or (cx0 <= lx <= cx1 and cy0 - 8 <= ly <= cy1)
        return on and not mine

    def _rescale(self) -> None:
        """La escala de verdad (125 %, 150 %…), mirada en la ventana de la isla: GetDpiForSystem se pide al crear las
        capas, antes de que pywebview haga a Jarvis consciente de la escala, y daba 100 %: la isla salía pequeña."""
        with contextlib.suppress(Exception):
            if self._isl is not None and (dpi := _u32.GetDpiForWindow(self._isl.hwnd)):
                self._scale = dpi / 96

    def _tick(self) -> None:
        now = time.monotonic()
        self._rescale()
        s = self._scale
        # isla
        if self.island_visible and self._isl is not None:
            if self._hide_at and now >= self._hide_at:
                if self._hover:
                    self._hide_at = now + 0.8
                else:
                    self._hide_at = 0.0
                    self._recoger()  # con caras, al acabar un error vuelven las caras
            if self.island_visible and self._st.get("mode") == "agents":
                self._notices = [n for n in self._notices if n["until"] > now]
                if not self._has_faces() and not self._mic_on:
                    self._hide_island()
            if self.island_visible:
                p = wintypes.POINT()
                _u32.GetCursorPos(ctypes.byref(p))
                ix, iy = self._island_pos()
                from . import tools
                mine = now < self._through_until or time.time() < tools.synthetic_mouse_until
                if self._st.get("mode") == "agents":
                    hover = self._tick_agents(p.x - ix, p.y - iy, mine, now)
                else:
                    x0, y0, x1, y1 = pill_rect(self._st, s)
                    hover = not mine and ix + x0 - 8 <= p.x <= ix + x1 + 8 and iy + y0 - 8 <= p.y <= iy + y1 + 8
                self._hover = hover
                self._st.update(hover=hover, hover_x=hover and self._st.get("mode") != "agents"
                                and island_x_hit(self._st, p.x - ix, p.y - iy, s))
                if not mine and self._through_until and now >= self._through_until:
                    self._through_until = 0.0
                    self._isl.set_click_through(False)
                if self._st.get("mode") == "agents":
                    self._isl.paint(render_agents(self._st, s, now), ix, iy)
                else:
                    self._isl.paint(render_island(self._st, s, now), ix, iy)
        # señalador
        a = self._anim
        if a is None:
            return
        k = min(1.0, (now - a["t0"]) / a["dur"])
        mk = dict(a["mk"])
        if a["type"] == "fly":
            fx, fy = a["from"]
            e = 1 - (1 - k) ** 3  # frena al llegar
            mk["angle"] = math.atan2(mk["y"] - fy, mk["x"] - fx) if (mk["x"], mk["y"]) != (fx, fy) else math.pi / 4
            if k < 1:
                mk.update(x=fx + (mk["x"] - fx) * e, y=fy + (mk["y"] - fy) * e, kind="plane", label="")
            elif mk["kind"] == "tap":  # al llegar, el pulso del clic
                pk = min(1.0, (now - a["t0"] - a["dur"]) / 0.45)
                mk["ring"] = pk
                if pk >= 1:
                    self._anim = {"type": "fade", "t0": now, "dur": 0.3, "mk": {**mk, "kind": "plane", "ring": None}}
            elif mk["kind"] == "plane":
                self._anim = {"type": "fade", "t0": now + 0.6, "dur": 0.4, "mk": mk}
            else:
                self._anim = None
        elif a["type"] == "fadein":
            mk["alpha"] = k
            if k >= 1:
                self._anim = None
        elif a["type"] == "fade":
            mk["alpha"] = max(0.0, 1 - max(0.0, k))
            if k >= 1:
                self._anim = None
                if self._mk is None:
                    self._ptr.hide()
                return
        img, x, y = render_pointer(mk, s)
        self._ptr.paint(img, x, y)

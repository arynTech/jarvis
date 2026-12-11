"""Sacar un sitio de un mensaje: un enlace de Google Maps, Apple Maps, Waze u OpenStreetMap, unas coordenadas
escritas o una dirección. Lo usa whatsapp.ultima_ubicacion para «llévame a la ubicación que me ha mandado Ane», que
abre Waze en el iPhone (mando.py /ubicacion → Estado/Navegar.swift).

Devuelve {lat, lon} cuando el sitio trae coordenadas EXACTAS y {q} (nombre y/o dirección) cuando no: entonces el
iPhone lo busca con los mapas de Apple (y si no, Waze). Nunca se inventan coordenadas: el «@lat,lon» de un enlace
de Google que no es de un sitio es solo hacia dónde miraba el mapa, y la página de Google Maps sin sitio resuelto
centra en tu zona (el centro sale igual para la Puerta del Sol que para el Guggenheim: probado el 10-12-2026).

Por orden, lo más fiable primero:
- Google: «!3dLAT!4dLON» (el sitio exacto), «q=/query=/ll=/daddr=/destination=» con coordenadas, «/maps/place/
  NOMBRE/@lat,lon» (el mapa centrado en ese sitio), «/maps/@lat,lon» (un punto suelto); si no hay coordenadas, el
  texto de «q=» o de «/maps/place|search/…» (nombre y dirección, como en los enlaces de compartir del móvil:
  maps.app.goo.gl → maps.google.com/?q=Cafetería X, Calle Y 3, 28001 Madrid&ftid=…).
- Apple: «coordinate=», «ll=», «daddr=», «q=» con coordenadas; si no, «address=», «name=»/«q=».
- Waze: «ll=», «latlng=», el geohash de «waze.com/ul/h…», «q=».
- OpenStreetMap: «mlat/mlon» o «#map=z/lat/lon».
- Los enlaces cortos (maps.app.goo.gl, goo.gl/maps, maps.apple/p, g.co…) se abren siguiendo sus redirecciones
  (sin cargar la página: solo la cabecera Location).
"""
from __future__ import annotations

import re
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import parse_qs, unquote, unquote_plus, urljoin, urlparse

_URL = re.compile(r"https?://[^\s<>\"'«»]+", re.I)
_DEC = r"[-+]?\d{1,3}\.\d+"
_PAR = re.compile(rf"^\s*(?:loc:\s*)?({_DEC})\s*,\s*({_DEC})\s*$")
# Coordenadas sueltas en un texto («43.0637, -2.4772»): con al menos 4 decimales, para no confundir precios u horas
_PAR_TEXTO = re.compile(r"(?<![\d.])([-+]?\d{1,2}\.\d{4,})\s*,\s*([-+]?\d{1,3}\.\d{4,})(?![\d.])")
# 43°03'49.3"N 2°28'38.1"W (como las copia Google Maps)
_DMS = re.compile(r"(\d{1,2})\s*°\s*(\d{1,2})\s*['′]\s*(\d{1,2}(?:[.,]\d+)?)\s*(?:\"|″|'')?\s*([NS])[\s,]+"
                  r"(\d{1,3})\s*°\s*(\d{1,2})\s*['′]\s*(\d{1,2}(?:[.,]\d+)?)\s*(?:\"|″|'')?\s*([EWO])", re.I)
_CORTOS = ("maps.app.goo.gl", "goo.gl", "g.co", "maps.apple", "apple.co", "bit.ly", "t.co", "tinyurl.com", "waze.to")
# Una dirección escrita, sin enlace: «Calle Mayor 3, Logroño», «C/ Gran Vía, 10», «Carrer de Mallorca 3»,
# «… 28001 Madrid». Estricta a propósito: en los chats hay muchos números («cierra en 20180») y muchas calles
# dichas de pasada («en la calle del zepelín hay 2 bares»); tiene que haber un nombre propio (mayúscula) y el número
# del portal, o un código postal español seguido del pueblo.
_NOMBRE = r"[A-ZÁÉÍÓÚÑÜ][\wÁÉÍÓÚÑÜáéíóúñü'.·-]*(?:\s+(?:de|del|de\s+la|de\s+los|de\s+las|la|el|y|[A-ZÁÉÍÓÚÑÜ][\wÁÉÍÓÚÑÜáéíóúñü'.·-]*)){0,5}"
_CALLE = re.compile(r"\b(?:[Cc]alle|C/|[Aa]vda\.?|[Aa]venida|[Aa]v\.|[Pp]laza|[Pp]za\.?|[Pp]aseo|P[ºo]\.?|[Cc]amino|"
                    r"[Cc]arretera|[Cc]tra\.?|[Rr]onda|[Tt]raves[ií]a|[Gg]lorieta|[Uu]rbanizaci[oó]n|[Pp]ol[ií]gono|"
                    r"[Bb]arrio)\s+(?:de\s+(?:la\s+|los\s+|las\s+)?|del\s+)?" + _NOMBRE + r"\s*,?\s*(?:n[ºo°.]?\s*)?\d{1,4}\b"
                    r"|" + _NOMBRE + r"\s+(?:[Kk]alea|[Kk]alea,|[Ee]torbidea|[Bb]idea|[Pp]asealekua|[Ee]nparantza|"
                    r"[Pp]laza|[Aa]uzoa|[Hh]iribidea)\s*,?\s*(?:z\.?\s*)?\d{1,4}\b")
_CP = re.compile(r"\b(?:0[1-9]|[1-4]\d|5[0-2])\d{3}\s+[A-ZÁÉÍÓÚÑ][a-záéíóúñ]{2,}")
_GEOHASH = "0123456789bcdefghjkmnpqrstuvwxyz"


def _ok(lat: float, lon: float) -> bool:
    return -90 <= lat <= 90 and -180 <= lon <= 180 and not (abs(lat) < 1e-6 and abs(lon) < 1e-6)


def _coords(valor: str) -> tuple[float, float] | None:
    m = _PAR.match(unquote_plus(valor or ""))
    if not m:
        return None
    lat, lon = float(m.group(1)), float(m.group(2))
    return (lat, lon) if _ok(lat, lon) else None


def _sitio(lat: float, lon: float, fuente: str, nombre: str = "") -> dict[str, Any]:
    d: dict[str, Any] = {"lat": round(lat, 7), "lon": round(lon, 7), "fuente": fuente}
    if nombre:
        d["nombre"] = nombre
    return d


def _texto(q: str, fuente: str) -> dict[str, Any] | None:
    q = re.sub(r"\s+", " ", unquote_plus(q or "")).strip(" ,")
    if not q or len(q) < 3:
        return None
    return {"q": q[:300], "fuente": fuente}


def geohash(h: str) -> tuple[float, float] | None:
    """El centro de un geohash (waze.com/ul/hu8xyz…: lo que va tras la «h»)."""
    lat, lon, par = [-90.0, 90.0], [-180.0, 180.0], True
    for c in h.lower():
        i = _GEOHASH.find(c)
        if i < 0:
            return None
        for bit in (16, 8, 4, 2, 1):
            rango = lon if par else lat
            mitad = (rango[0] + rango[1]) / 2
            rango[0 if i & bit else 1] = mitad
            par = not par
    return (lat[0] + lat[1]) / 2, (lon[0] + lon[1]) / 2


def coordenadas_en_texto(texto: str) -> tuple[float, float] | None:
    m = _PAR_TEXTO.search(texto or "")
    if m:
        lat, lon = float(m.group(1)), float(m.group(2))
        if _ok(lat, lon):
            return lat, lon
    m = _DMS.search(texto or "")
    if m:
        g = [x.replace(",", ".") for x in m.groups()]
        lat = (float(g[0]) + float(g[1]) / 60 + float(g[2]) / 3600) * (-1 if g[3].upper() == "S" else 1)
        lon = (float(g[4]) + float(g[5]) / 60 + float(g[6]) / 3600) * (-1 if g[7].upper() in ("W", "O") else 1)
        if _ok(lat, lon):
            return lat, lon
    return None


def parece_direccion(texto: str) -> bool:
    t = (texto or "").strip()
    if not t or len(t) > 150 or t.count("\n") > 3 or _URL.search(t):
        return False
    return bool(_CALLE.search(t) or _CP.search(t))


def solo_direccion(texto: str) -> str:
    """De «Esta es la ubicación: Nagusia kalea 6» solo «Nagusia kalea 6» (lo de delante confunde al buscarlo);
    sigue hasta el final de la línea («…, Logroño») y añade la siguiente si es la del código postal."""
    t = texto.strip()
    if m := _CALLE.search(t):
        fin = t.find("\n", m.end())
        trozo = t[m.start(): fin if fin >= 0 else len(t)]
        if fin >= 0 and (sig := t[fin + 1:].split("\n", 1)[0]) and _CP.search(sig):
            trozo += ", " + sig.strip()
        return trozo.strip(" ,.")
    return re.sub(r"\s*\n\s*", ", ", t).strip(" ,.")


# ---------------------------------------------------------------- enlaces

class _SinSeguir(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a: Any, **k: Any) -> None:  # noqa: ANN401
        return None


def _siguiente(url: str) -> str | None:
    """A dónde redirige un enlace corto (solo la cabecera: no se carga la página)."""
    pet = urllib.request.Request(url, method="GET", headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "es-ES"})
    try:
        with urllib.request.build_opener(_SinSeguir).open(pet, timeout=6) as r:
            return r.headers.get("Location")
    except urllib.error.HTTPError as e:
        return e.headers.get("Location") if 300 <= e.code < 400 else None
    except (urllib.error.URLError, OSError, ValueError):
        return None


def _es_corto(host: str, path: str) -> bool:
    host = host.removeprefix("www.")
    if host == "goo.gl":
        return path.startswith("/maps") or path.startswith("/app/maps")
    return host in _CORTOS or (host.endswith("waze.com") and path.startswith("/ul/") and not path.startswith("/ul/h"))


def de_url(url: str, resolver: bool = True, _saltos: int = 0) -> dict[str, Any] | None:
    """El sitio de un enlace de mapas, o None si no es de mapas o no se saca nada fiable."""
    url = url.strip().rstrip(".,;:!?)»\"'")
    p = urlparse(url)
    host, path = p.netloc.lower().split("@")[-1].split(":")[0], unquote(p.path)
    if not host:
        return None
    if _es_corto(host, path):
        if not resolver or _saltos >= 5:
            return None
        destino = _siguiente(url)
        return de_url(urljoin(url, destino), resolver, _saltos + 1) if destino else None
    q = {k.lower(): v[0] for k, v in parse_qs(p.query, keep_blank_values=False).items() if v}
    google = ("google." in host and ("/maps" in path or host.startswith("maps."))) or host == "maps.google.com"
    apple = host in ("maps.apple.com", "maps.apple")
    if google:
        if m := re.search(r"!3d(-?\d+\.\d+)!4d(-?\d+\.\d+)", url):
            lat, lon = float(m.group(1)), float(m.group(2))
            nombre = re.search(r"/maps/place/([^/@]+)", path)
            if _ok(lat, lon):
                return _sitio(lat, lon, "google", unquote_plus(nombre.group(1)) if nombre else "")
        for k in ("q", "query", "daddr", "destination", "ll", "center", "sll"):
            if (c := _coords(q.get(k, ""))) is not None:
                return _sitio(*c, "google")
        if "/maps/dir/" in path:  # /maps/dir/Origen/Destino/@… : el último tramo es el destino
            tramos = [t for t in path.split("/maps/dir/", 1)[1].split("/") if t and not t.startswith(("@", "data="))]
            if tramos:
                ultimo = tramos[-1]
                return (_sitio(*c, "google") if (c := _coords(ultimo)) else _texto(ultimo, "google"))
        lugar = re.search(r"/maps/place/([^/]+)/@(-?\d+\.\d+),(-?\d+\.\d+)", path)
        if lugar and _ok(float(lugar.group(2)), float(lugar.group(3))):
            # El mapa centrado en ese sitio (sin !3d!4d): es el sitio, con unos metros de margen
            return _sitio(float(lugar.group(2)), float(lugar.group(3)), "google", unquote_plus(lugar.group(1)))
        for k in ("q", "query", "daddr", "destination"):
            if q.get(k) and (t := _texto(q[k].removeprefix("loc:"), "google")):
                return t
        if m := re.search(r"/maps/(?:place|search)/([^/@]+)", path):
            if c := _coords(m.group(1)):
                return _sitio(*c, "google")
            return _texto(m.group(1), "google")
        if m := re.search(r"/maps/@(-?\d+\.\d+),(-?\d+\.\d+)", path):
            if _ok(float(m.group(1)), float(m.group(2))):
                return _sitio(float(m.group(1)), float(m.group(2)), "google")
        return None
    if apple:
        nombre = unquote_plus(q.get("name") or q.get("q") or "")
        for k in ("coordinate", "ll", "daddr", "q", "sll"):
            if (c := _coords(q.get(k, ""))) is not None:
                return _sitio(*c, "apple", "" if _coords(nombre) else nombre)
        for k in ("address", "daddr", "q", "name"):
            if q.get(k) and (t := _texto(q[k], "apple")):
                return t
        return None
    if host.endswith("waze.com") or host == "waze":
        for k in ("ll", "latlng", "to"):
            if (c := _coords(q.get(k, "").removeprefix("ll.").replace("%2C", ","))) is not None:
                return _sitio(*c, "waze")
        if m := re.match(r"/ul/h([0-9b-hjkmnp-z]{5,12})", path):
            if c := geohash(m.group(1)):
                return _sitio(*c, "waze")
        if q.get("q"):
            return _texto(q["q"], "waze")
        return None
    if "openstreetmap.org" in host or host == "osm.org":
        if q.get("mlat") and q.get("mlon"):
            if c := _coords(f"{q['mlat']},{q['mlon']}"):
                return _sitio(*c, "osm")
        if m := re.search(r"map=\d+/(-?\d+\.\d+)/(-?\d+\.\d+)", p.fragment):
            if c := _coords(f"{m.group(1)},{m.group(2)}"):
                return _sitio(*c, "osm")
        return None
    if host.startswith("geo") or url.startswith("geo:"):
        return None
    return None


def de_mensaje(texto: str, lat: float | None = None, lon: float | None = None, resolver: bool = True,
               direcciones: bool = True) -> dict[str, Any] | None:
    """El sitio de un mensaje de WhatsApp: su ubicación (tipo 5: lat/lon), un enlace de mapas, coordenadas escritas
    o (si `direcciones`) una dirección. None si no hay ninguno."""
    if lat is not None and lon is not None and _ok(float(lat), float(lon)):
        return _sitio(float(lat), float(lon), "whatsapp")
    texto = texto or ""
    if geo := re.search(r"\bgeo:(-?\d+\.\d+),(-?\d+\.\d+)", texto):
        if _ok(float(geo.group(1)), float(geo.group(2))):
            return _sitio(float(geo.group(1)), float(geo.group(2)), "geo")
    for url in _URL.findall(texto):
        if sitio := de_url(url, resolver):
            # El texto que acompaña al enlace (Google pone el nombre del sitio delante) sirve de nombre
            resto = _URL.sub("", texto).strip(" \n,.-:")
            if "nombre" not in sitio and resto and len(resto) < 120 and "q" not in sitio:
                sitio["nombre"] = resto
            return sitio
    if c := coordenadas_en_texto(texto):
        return _sitio(*c, "texto")
    if direcciones and parece_direccion(texto):
        return _texto(solo_direccion(texto), "texto")
    return None

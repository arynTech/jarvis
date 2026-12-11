"""Pruebas de jarvis/ubicaciones.py: qué sitio saca de cada forma de mandar una ubicación (sin Claude ni WhatsApp).

    .venv/bin/python pruebas/probar_ubicaciones.py          # sin red: los enlaces largos, coordenadas, direcciones
    .venv/bin/python pruebas/probar_ubicaciones.py --red    # además abre enlaces cortos de verdad (maps.app.goo.gl)

Cada caso dice qué tiene que salir: coordenadas (con 1 m de margen), un texto para buscar, o nada. Lo importante es
que nunca salgan coordenadas que no son las del sitio (p. ej. el «@» de un mapa sin sitio o el centro de tu zona).
"""
from __future__ import annotations

import math
import sys

from jarvis.ubicaciones import de_mensaje, de_url, geohash, parece_direccion

C = "coords"
Q = "texto"
NADA = "nada"


def metros(a: tuple[float, float], b: tuple[float, float]) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(h))


CASOS: list[tuple[str, str, object]] = [
    # --- Google Maps
    ("https://www.google.com/maps/place/Museo+Guggenheim+Bilbao/@43.2686,-2.9340,17z/data=!3m1!4b1!4m6!3m5!1s0xd4e4fe8a8c5c3:0x1!8m2!3d43.2686899!4d-2.9340133!16s",
     C, (43.2686899, -2.9340133)),  # !3d!4d manda sobre el @ (el @ es el mapa)
    ("https://www.google.com/maps/place/Museo+Guggenheim/@43.2690,-2.9350,15z", C, (43.2690, -2.9350)),
    ("https://www.google.com/maps?q=43.2630,-2.9350", C, (43.2630, -2.9350)),
    ("https://maps.google.com/?q=loc:43.2630,-2.9350", C, (43.2630, -2.9350)),
    ("https://www.google.com/maps/search/?api=1&query=43.2630%2C-2.9350", C, (43.2630, -2.9350)),
    ("https://www.google.com/maps/dir/?api=1&destination=43.2630,-2.9350", C, (43.2630, -2.9350)),
    ("https://www.google.com/maps/dir/Bilbao/40.4169,-3.7035/@43.1,-2.7,10z", C, (40.4169, -3.7035)),
    ("https://www.google.com/maps/dir/Bilbao/Donostia/@43.1,-2.5,10z", Q, "Donostia"),
    ("https://maps.google.com/?q=Cafeter%C3%ADa+La+Esquina,+Calle+del+Carmen,+3,+Centro,+28013+Madrid,+Espa%C3%B1a&ftid=0xd4fd795648331af:0x7818e34a01b8bd7a&entry=gps",
     Q, "Cafetería La Esquina, Calle del Carmen, 3, Centro, 28013 Madrid, España"),
    ("https://www.google.com/maps/search/Bar+Txikito+Bilbao/@43.25,-2.92,14z", Q, "Bar Txikito Bilbao"),
    ("https://www.google.com/maps/@43.2630,-2.9350,15z", C, (43.2630, -2.9350)),
    ("https://www.google.com/maps/search/?api=1&query=Plaza+Moyua+Bilbao", Q, "Plaza Moyua Bilbao"),
    ("https://www.google.es/maps/place/Kursaal/@43.3245,-1.9790,17z/data=!4m2!3m1!1s0x0:0x0!8m2!3d43.3244!4d-1.9787", C, (43.3244, -1.9787)),
    ("https://www.google.com/search?q=tiempo+bilbao", NADA, None),  # Google, pero no Maps
    # --- Apple Maps
    ("https://maps.apple.com/?ll=43.2630,-2.9350&q=Plaza%20Moyua", C, (43.2630, -2.9350)),
    ("https://maps.apple.com/place?coordinate=43.2630,-2.9350&name=Plaza%20Moyua&address=Plaza%20Moyua,%20Bilbao", C, (43.2630, -2.9350)),
    ("https://maps.apple.com/?address=Gran%20V%C3%ADa%2010,%2048001%20Bilbao", Q, "Gran Vía 10, 48001 Bilbao"),
    ("https://maps.apple.com/?daddr=40.4169,-3.7035", C, (40.4169, -3.7035)),
    ("https://maps.apple.com/?q=40.4169,-3.7035", C, (40.4169, -3.7035)),
    ("https://maps.apple.com/?q=Mercado%20de%20la%20Ribera", Q, "Mercado de la Ribera"),
    # --- Waze
    ("https://waze.com/ul?ll=43.2630,-2.9350&navigate=yes", C, (43.2630, -2.9350)),
    ("https://www.waze.com/ul?ll=43.2630%2C-2.9350&navigate=yes&zoom=17", C, (43.2630, -2.9350)),
    ("https://ul.waze.com/ul?place=ChIJ&ll=40.41690000%2C-3.70350000&navigate=yes", C, (40.4169, -3.7035)),
    ("https://waze.com/ul?q=Plaza%20Moyua%20Bilbao", Q, "Plaza Moyua Bilbao"),
    # --- OpenStreetMap
    ("https://www.openstreetmap.org/?mlat=43.2630&mlon=-2.9350#map=17/43.2630/-2.9350", C, (43.2630, -2.9350)),
    ("https://www.openstreetmap.org/#map=17/43.26300/-2.93500", C, (43.2630, -2.9350)),
    # --- no son mapas
    ("https://www.youtube.com/watch?v=abc", NADA, None),
    ("https://acrobat.adobe.com/id/urn:aaid:sc:EU:57738733", NADA, None),
]

MENSAJES: list[tuple[str, tuple[float, float] | None, str, object]] = [
    ("", (40.4169, -3.7035), C, (40.4169, -3.7035)),  # ubicación de WhatsApp (tipo 5)
    ("Cafetería La Esquina\nhttps://maps.google.com/?q=Cafeter%C3%ADa+La+Esquina,+Calle+del+Carmen,+3,+28013+Madrid", None,
     Q, "Cafetería La Esquina, Calle del Carmen, 3, 28013 Madrid"),
    ("Mira, aquí: https://www.google.com/maps/place/X/@43.2630,-2.9350,17z/data=!3d43.2631!4d-2.9351.", None, C, (43.2631, -2.9351)),
    ("43.263012, -2.935018", None, C, (43.263012, -2.935018)),
    ("Estoy en 43.2630, -2.9350 ven", None, C, (43.2630, -2.9350)),
    ("43°15'46.8\"N 2°56'06.1\"W", None, C, (43.263, -2.9350278)),
    ("Calle Mayor 3, Logroño", None, Q, "Calle Mayor 3, Logroño"),
    ("Nagusia Kalea 3, 28013 Madrid", None, Q, "Nagusia Kalea 3, 28013 Madrid"),
    ("geo:43.2630,-2.9350?q=Bilbao", None, C, (43.2630, -2.9350)),
    ("C/ Gran Vía, 10, Bilbao", None, Q, "C/ Gran Vía, 10, Bilbao"),
    ("Avenida de la Libertad 21", None, Q, "Avenida de la Libertad 21"),
    ("Estamos en Plaza Nueva 4", None, Q, "Plaza Nueva 4"),
    ("48001 Bilbao", None, Q, "48001 Bilbao"),
    ("Esta es la ubicación: Nagusia kalea 6", None, Q, "Nagusia kalea 6"),
    ("Av. de l'Altet\n03195 Elx, España", None, Q, "Av. de l'Altet, 03195 Elx, España"),
    ("Calle Mayor 3\n26001 Logroño", None, Q, "Calle Mayor 3, 26001 Logroño"),
    ("En la calle del zepelin hay 2 bares mas", None, NADA, None),
    ("Yo creo que cerrará en 20188", None, NADA, None),
    ("Ibex 19348", None, NADA, None),
    ("Con la primera ya he ganado más de 30000, ya tengo ganas", None, NADA, None),
    ("Bazkarixa 22 santotos\n- Haimar\n- plaza\n- Jon", None, NADA, None),
    ("Nos vemos a las 20.30", None, NADA, None),
    ("Me debes 12.50, 3.20 del café", None, NADA, None),
    ("jajaja vale", None, NADA, None),
    ("Mañana a las 10", None, NADA, None),
]


def comprobar(nombre: str, sale: dict | None, tipo: str, esperado: object) -> bool:
    if tipo == NADA:
        ok = sale is None
    elif tipo == C:
        ok = bool(sale) and "lat" in sale and metros((sale["lat"], sale["lon"]), esperado) < 1.0  # type: ignore[arg-type]
    else:
        ok = bool(sale) and sale.get("q") == esperado
    print(("  ok  " if ok else "  MAL ") + nombre[:95] + ("" if ok else f"\n        sale {sale}, quería {tipo} {esperado}"))
    return ok


def main() -> int:
    bien = total = 0
    print("Enlaces:")
    for url, tipo, esperado in CASOS:
        total += 1
        bien += comprobar(url, de_url(url, resolver=False), tipo, esperado)
    print("Mensajes:")
    for texto, latlon, tipo, esperado in MENSAJES:
        total += 1
        sale = de_mensaje(texto, *(latlon or (None, None)), resolver=False)
        bien += comprobar(repr(texto) + (f" + {latlon}" if latlon else ""), sale, tipo, esperado)
    print("Geohash (waze.com/ul/h…):")
    total += 1
    g = geohash("ezs42")  # el ejemplo de siempre: 42.605, -5.603
    bien += comprobar("ezs42", {"lat": g[0], "lon": g[1]} if g else None, C, (42.60498046875, -5.60302734375))
    total += 1
    bien += comprobar("dirección sin número no", {"q": "x"} if parece_direccion("la calle está cortada") else None, NADA, None)
    if "--red" in sys.argv:
        print("Enlaces cortos de verdad (red):")
        for url, tipo, esperado in [
            ("https://maps.app.goo.gl/YCvNnxAJLa3tnvFP9?g_st=iw", Q,
             "Cafetería La Esquina, Calle del Carmen, 3, Centro, 28013 Madrid, España"),
        ]:
            total += 1
            bien += comprobar(url, de_url(url), tipo, esperado)
    print(f"\n{bien}/{total} bien")
    return 0 if bien == total else 1


if __name__ == "__main__":
    sys.exit(main())

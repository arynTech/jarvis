"""Spotify por su API oficial (Spotify Connect): poner y controlar música en el Spotify del iPhone (o del Mac).

Por qué así: iOS no deja que una app maneje otra, pero Spotify sí deja que su API mande la música a cualquier
aparato donde esté abierto Spotify («Connect»). Hace falta Premium y una «app» propia en developer.spotify.com
(modo desarrollo, solo para su dueño). Se entra con PKCE: Jarvis no tiene ni contraseña ni secreto de cliente;
el permiso que da Spotify (refresh token) va al Llavero, nunca a un archivo.

Enlazar (una vez): `python -m jarvis.spotify --enlazar <client_id>`.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import subprocess
import sys
import threading
import time
import unicodedata
import webbrowser
from difflib import SequenceMatcher
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Callable
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from .config import DATA_DIR, keychain

SERVICIO = "jarvis-spotify-refresh"
AJUSTES = DATA_DIR / "spotify.json"  # solo el client_id (no es secreto)
PUERTO = 8899
REDIRECCION = f"http://127.0.0.1:{PUERTO}/callback"  # Spotify acepta http solo con 127.0.0.1, no con localhost
PERMISOS = ("user-read-playback-state user-modify-playback-state user-read-currently-playing "
            "playlist-read-private playlist-read-collaborative")
API = "https://api.spotify.com/v1"

_lock = threading.Lock()
_acceso: dict[str, Any] = {"token": "", "caduca": 0.0}

# Quién abre Spotify en el iPhone cuando no está entre los aparatos (lo pone mando.py: un evento a la app)
abrir_en_movil: Callable[[], None] | None = None

_ESTILOS = {"rock", "pop", "jazz", "reggaeton", "regueton", "clasica", "musica clasica", "lofi", "lo fi", "techno",
            "tecno", "rap", "trap", "hip hop", "flamenco", "indie", "metal", "salsa", "bachata", "house", "blues",
            "chill", "relajante", "musica relajante", "electronica", "punk", "funk", "soul", "country", "k pop",
            "kpop", "cumbia", "merengue", "rumba", "pop espanol", "rock espanol", "heavy", "reggae", "dance", "edm",
            "navidad", "villancicos", "musica para estudiar", "para estudiar", "para dormir", "para concentrarse"}
_EN_MAC = re.compile(r"\s*\b(?:en|desde) (?:el )?(?:ordenador|mac|pc|portatil|altavoz del mac)\b")
_EN_MOVIL = re.compile(r"\s*\b(?:en|desde) (?:el |mi )?(?:movil|iphone|telefono)\b")

# Los mandos de siempre dichos sin más (ya normalizados: sin tildes ni signos). Van antes que music.parse_command,
# que con «reproduce la música» buscaría una canción llamada «la música»: aquí es darle al play a lo que había.
_MUSICA = r"(?:la |el )?(?:musica|cancion|tema|spotify)"
_MANDOS = [
    ("seguir", re.compile(rf"^(?:(?:reproduce|pon|dale(?: a)?|continua|reanuda|vuelve a poner|sigue con|quita la pausa a)"
                          rf" {_MUSICA}|dale(?: al)? play|(?:pulsa |dale )?play|reanuda(?:la)?|continua|quita la pausa)$")),
    ("pausa", re.compile(rf"^(?:(?:para|pausa|deten|quita|apaga|calla) {_MUSICA}|pausa(?:la)?|stop)$")),
    ("siguiente", re.compile(r"^(?:(?:pasa|salta|pon|cambia|ve)(?: a)?(?: la)? (?:siguiente|otra|proxima)(?: cancion)?"
                             r"|salta(?:te)? (?:esta |la )?cancion|cambia de cancion|(?:la )?(?:siguiente|proxima)(?: cancion)?)$")),
    ("anterior", re.compile(r"^(?:(?:pon|vuelve a|pasa a|ve a)(?: la)? )?(?:la )?(?:cancion )?anterior(?: cancion)?$")),
]


# ---------------------------------------------------------------- permiso
def _client_id() -> str:
    try:
        return str(json.loads(AJUSTES.read_text()).get("client_id", ""))
    except Exception:  # noqa: BLE001
        return ""


def listo() -> bool:
    """¿Está enlazado? (sin llamar a Spotify)."""
    return bool(_client_id() and keychain(SERVICIO))


def _guardar_refresh(token: str) -> None:
    if sys.platform == "win32":
        from . import wincred
        wincred.write(SERVICIO, token)
        return
    # Por la entrada de `security -i` y no como argumento: así no se ve en la lista de procesos
    subprocess.run(["security", "-i"], input=f'add-generic-password -U -a jarvis -s {SERVICIO} -w "{token}"\n',
                   text=True, capture_output=True, check=True, timeout=10)


def _pedir_token(datos: dict[str, str]) -> dict[str, Any]:
    r = httpx.post("https://accounts.spotify.com/api/token", data=datos, timeout=15)
    if r.status_code != 200:
        raise RuntimeError(f"Spotify no da permiso ({r.status_code}): {r.text[:200]}")
    return r.json()


def _token() -> str:
    with _lock:
        if _acceso["token"] and time.time() < _acceso["caduca"] - 60:
            return _acceso["token"]
        refresh, cid = keychain(SERVICIO), _client_id()
        if not (refresh and cid):
            raise RuntimeError("Spotify no está enlazado")
        d = _pedir_token({"grant_type": "refresh_token", "refresh_token": refresh, "client_id": cid})
        if d.get("refresh_token") and d["refresh_token"] != refresh:  # con PKCE, Spotify lo cambia a veces
            _guardar_refresh(d["refresh_token"])
        _acceso.update(token=d["access_token"], caduca=time.time() + int(d.get("expires_in", 3600)))
        return _acceso["token"]


def enlazar(client_id: str) -> int:
    """Abre el permiso de Spotify en el navegador, recoge la vuelta en 127.0.0.1 y guarda el permiso."""
    client_id = client_id.strip()
    if not re.fullmatch(r"[0-9a-f]{32}", client_id):
        print("Ese no parece un Client ID de Spotify (32 letras y números).")
        return 1
    verificador = secrets.token_urlsafe(64)[:100]
    reto = base64.urlsafe_b64encode(hashlib.sha256(verificador.encode()).digest()).rstrip(b"=").decode()
    estado = secrets.token_urlsafe(16)
    vuelta: dict[str, str] = {}

    class Vuelta(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            q = parse_qs(urlparse(self.path).query)
            if urlparse(self.path).path == "/callback" and (q.get("state") or [""])[0] == estado:
                vuelta["code"] = (q.get("code") or [""])[0]
                vuelta["error"] = (q.get("error") or [""])[0]
            ok = bool(vuelta.get("code"))
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(("<h2 style='font-family:sans-serif'>" + (
                "Listo: Jarvis ya puede poner música en tu Spotify. Puedes cerrar esta pestaña." if ok else
                "No se ha dado permiso. Vuelve a probar desde Jarvis.") + "</h2>").encode())

        def log_message(self, *_: Any) -> None:
            pass

    servidor = HTTPServer(("127.0.0.1", PUERTO), Vuelta)
    servidor.timeout = 1
    url = "https://accounts.spotify.com/authorize?" + urlencode({
        "client_id": client_id, "response_type": "code", "redirect_uri": REDIRECCION, "scope": PERMISOS,
        "code_challenge_method": "S256", "code_challenge": reto, "state": estado})
    print("Abro Spotify en el navegador para que des permiso… (si no se abre, entra aquí)")
    print(url, flush=True)
    webbrowser.open(url)
    fin = time.time() + 300
    while not vuelta and time.time() < fin:
        servidor.handle_request()
    servidor.server_close()
    if not vuelta.get("code"):
        print(f"No ha llegado el permiso ({vuelta.get('error') or 'tiempo agotado'}). No he guardado nada.")
        return 1
    d = _pedir_token({"grant_type": "authorization_code", "code": vuelta["code"], "redirect_uri": REDIRECCION,
                      "client_id": client_id, "code_verifier": verificador})
    _guardar_refresh(d["refresh_token"])
    AJUSTES.write_text(json.dumps({"client_id": client_id}))
    _acceso.update(token=d["access_token"], caduca=time.time() + int(d.get("expires_in", 3600)))
    yo = _api("GET", "/me")
    aparatos = ", ".join(a["name"] for a in dispositivos()) or "ninguno abierto ahora"
    print(f"Enlazado con la cuenta de {yo.get('display_name') or yo.get('id')}. "
          f"Aparatos con Spotify: {aparatos}.")
    return 0


# ---------------------------------------------------------------- API
class ErrorSpotify(Exception):
    def __init__(self, codigo: int, motivo: str, texto: str) -> None:
        super().__init__(texto)
        self.codigo, self.motivo = codigo, motivo


def _api(metodo: str, ruta: str, params: dict[str, Any] | None = None, cuerpo: dict[str, Any] | None = None) -> dict:
    r = httpx.request(metodo, API + ruta, params=params, json=cuerpo, timeout=15,
                      headers={"Authorization": f"Bearer {_token()}"})
    if r.status_code == 401:  # caducado antes de tiempo: una vez más con uno nuevo
        _acceso["token"] = ""
        r = httpx.request(metodo, API + ruta, params=params, json=cuerpo, timeout=15,
                          headers={"Authorization": f"Bearer {_token()}"})
    if r.status_code >= 400:
        try:
            err = r.json().get("error", {})
        except Exception:  # noqa: BLE001
            err = {}
        raise ErrorSpotify(r.status_code, str(err.get("reason", "")), str(err.get("message", r.text[:200])))
    # Spotify contesta a algunas órdenes (aleatorio, repetir…) con un texto suelto (la versión de la cola), no JSON:
    # no es un error. Antes eso salía como «ha habido un problema» con la música ya sonando, y cortaba el «repetir».
    try:
        return r.json() if r.content else {}
    except ValueError:
        return {}


def dispositivos() -> list[dict[str, Any]]:
    return _api("GET", "/me/player/devices").get("devices", [])


def _aparato(donde: str) -> dict[str, Any] | None:
    tipo = "computer" if donde == "mac" else "smartphone"
    lista = [a for a in dispositivos() if str(a.get("type", "")).lower() == tipo and not a.get("is_restricted")]
    lista.sort(key=lambda a: (not a.get("is_active"), "iphone" not in a.get("name", "").lower()))
    return lista[0] if lista else None


def _esperar_aparato(donde: str) -> dict[str, Any] | None:
    """El aparato, despertándolo si no sale: en el Mac se abre Spotify sin traerlo delante; en el iPhone, la app de
    Jarvis abre Spotify (iOS no deja hacerlo desde fuera) y se espera a que se apunte en Spotify Connect."""
    if (a := _aparato(donde)) is not None:
        return a
    if donde == "mac":
        subprocess.run(["open", "-g", "-a", "Spotify"], capture_output=True, timeout=10)
    elif abrir_en_movil is not None:
        abrir_en_movil()
    else:
        return None
    for _ in range(15):
        time.sleep(1)
        if (a := _aparato(donde)) is not None:
            return a
    return None


# ---------------------------------------------------------------- buscar
def _norm(t: str) -> str:
    t = unicodedata.normalize("NFKD", t.lower())
    return re.sub(r"[^a-z0-9ñ ]+", " ", "".join(c for c in t if not unicodedata.combining(c))).strip()


def _parecido(a: str, b: str) -> float:
    return SequenceMatcher(None, _norm(a), _norm(b)).ratio()


def _buscar(q: str, tipos: str) -> dict[str, list[dict]]:
    # En modo desarrollo Spotify da como mucho 10 por tipo (febrero de 2026)
    d = _api("GET", "/search", {"q": q, "type": tipos, "limit": 10})
    return {k: [x for x in (v or {}).get("items", []) if x] for k, v in d.items()}


def _cancion(t: dict) -> tuple[dict, str]:
    artistas = ", ".join(a["name"] for a in t.get("artists", [])[:2])
    return {"uris": [t["uri"]]}, f"«{t['name']}», de {artistas}"


_NUMEROS = {"uno": "1", "una": "1", "dos": "2", "tres": "3", "cuatro": "4", "cinco": "5", "seis": "6", "siete": "7",
            "ocho": "8", "nueve": "9", "diez": "10"}


def _numero(query: str) -> str | None:
    """«1», «uno», «número 2» → "1", "2"; None si no es un número."""
    t = re.sub(r"^(?:numero|num|n|la|el) ", "", _norm(query)).strip()
    t = _NUMEROS.get(t, t)
    return t if t.isdigit() else None


def _atajo(query: str) -> str | None:
    """«playlist 1» → el nombre exacto de la playlist que la persona ha guardado como atajo 1 (`atajos` de
    spotify.json). Hace falta porque hay playlists que se llaman «,» o «...»: no se pueden decir en voz alta."""
    if (n := _numero(query)) is None:
        return None
    try:
        return json.loads(AJUSTES.read_text()).get("atajos", {}).get(n)
    except Exception:  # noqa: BLE001
        return None


def _encontrar(query: str, kind: str) -> tuple[dict, str] | None:
    """(qué poner para la API, cómo decirlo) o None."""
    if (nombre := _atajo(query)) is not None:
        mias = _api("GET", "/me/playlists", {"limit": 50}).get("items", [])
        p = next((x for x in mias if x and x.get("name") == nombre), None)
        return ({"context_uri": p["uri"]}, f"tu playlist {_numero(query)}") if p else None
    if kind == "playlist" and _numero(query) is not None:
        return None  # «playlist 3» sin atajo: no una playlist cualquiera que se llame «3»
    if kind == "playlist":
        mias = _api("GET", "/me/playlists", {"limit": 50}).get("items", [])
        mejor = max(mias, key=lambda p: _parecido(query, p.get("name", "")), default=None) if mias else None
        if mejor and _parecido(query, mejor["name"]) >= 0.7:
            return {"context_uri": mejor["uri"]}, f"tu playlist «{mejor['name']}»"
        if (ps := _buscar(query, "playlist").get("playlists")):
            return {"context_uri": ps[0]["uri"]}, f"la playlist «{ps[0]['name']}»"
        return None
    if kind == "cancion":
        titulo, _, artista = query.partition(" - ")
        q = f"track:{titulo} artist:{artista}" if artista else titulo
        ts = _buscar(q, "track").get("tracks") or (_buscar(query.replace(" - ", " "), "track").get("tracks") if artista else [])
        return _cancion(ts[0]) if ts else None
    if kind == "album":
        if (al := _buscar(query.replace(" - ", " "), "album").get("albums")):
            return {"context_uri": al[0]["uri"]}, f"el disco «{al[0]['name']}», de {al[0]['artists'][0]['name']}"
        return None
    # artista, o «pon X» sin saber qué es: si X es el nombre de un artista, sus canciones; si no, una canción;
    # y si no, una playlist con ese nombre («pon algo de rock» → una playlist de rock)
    if _norm(query) in _ESTILOS:  # «pon algo de rock»: una playlist, no un grupo que se llame Rock
        ps = _buscar(query, "playlist").get("playlists")
        return ({"context_uri": ps[0]["uri"]}, f"la playlist «{ps[0]['name']}»") if ps else None
    r = _buscar(query, "artist,track,playlist")
    artistas, ts = r.get("artists", []), r.get("tracks", [])
    a = max(artistas[:5], key=lambda x: _parecido(query, x["name"])) if artistas else None
    if a is not None and _parecido(query, a["name"]) < 0.8:
        a = None
    t = ts[0] if ts and max(_parecido(query, ts[0]["name"]),
                            _parecido(query, f"{ts[0]['name']} {ts[0]['artists'][0]['name']}")) >= 0.6 else None
    # Las dos cosas («Bohemian Rhapsody» es canción y también un grupo de versiones): es el artista si sale en
    # las canciones que encuentra Spotify (Estopa); si no, la canción (la de Queen)
    if a is not None and (t is None or kind == "artista"
                          or any(x["id"] == a["id"] for c in ts[:5] for x in c.get("artists", []))):
        return {"context_uri": a["uri"]}, f"música de {a['name']}"
    if kind != "artista" and t is not None:
        return _cancion(t)
    if (ps := r.get("playlists")):
        return {"context_uri": ps[0]["uri"]}, f"la playlist «{ps[0]['name']}»"
    return None


# ---------------------------------------------------------------- órdenes
_SOLO_PLAYLIST = re.compile(r"^(?:la |mi |tu )?playlist\s+(\S.*)$")


def entender(texto: str) -> tuple[str, dict[str, Any], str] | None:
    """«pon Estopa», «pausa», «siguiente»… → (acción, argumentos, 'movil'|'mac'). None si no es una orden de
    música sencilla (entonces la decide Claude). Lo que se dice desde el iPhone suena en el iPhone, salvo «en el
    ordenador»."""
    from . import music
    t = _norm(texto)
    donde = "mac" if _EN_MAC.search(t) else "movil"
    limpio = _EN_MOVIL.sub("", _EN_MAC.sub("", t)).strip()
    for accion, patron in _MANDOS:  # antes que music: «reproduce la música» sería buscar «la música»
        if patron.match(limpio):
            return "control", {"action": accion}, donde
    # «Playlist dos», «la playlist 1», «mi playlist Chill» a secas: es ponerla (sin esto iba a Claude)
    if m := _SOLO_PLAYLIST.match(limpio):
        return "play", {"query": m.group(1).strip(" .!?¡¿"), "kind": "playlist"}, donde
    cmd = music.parse_command(limpio)
    if cmd is None:
        return None
    accion, args = cmd
    if accion not in ("play", "control"):
        return None  # añadir a playlists: es de Apple Music (Claude)
    args.pop("check", None)
    args.pop("show", None)
    return accion, args, donde


_ORDEN: dict[str, tuple[str, list[str]]] = {}  # playlist → (versión, canciones): leerla entera tarda ~2 s
_MAX_URIS = 700  # Spotify no da un límite para «uris», pero rechaza cuerpos muy grandes


def _de_nueva_a_vieja(context_uri: str) -> list[str]:
    """Las canciones de la playlist de la añadida más recientemente a la más antigua (si hay empate, la que va
    más abajo en la lista, primero). Hasta 2.000 canciones (20 páginas); se ponen las 700 más nuevas. Sin las
    canciones locales (Spotify no las pone por la API). [] si no se puede leer."""
    pid = context_uri.rsplit(":", 1)[-1]
    foto = str(_api("GET", f"/playlists/{pid}", {"fields": "snapshot_id"}).get("snapshot_id") or "")
    if foto and _ORDEN.get(pid, ("", []))[0] == foto:  # no ha cambiado desde la última vez: ni se lee
        return _ORDEN[pid][1]
    filas: list[tuple[str, int, str]] = []
    for pagina in range(20):
        r = _api("GET", f"/playlists/{pid}/items",
                 {"limit": 100, "offset": pagina * 100, "fields": "items(added_at,item(uri,is_local),track(uri,is_local)),next"})
        for x in r.get("items") or []:
            c = x.get("item") or x.get("track") or {}
            uri = str(c.get("uri") or "")
            if uri and not c.get("is_local") and not uri.startswith("spotify:local:"):
                filas.append((str(x.get("added_at") or ""), len(filas), uri))
        if not r.get("next"):
            break
    uris = [u for _, _, u in sorted(filas, reverse=True)][:_MAX_URIS]
    if foto and uris:
        _ORDEN[pid] = (foto, uris)
    return uris


def poner(query: str, kind: str = "auto", donde: str = "movil") -> str:
    if not listo():
        return "Error: Spotify no está enlazado (python -m jarvis.spotify --enlazar)."
    sitio = "el iPhone" if donde == "movil" else "el Mac"
    try:
        hallado = _encontrar(query, "auto" if kind == "auto_name" else kind)
        if hallado is None and kind == "playlist" and (n := _numero(query)) is not None:
            return (f"Error: no tienes ninguna playlist guardada como «playlist {n}»." if _atajo(query) is None else
                    f"Error: ya no encuentro tu playlist «{_atajo(query)}» (la de «playlist {n}») en Spotify.")
        if hallado is None:
            return f"Error: no encuentro «{query}» en Spotify."
        cuerpo, dicho = hallado
        lista = str(cuerpo.get("context_uri", "")).startswith("spotify:playlist:")
        if lista:  # de la más nueva a la más vieja: se le da a Spotify la lista de canciones en ese orden (entonces
            try:     # no sale como «tu playlist», sino como canciones sueltas; con su orden no se puede)
                if uris := _de_nueva_a_vieja(cuerpo["context_uri"]):
                    cuerpo = {"uris": uris}
            except ErrorSpotify:
                pass  # sin poder leerla, se pone en su orden, desde el principio
        aparato = _esperar_aparato(donde)
        if aparato is None:
            return (f"Error: no veo Spotify en {sitio}. Ábrelo un momento y vuelve a pedírmelo." if donde == "movil"
                    else "Error: no consigo abrir Spotify en el Mac.")
        try:
            _api("PUT", "/me/player/play", {"device_id": aparato["id"]}, cuerpo)
        except ErrorSpotify as e:
            if e.codigo not in (404, 502) or donde != "movil" or abrir_en_movil is None:
                raise
            # Spotify dormido en el iPhone: sale en la lista pero no contesta. Se despierta abriéndolo.
            abrir_en_movil()
            time.sleep(3)
            aparato = _aparato(donde) or aparato
            _api("PUT", "/me/player/play", {"device_id": aparato["id"]}, cuerpo)
        if lista:  # sin aleatorio y repitiendo la lista: tras la más vieja vuelve la más nueva, no la cola automática
            for intento in range(3):  # de Spotify (canciones parecidas). Recién puesta, a veces no hace caso
                for ruta, estado in (("/me/player/shuffle", "false"), ("/me/player/repeat", "context")):
                    try:
                        _api("PUT", ruta, {"state": estado, "device_id": aparato["id"]})
                    except ErrorSpotify:
                        pass
                time.sleep(0.6)
                try:
                    ahora = _api("GET", "/me/player") or {}
                except ErrorSpotify:
                    break
                if ahora.get("repeat_state") == "context" and not ahora.get("shuffle_state"):
                    break
        return f"Pongo {dicho} en {sitio}."
    except ErrorSpotify as e:
        return _explicar(e)
    except Exception as e:  # noqa: BLE001
        return f"Error: Spotify: {e}"


def control(action: str, value: int | None = None, donde: str = "movil") -> str:
    if not listo():
        return "Error: Spotify no está enlazado (python -m jarvis.spotify --enlazar)."
    a = (action or "").lower()
    try:
        estado = _api("GET", "/me/player") or {}
        aparato = estado.get("device") or {}
        if a in ("que suena", "qué suena", "now", "info"):
            item = estado.get("item")
            if not item:
                return "Ahora no suena nada en Spotify."
            return f"Suena {_cancion(item)[1]} en {aparato.get('name', 'Spotify')}."
        if a in ("pausa", "pause"):
            if not estado.get("is_playing"):
                return "Spotify ya estaba en pausa."
            _api("PUT", "/me/player/pause")
            return "Pausado."
        if a in ("seguir", "play", "reanudar"):
            if estado.get("is_playing"):
                return "Ya está sonando."
            destino = aparato.get("id") or (_esperar_aparato(donde) or {}).get("id")
            try:
                _api("PUT", "/me/player/play", {"device_id": destino} if destino else None)
            except ErrorSpotify as e:
                if e.codigo not in (404, 502) or donde != "movil" or abrir_en_movil is None:
                    raise
                abrir_en_movil()  # Spotify dormido en el iPhone: se despierta abriéndolo
                time.sleep(3)
                destino = (_aparato(donde) or {}).get("id") or destino
                _api("PUT", "/me/player/play", {"device_id": destino} if destino else None)
            return "Le doy al play."
        if a in ("siguiente", "next"):
            _api("POST", "/me/player/next")
            return "Siguiente."
        if a in ("anterior", "previous"):
            _api("POST", "/me/player/previous")
            return "Anterior."
        if a in ("subir", "bajar", "volumen", "volume"):
            if not aparato.get("supports_volume", False):
                return "Error: en ese aparato Spotify no deja cambiar el volumen desde fuera; usa sus botones."
            actual = int(aparato.get("volume_percent") or 50)
            nuevo = value if a in ("volumen", "volume") else actual + (20 if a == "subir" else -20)
            if nuevo is None:
                return "Error: dime el volumen (0–100)."
            nuevo = max(0, min(100, int(nuevo)))
            _api("PUT", "/me/player/volume", {"volume_percent": nuevo})
            return f"Volumen al {nuevo}."
        return f"Error: no sé hacer «{action}» en Spotify."
    except ErrorSpotify as e:
        return _explicar(e)
    except Exception as e:  # noqa: BLE001
        return f"Error: Spotify: {e}"


def _explicar(e: ErrorSpotify) -> str:
    if e.motivo == "PREMIUM_REQUIRED" or e.codigo == 403:
        return "Error: Spotify dice que esto necesita Premium (o que esa cuenta no está en la app de desarrollador)."
    if e.motivo == "NO_ACTIVE_DEVICE" or e.codigo == 404:
        return "Error: Spotify no tiene ningún aparato activo. Ábrelo en el iPhone y vuelve a pedírmelo."
    return f"Error: Spotify ({e.codigo}): {e}"


def hacer(accion: str, args: dict[str, Any], donde: str) -> str:
    if accion == "play":
        return poner(args.get("query", ""), args.get("kind", "auto"), donde)
    return control(args.get("action", ""), args.get("value"), donde)


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--enlazar":
        sys.exit(enlazar(sys.argv[2]))
    if len(sys.argv) >= 2 and sys.argv[1] == "--aparatos":
        for d in dispositivos():
            print(d.get("type"), "·", d.get("name"), "· activo" if d.get("is_active") else "")
        sys.exit(0)
    print("Uso: python -m jarvis.spotify --enlazar <client_id> | --aparatos")

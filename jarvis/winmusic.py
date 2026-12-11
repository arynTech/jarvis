"""Música en Windows: lo mismo que music.py (play, control, add_to_playlist) sin Apple Music.

En el Mac suena en la app Música con la cuenta de quien lo usa; en Windows la persona no tiene por qué tener nada, así que
Jarvis lleva su propio reproductor: busca la canción en el catálogo de Apple (la API pública que ya usa music.py,
para saber el título y el artista exactos), saca el audio de YouTube con yt-dlp (el mismo de descargar_video, sin
Node) y lo reproduce él mismo con PyAV (va con Whisper) y sounddevice, en segundo plano y sin abrir ninguna ventana.
Las playlists son de Jarvis: ~/.jarvis/playlists.json (nombre → canciones). Si no existe, add_to_playlist la crea.

music.py le pasa aquí play/control/add_to_playlist cuando sys.platform == "win32"; entender las órdenes («pon X»,
«sube el volumen») sigue siendo de music.py, que no depende del Mac.
"""
from __future__ import annotations

import json
import random
import re
import threading
import time
import urllib.parse
import urllib.request
from typing import Any

from .config import DATA_DIR

STORE = DATA_DIR / "playlists.json"
_LOCK = threading.RLock()
RATE = 48000
DUCK_TO, RELEASE_DELAY = 0.3, 0.8
_JUNK = re.compile(r"\s*[\(\[][^\)\]]*(official|oficial|video|v[ií]deo|videoclip|audio|lyric|letra|visualizer|hd|4k|"
                   r"remaster|live|en directo|clip)[^\)\]]*[\)\]]", re.I)


# ---------------------------------------------------------------- buscar
def _catalog(query: str, entity: str = "song", limit: int = 1) -> list[dict[str, Any]]:
    """Catálogo de Apple (iTunes Search API, pública y sin cuenta): título y artista bien escritos."""
    url = "https://itunes.apple.com/search?" + urllib.parse.urlencode(
        {"term": query, "entity": entity, "limit": limit, "country": "es"})
    try:
        with urllib.request.urlopen(url, timeout=6) as r:
            return json.loads(r.read().decode()).get("results", [])
    except Exception:  # noqa: BLE001  (sin catálogo se busca tal cual en YouTube)
        return []


def _album_tracks(query: str) -> tuple[str, list[dict[str, str]]]:
    """(nombre del disco, sus canciones en orden) para «pon el disco X» o «la segunda de X»."""
    albums = _catalog(query, "album")
    if not albums:
        return "", []
    url = f"https://itunes.apple.com/lookup?id={albums[0]['collectionId']}&entity=song&country=es"
    try:
        with urllib.request.urlopen(url, timeout=6) as r:
            res = json.loads(r.read().decode()).get("results", [])
    except Exception:  # noqa: BLE001
        return "", []
    songs = sorted((x for x in res if x.get("wrapperType") == "track"),
                   key=lambda x: (x.get("discNumber", 1), x.get("trackNumber", 0)))
    return albums[0].get("collectionName", query), [{"title": s["trackName"], "artist": s["artistName"]} for s in songs]


def _ydl(extra: dict[str, Any] | None = None) -> Any:
    import yt_dlp
    # no-certifi: los certificados de Windows y no los de certifi (con Avast, YouTube daba CERTIFICATE_VERIFY_FAILED)
    return yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "noplaylist": True, "skip_download": True,
                             "compat_opts": {"no-certifi"}, **(extra or {})})


def _youtube(query: str, n: int = 5) -> list[dict[str, Any]]:
    """Resultados de YouTube (rápido: sin abrir cada vídeo), los de audio y canales «- Topic» primero. [] si
    YouTube no contesta (antes el error se escapaba y la orden de música acababa en una excepción)."""
    try:
        with _ydl({"extract_flat": True}) as y:
            info = y.extract_info(f"ytsearch{n}:{query}", download=False)
    except Exception as e:  # noqa: BLE001
        print(f"música: YouTube no contesta ({str(e)[:160]})", flush=True)
        return []
    out = [e for e in (info or {}).get("entries") or [] if e and e.get("id")]
    out = [e for e in out if not e.get("live_status") == "is_live" and (e.get("duration") or 0) < 15 * 60]

    def score(e: dict[str, Any]) -> int:
        who, title = (e.get("channel") or e.get("uploader") or "").lower(), (e.get("title") or "").lower()
        return -2 * who.endswith(" - topic") - ("audio" in title) + ("live" in title or "directo" in title)
    return sorted(out, key=score)


def _clean_title(e: dict[str, Any]) -> tuple[str, str]:
    title = _JUNK.sub("", e.get("title") or "").strip()
    who = re.sub(r"\s*(- Topic|VEVO)$", "", e.get("channel") or e.get("uploader") or "", flags=re.I).strip()
    if " - " in title:
        a, _, b = title.partition(" - ")
        return b.strip(), a.strip()
    return title, who


def _resolve(track: dict[str, Any]) -> dict[str, Any] | None:
    """Le pone a la canción su vídeo de YouTube (id) si aún no lo tiene."""
    if track.get("id"):
        return track
    hits = _youtube(f"{track['title']} {track.get('artist', '')} audio".strip(), 5)
    if not hits:
        return None
    return {**track, "id": hits[0]["id"]}


def _song(query: str) -> dict[str, Any] | None:
    """La canción que se pide: con el catálogo si la encuentra, si no lo primero de YouTube."""
    hit = _catalog(query, "song")
    if hit:
        return _resolve({"title": hit[0]["trackName"], "artist": hit[0]["artistName"]})
    yt = _youtube(query, 5)
    if not yt:
        return None
    title, artist = _clean_title(yt[0])
    return {"id": yt[0]["id"], "title": title, "artist": artist}


def _stream_url(video_id: str) -> str:
    with _ydl({"format": "bestaudio[ext=m4a]/bestaudio/best"}) as y:
        return y.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)["url"]


# ---------------------------------------------------------------- reproductor
class _Player:
    def __init__(self) -> None:
        self.queue: list[dict[str, Any]] = []
        self.pos = -1
        self.volume = 0.7  # 0..1 (la «música» de Jarvis, no el volumen de Windows)
        self.duck = 1.0
        self.paused = threading.Event()
        self.current: dict[str, Any] | None = None
        self.started = threading.Event()   # ya suena de verdad (se ha mandado audio al altavoz)
        self.finished = threading.Event()  # la cola se ha acabado (o han fallado todas)
        self.error = ""
        self._gen = 0

    @property
    def playing(self) -> bool:
        return self.current is not None and not self.paused.is_set()

    def start(self, tracks: list[dict[str, Any]], at: int = 0, wait: float = 15) -> str:
        """Empieza esta cola y espera a que suene de verdad. "" si suena; si no, el motivo."""
        self._gen += 1
        self.queue, self.pos = tracks, at
        self.paused.clear()
        # Eventos nuevos en cada arranque: el hilo de la canción anterior, que aún puede mandar un trozo, nunca marca
        # como «ya suena» la nueva
        started, finished = self.started, self.finished = threading.Event(), threading.Event()
        self.error = ""
        self.current = None
        threading.Thread(target=self._run, args=(self._gen, started, finished), daemon=True, name="música").start()
        end = time.time() + wait
        while time.time() < end and not started.is_set() and not finished.is_set():
            time.sleep(0.05)
        return "" if started.is_set() else (self.error or "no ha empezado a sonar")

    def skip(self, step: int) -> bool:
        if not self.queue:
            return False
        self.start(self.queue, max(0, min(len(self.queue) - 1, self.pos + step)), wait=10)
        return True

    def stop(self) -> None:
        self._gen += 1
        self.current = None

    def _run(self, gen: int, started: threading.Event, finished: threading.Event) -> None:
        import av
        import numpy as np
        import sounddevice as sd
        fails = 0
        while gen == self._gen and 0 <= self.pos < len(self.queue):
            track = _resolve(self.queue[self.pos])
            try:
                if track is None:
                    raise LookupError("no la encuentro en YouTube")
                self.queue[self.pos] = track
                container = av.open(_stream_url(track["id"]), timeout=15)
            except Exception as e:  # noqa: BLE001
                if gen != self._gen:
                    return
                self.error = f"no he podido abrir «{self.queue[self.pos].get('title', '?')}» ({e})"
                fails += 1
                if fails >= 3:
                    break
                self.pos += 1
                continue
            fails = 0
            if gen != self._gen:
                container.close()
                return
            self.current = track
            resampler = av.AudioResampler(format="flt", layout="stereo", rate=RATE)
            try:
                with sd.OutputStream(samplerate=RATE, channels=2, dtype="float32", latency="high") as out:
                    for frame in container.decode(audio=0):
                        if gen != self._gen:
                            break
                        if self.paused.is_set():
                            out.stop()
                            while self.paused.is_set() and gen == self._gen:
                                time.sleep(0.05)
                            if gen != self._gen:
                                break
                            out.start()
                        for f in resampler.resample(frame):
                            out.write((f.to_ndarray().reshape(-1, 2) * (self.volume * self.duck)).astype(np.float32))
                            started.set()
            except Exception as e:  # noqa: BLE001  (se cortó la conexión o el altavoz: a la siguiente)
                self.error = str(e)
            finally:
                container.close()
            if gen != self._gen:
                return
            self.pos += 1
        if gen == self._gen:
            self.current = None
        finished.set()


PLAYER = _Player()


# ---------------------------------------------------------------- playlists de Jarvis
def _load() -> dict[str, list[dict[str, Any]]]:
    try:
        data = json.loads(STORE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data: dict[str, list[dict[str, Any]]]) -> None:
    tmp = STORE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(STORE)


def _find_playlist(name: str, data: dict[str, Any]) -> str | None:
    from .music import _norm
    want = _norm(name)
    names = list(data)
    for n in names:
        if _norm(n) == want:
            return n
    for n in names:
        if want and (want in _norm(n) or _norm(n) in want):
            return n
    import difflib
    close = difflib.get_close_matches(want, [_norm(n) for n in names], 1, 0.8)
    return names[[_norm(n) for n in names].index(close[0])] if close else None


def _label(t: dict[str, Any]) -> str:
    return f"{t.get('title', '?')} — {t.get('artist', '')}".rstrip(" —")


# ---------------------------------------------------------------- herramientas
def play(query: str, kind: str = "auto", show: bool = False, playlist: str = "", n: int = 0,
         options: list[dict] | None = None) -> str:
    from .music import _save_last
    if options:  # «pon X o Y»: la primera que exista
        result = ""
        for opt in options:
            result = play(**{k: v for k, v in opt.items() if k != "show"})
            if not result.startswith("Error: no encuentro"):
                break
        return result
    with _LOCK:
        data = _load()
        pl = _find_playlist(playlist or (query if kind in ("auto", "playlist") else ""), data) \
            if (playlist or kind in ("auto", "playlist")) and data else None
        if playlist and not pl:
            names = ", ".join(sorted(data)) or "ninguna todavía"
            return (f"Error: no encuentro tu playlist «{playlist}» (tienes: {names}). No pongas otra cosa: pregúntale "
                    "al usuario cuál es.")
        if kind == "playlist" and not pl:
            return f"Error: no encuentro tu playlist «{query}». No pongas otra cosa: pregúntale al usuario cuál es."
        if pl:
            songs = list(data[pl])
            if not songs:
                return f"Error: tu playlist «{pl}» está vacía."
            if playlist and query:  # una canción dentro de esa playlist
                from .music import _norm
                hits = [i for i, t in enumerate(songs) if _norm(query) in _norm(_label(t))]
                if not hits:
                    return (f"Error: no encuentro «{query}» en tu playlist «{pl}» ({len(songs)} canciones). No pongas "
                            "otra cosa: pregúntale al usuario cuál es.")
                tracks, msg = songs[hits[0]:] + songs[:hits[0]], f"De tu playlist «{pl}»."
            else:
                random.shuffle(songs)
                tracks, msg = songs, f"Poniendo tu playlist «{pl}»."
        elif kind in ("album", "pista"):
            album, tracks = _album_tracks(query)
            if not tracks:
                return f"Error: no encuentro «{query}»."
            if kind == "pista":
                if not 1 <= int(n or 1) <= len(tracks):
                    return f"Error: «{album}» solo tiene {len(tracks)} canciones."
                tracks = tracks[int(n or 1) - 1:]
            msg = f"Poniendo «{album}»."
        elif kind == "artista":
            hits = _catalog(query, "song", 12)
            tracks = [{"title": h["trackName"], "artist": h["artistName"]} for h in hits]
            if not tracks:
                yt = _youtube(f"{query} canciones", 10)
                tracks = [{"id": e["id"], **dict(zip(("title", "artist"), _clean_title(e)))} for e in yt]
            if not tracks:
                return f"Error: no encuentro «{query}». No pongas otra cosa: pregúntale al usuario cómo se escribe."
            random.shuffle(tracks)
            msg = ""
        else:
            song = _song(query)
            if song is None:
                return (f"Error: no encuentro «{query}». No pongas otra cosa ni pruebes nombres: pregúntale al usuario "
                        "cómo se escribe.")
            tracks, msg = [song], ""
        err = PLAYER.start(tracks)
        if err:
            return f"Error: no he podido ponerla: {err}."
        _save_last({"query": query, "kind": kind, "playlist": playlist})
        now = PLAYER.current or tracks[0]
        return f"{msg} Sonando: {_label(now)}.".strip()


def control(action: str, value: int | None = None) -> str:
    a = (action or "").strip().lower()
    with _LOCK:
        if a in ("que suena", "qué suena", "now", "info", "que esta sonando", "qué está sonando"):
            if PLAYER.current is None:
                return "No está sonando nada."
            return f"{'En pausa' if PLAYER.paused.is_set() else 'Sonando'}: {_label(PLAYER.current)}."
        if a in ("volumen", "volume", "subir", "bajar", "sube", "baja"):
            now = round(PLAYER.volume * 100)
            if a in ("subir", "sube"):
                value = now + 20
            elif a in ("bajar", "baja"):
                value = now - 20
            if value is None:
                return "Error: dime el volumen (0–100)."
            PLAYER.volume = max(0, min(100, int(value))) / 100
            return f"Volumen al {round(PLAYER.volume * 100)}."
        if PLAYER.current is None and a not in ("seguir", "reanudar", "play", "resume", "continuar"):
            return "No está sonando nada."
        if a in ("pausa", "pause", "para", "stop", "pausar"):
            PLAYER.paused.set()
            return "Hecho."
        if a in ("seguir", "reanudar", "play", "resume", "continuar"):
            if PLAYER.current is None:
                from .music import last_request
                last = last_request()
                return play(**{k: v for k, v in last.items() if k in ("query", "kind", "playlist")}) if last else \
                    "No está sonando nada."
            PLAYER.paused.clear()
            return f"Sonando: {_label(PLAYER.current)}."
        if a in ("siguiente", "next", "salta", "pasa"):
            if PLAYER.pos + 1 >= len(PLAYER.queue):
                return "Era la última de la lista."
            PLAYER.skip(1)
            return f"Sonando: {_label(PLAYER.current or PLAYER.queue[PLAYER.pos])}."
        if a in ("anterior", "previous", "atras", "atrás"):
            PLAYER.skip(-1 if PLAYER.pos > 0 else 0)
            return f"Sonando: {_label(PLAYER.current or PLAYER.queue[PLAYER.pos])}."
    return "Error: acciones válidas: pausa, seguir, siguiente, anterior, volumen, qué suena."


def add_to_playlist(playlist: str, song: str = "", songs: list[str] | None = None) -> str:
    if isinstance(songs, str):
        songs = [songs]
    wanted = list(dict.fromkeys(s.strip() for s in [song or "", *(songs or [])] if s and s.strip()))
    with _LOCK:
        data = _load()
        name = _find_playlist(playlist, data) if data else None
        created = name is None
        name = name or playlist.strip()
        items = data.setdefault(name, [])
        failed: list[str] = []
        if not wanted:
            if PLAYER.current is None:
                return "Error: no está sonando nada; dime qué canción quieres añadir."
            new = [PLAYER.current]
        else:
            new = []
            for q in wanted:
                t = _song(q)
                if t:
                    new.append(t)
                else:
                    failed.append(q)
            if not new:
                return f"Error: no he podido añadir ninguna a «{name}»: no encuentro {', '.join(failed)}."
        added, already = [], []
        for t in new:
            if any(x.get("id") == t.get("id") or _label(x).lower() == _label(t).lower() for x in items):
                already.append(_label(t))
            else:
                items.append({k: t[k] for k in ("id", "title", "artist") if k in t})
                added.append(_label(t))
        _save(data)
    parts = []
    if created:
        parts.append(f"He creado tu playlist «{name}».")
    if added:
        parts.append(f"Hecho. {', '.join(added)} {'está' if len(added) == 1 else 'están'} en tu playlist {name}.")
    if already:
        parts.append(f"{', '.join(already)} ya estaba{'n' if len(already) > 1 else ''} en tu playlist {name}.")
    if failed:
        parts.append(f"No he podido con {', '.join(f'«{q}»' for q in failed)} (no la encuentro).")
    return " ".join(parts)


# ---------------------------------------------------------------- bajar la música mientras Jarvis escucha o habla
class Ducker:
    """Como ducking.Ducker en el Mac (motivos «escucha», «turno», «voz»), pero sobre el reproductor de Jarvis."""

    def __init__(self) -> None:
        self.reasons: set[str] = set()
        self.release_at = 0.0
        self.cv = threading.Condition()
        threading.Thread(target=self._worker, daemon=True, name="ducker").start()

    def hold(self, reason: str) -> None:
        with self.cv:
            self.reasons.add(reason)
            self.cv.notify()

    def release(self, reason: str) -> None:
        with self.cv:
            self.reasons.discard(reason)
            self.release_at = time.time() + RELEASE_DELAY
            self.cv.notify()

    def _worker(self) -> None:
        while True:
            with self.cv:
                self.cv.wait(timeout=0.3)
                low = bool(self.reasons)
                due = time.time() >= self.release_at
            target = DUCK_TO if low else (1.0 if due else PLAYER.duck)
            start = PLAYER.duck
            if abs(target - start) > 0.01:
                for i in range(1, 5):  # fundido corto, no un salto
                    PLAYER.duck = start + (target - start) * i / 4
                    time.sleep(0.06)

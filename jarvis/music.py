"""Música sin ratón: Apple Music por AppleScript y la API de accesibilidad de macOS.

- Tus playlists y tu biblioteca: AppleScript directo (instantáneo).
- Catálogo de Apple Music (lo que no tienes guardado): se busca con la API pública de iTunes, se
  abre en Música en segundo plano y se «pulsa» con accesibilidad, como VoiceOver, sin mover el ratón:
  · artista o álbum → su botón «Reproducir»;
  · canción → se pone su disco y se salta hasta ella.
- Añadir a una playlist: por AppleScript (la que suena se guarda en tu biblioteca y se copia a la
  playlist). Sin ventanas ni menús.
Al final se comprueba qué suena de verdad.
"""
from __future__ import annotations

import difflib
import json
import os
import random
import re
import subprocess
import sys
import threading
from collections import Counter
from pathlib import Path
import time
import unicodedata
import urllib.parse
import urllib.request

from . import idiomas
from .config import CONFIG, PERMISSIONS_APP

COUNTRY = "es"
_LOCK = threading.RLock()  # una operación de música a la vez (también la de dejar sonando lo de antes)


def _osa(script: str, timeout: int = 20) -> str:
    try:
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return "Error: Música no responde."
    return (r.stdout or "").strip() if r.returncode == 0 else f"Error: {(r.stderr or '').strip()[:200]}"


def _q(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _norm(text: str) -> str:
    t = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return "".join(c for c in t if c.isalnum())


def now_playing() -> tuple[str, str, str]:
    """(estado, canción, artista)."""
    out = _osa('tell application "Music"\n set s to player state as text\n'
               ' if s is "playing" then return s & "|" & (name of current track) & "|" & (artist of current track)\n'
               ' return s & "||"\nend tell', timeout=5)
    parts = (out.split("|") + ["", "", ""])[:3]
    return parts[0], parts[1], parts[2]


def _label(name: str, artist: str) -> str:
    """«<en>Bohemian Rhapsody</en> — <en>Queen</en>»: con su idioma, para que la voz lo pronuncie bien."""
    name, artist = idiomas.tag(name), idiomas.tag(artist)
    return f"{name} — {artist}" if artist else name


def _playing_msg() -> str:
    state, name, artist = now_playing()
    return f"Sonando: {_label(name, artist)}." if state == "playing" else ""


# ---------------------------------------------------------------- biblioteca
def _play_library(query: str, kind: str) -> str | None:
    if kind == "playlist":  # solo las tuyas (aunque el micro entienda «Melancholic» por «Melancolic»): si no está,
        found, sug = _find_playlist(query, playable=True)  # no se pone una canción del catálogo que se llame así
        return _start_playlist(found) if found else _no_playlist(query, sug)
    if kind == "auto":
        out = _osa(f'tell application "Music"\n set ps to (every user playlist whose name contains "{_q(query)}")\n'
                   f' if (count of ps) > 0 then\n  play item 1 of ps\n  return name of item 1 of ps\n end if\n'
                   f' return ""\nend tell')
        if out and not out.startswith("Error"):
            time.sleep(0.6)
            return f"Poniendo tu playlist «{idiomas.tag(out)}». " + _playing_msg()
    if kind in ("auto", "cancion"):
        out = _osa(f'tell application "Music"\n set r to (search library playlist 1 for "{_q(query)}")\n'
                   f' if (count of r) > 0 then\n  play item 1 of r\n  return name of item 1 of r\n end if\n'
                   f' return ""\nend tell')
        if out and not out.startswith("Error"):
            time.sleep(0.6)
            return "De tu biblioteca. " + _playing_msg()
    return None


def _no_playlist(name: str, suggestions: list[str]) -> str:
    alt = f" Las tuyas más parecidas: {', '.join(suggestions)}." if suggestions else ""
    return f"Error: no encuentro tu playlist «{name}».{alt} No pongas otra cosa: pregúntale al usuario cuál es."


def _start_playlist(pl: tuple[str, str], track: str = "") -> str:
    """Pone tu playlist (nombre, id) desde el principio o desde esa canción (su id); luego sigue con las demás."""
    ref = f'(first playlist whose persistent ID is "{pl[1]}")'
    if track:
        ref = f'(first track of {ref} whose persistent ID is "{track}")'
    out = _osa(f'tell application "Music" to play {ref}', timeout=10)
    if out.startswith("Error"):
        return f"Error: no he podido poner tu playlist «{pl[0]}» ({out[7:]})."
    time.sleep(0.6)
    return (f"De tu playlist «{idiomas.tag(pl[0])}». " if track else
            f"Poniendo tu playlist «{idiomas.tag(pl[0])}». ") + _playing_msg()


def _playlist_tracks(pid: str) -> list[tuple[str, str, str, str]]:
    """(id, título, artista, disco) de cada canción de esa playlist."""
    out = _osa(f'tell application "Music"\n set p to (first playlist whose persistent ID is "{pid}")\n'
               ' set ids to persistent ID of every track of p\n set ns to name of every track of p\n'
               ' set ars to artist of every track of p\n set als to album of every track of p\nend tell\n'
               'set out to ""\nrepeat with i from 1 to (count of ids)\n'
               ' set out to out & (item i of ids) & tab & (item i of ns) & tab & (item i of ars) & tab & (item i of als)'
               ' & linefeed\nend repeat\nreturn out', timeout=15)
    if out.startswith("Error"):
        return []
    return [tuple((line.split("\t") + ["", "", ""])[:4]) for line in out.splitlines() if line.strip()]


_PL_FILLER = {"la", "el", "los", "las", "una", "un", "que", "en", "mi", "canciones"}


def _fuzzy_coverage(query: str, found: str) -> float:
    """Como _coverage, pero tolera una letra mal entendida por el micro («Adela» por «Adele»)."""
    words = [w for w in _words(query) if len(w) > 1 and w not in _FILLER | _PL_FILLER]
    target = _words(found)
    joined = "".join(target)
    hits = sum(w in target or (len(w) >= 4 and (w in joined or any(_similar(w, t) >= 0.8 for t in target)))
               for w in words)
    return hits / len(words) if words else 0.0


def _play_in_playlist(query: str, playlist: str) -> str:
    """Una canción de tu playlist: la que encaje con lo pedido («Adele», «Hello Adele») o, sin `query`, una
    cualquiera. Luego sigue sonando esa playlist."""
    found, sug = _find_playlist(playlist, playable=True)
    if found is None:
        return _no_playlist(playlist, sug)
    tracks = _playlist_tracks(found[1])
    if not tracks:
        return f"Error: tu playlist «{found[0]}» está vacía o Música no responde."
    if not query.strip():
        return _start_playlist(found, random.choice(tracks)[0])
    hits = []
    for t in tracks:
        cov = _fuzzy_coverage(query, f"{t[1]} {t[2]} {t[3]}")
        if cov >= 0.6:
            hits.append((cov + _similar(t[1], query) * 0.1, t))
    if not hits:
        return (f"Error: no encuentro «{query}» en tu playlist «{found[0]}» ({len(tracks)} canciones). "
                "No pongas otra cosa: pregúntale al usuario cuál es.")
    top = max(s for s, _ in hits)
    pick = random.choice([t for s, t in hits if s >= top - 0.01])  # varias igual de buenas (todas de Adele): una
    msg = _start_playlist(found, pick[0])
    others = list(dict.fromkeys(_short(t[1]) for _, t in hits if t[0] != pick[0]))[:4]
    if others and not msg.startswith("Error"):
        msg += f" (Si pide otra, en esa playlist también hay: {', '.join(others)}.)"
    return msg


# ---------------------------------------------------------------- catálogo (accesibilidad)
def _search(query: str, entity: str, extra: str = "", limit: int = 1) -> dict | None:
    url = (f"https://itunes.apple.com/search?term={urllib.parse.quote(query)}&entity={entity}"
           f"&country={COUNTRY}&limit={limit}{extra}")
    with urllib.request.urlopen(url, timeout=10) as r:
        results = json.load(r).get("results", [])
    return results[0] if results else None


def _similar(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, _norm(a), _norm(b)).ratio()


def _coverage(query: str, found: str) -> float:
    """Qué parte de las palabras pedidas aparece en lo encontrado (título, artista, disco)."""
    words = [w for w in re.findall(r"\w+", query.lower()) if len(w) > 1]
    target = _norm(found)
    return sum(_norm(w) in target for w in words) / len(words) if words else 0.0


# ---------------------------------------------------------------- elegir la canción del catálogo
_CACHE: dict[str, tuple[float, list[dict]]] = {}


def _get(url: str) -> list[dict]:
    """Resultados de la API de iTunes, guardados 10 min: la API corta a unas 20 consultas por minuto y
    nueve canciones de Eminem seguidas piden nueve veces la misma lista de Eminem."""
    hit = _CACHE.get(url)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    with urllib.request.urlopen(url, timeout=10) as r:
        results = json.load(r).get("results", [])
    _CACHE[url] = (time.time(), results)
    return results


def _words(text: str) -> list[str]:
    """«Don't Stop Me Now» → ['dont', 'stop', 'me', 'now'] (sin tildes ni apóstrofos)."""
    t = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.findall(r"[a-z0-9]+", re.sub(r"['’`´]", "", t))


_FILLER = {"de", "del", "by", "the", "feat", "ft", "featuring", "con", "cancion", "tema", "song"}
_TAGS = re.compile(r"\s*[\(\[]([^\)\]]*)[\)\]]|\s+-\s+(.*)$")  # «(feat. Dido)», «[Remix]», « - Remastered 2011»
_FEAT = re.compile(r"^(?:feat\.?|ft\.?|featuring|with|con)\s+(.+)$", re.I)
# Versiones que no quieres salvo que las pidas («Stan en directo», «Despacito remix»)
_BAD = re.compile(r"\b(live|vivo|directo|acoustic|acustic[oa]|unplugged|remix|remixes|rmx|mix|instrumental|"
                  r"karaoke|cover|tribute|tributo|sped|slowed|reverb|nightcore|8d|lo ?fi|piano|orchestral|"
                  r"orquesta|symphonic|sinfonic[oa]|a ?cappella|acapella|demo|rehearsal|ensayo|version|"
                  r"commentary|interview|medley|originally performed|in the style of|made famous)\b")
_MILD = re.compile(r"\b(edit|radio|extended|mono|clean)\b")  # aceptables, pero mejor la normal
_OK_VERSION = re.compile(r"\b(?:soundtrack|album|original|single|main|explicit|taylors) version\b|\bversion original\b")
_BAD_ARTIST = re.compile(r"\b(karaoke|tribute|tributo|covers?|sound ?alike|made famous|lullab\w*|lullapop|kidz?|"
                         r"rockabye|tabata|workout|lo ?fi|piano|string quartet|orchestra|8d)\b")
_BAD_ALBUM = re.compile(r"\b(live|vivo|directo|acoustic|acustico|unplugged|karaoke|tribute|tributo|covers?|"
                        r"lullaby|workout|tabata|piano|orquesta|orchestral|symphonic|sinfonico|remixes)\b")
_COMPILATION = re.compile(r"\b(greatest|hits|best of|the best|lo mejor|grandes exitos|exitos|essentials?|esencial|"
                          r"collection|coleccion|anthology|antologia|platinum|gold|the very best|highlights|"
                          r"definitive|curtain call|now that|superventas|imprescindibles|vol \d+)\b")
_SOUNDTRACK = re.compile(r"\b(soundtrack|motion picture|banda sonora|original score|ost)\b")
_EDITION = re.compile(r"\b(deluxe|expanded|anniversary|aniversario|edition|edicion|bonus|remaster\w*|super)\b")
_VARIOUS = {"variousartists", "variosartistas", "verschiedeneinterpreten", "artistesdivers"}
# La explícita antes que la «cleaned»; y una «cleaned» antes que una versión de otro artista con el mismo título:
# si existe censurada es que la original lleva palabrotas, y las versiones casi nunca.
_RATING = {"explicit": 1.0, "cleaned": 0.2}


def _parts(track: str) -> tuple[str, list[str], list[str]]:
    """«Stan (feat. Dido) [Live]» → ('Stan', ['dido'], ['live']): título base, invitados y etiquetas."""
    feats, tags = [], []
    for m in _TAGS.finditer(track):
        tag = (m.group(1) or m.group(2) or "").strip()
        if f := _FEAT.match(tag):
            feats += _words(f.group(1))
        elif tag:
            tags.append(" ".join(_words(tag)))
    base = re.sub(r",?\s*\b(?:vol|volume|pt|part)\b\.?\s*[\d/]+\s*$", "", _TAGS.sub("", track).strip(), flags=re.I)
    return base.strip() or track, feats, tags  # «Bzrp Music Sessions, Vol. 52/66» → «Bzrp Music Sessions»


def _artist_segments(artist: str) -> list[list[str]]:
    """«KAROL G & Nicki Minaj» → [['karol', 'g'], ['nicki', 'minaj']] (el primero es el principal).
    Sin «The» delante: «Let It Be Beatles» también es de The Beatles."""
    segs = re.split(r"\s*(?:&|,|\bfeat\.?|\bfeaturing\b|\bft\.?|\bx\b|\bwith\b|\bvs\.?)\s*", artist, flags=re.I)
    return [w for w in (_words(re.sub(r"^\s*the\s+", "", s, flags=re.I)) for s in segs) if w]


def _split_query(query: str) -> tuple[str, str]:
    """(título, artista) si la consulta los separa: «Stan - Eminem», «Stan de Eminem», «Stan by Eminem»,
    o acaba en un artista conocido («Stan Eminem»). ('', '') si no se sabe."""
    q = query.strip()
    for sep in (r"\s+[-–—]\s+", r"\s+by\s+", r"\s+de\s+"):
        if seps := list(re.finditer(sep, q, flags=re.I)):  # el último: «Hijo de la Luna de Mecano»
            return q[: seps[-1].start()].strip(), q[seps[-1].end():].strip()
    qn = " ".join(_words(q))
    for name in sorted(_known_artists(), key=len, reverse=True):
        an = " ".join(_words(name))
        if an and qn.endswith(" " + an):
            return qn[: -len(an)].strip(), name
    return "", ""


def _score(query: str, title: str, r: dict, pos: int, votes: Counter,
           later: set[tuple[str, str]] | None = None) -> float:
    """Cuánto se parece un resultado del catálogo a lo pedido (más es mejor)."""
    qw = _words(query)
    qs, qtext = set(qw), " " + " ".join(qw) + " "
    base, feats, tags = _parts(r.get("trackName", ""))
    tw = _words(base) or _words(r.get("trackName", "")) or [""]
    segs = _artist_segments(r.get("artistName", ""))
    aw = {w for s in segs for w in s}
    tagtext = _OK_VERSION.sub("", " ".join(tags))
    s = 0.0
    # 1) el título: todas sus palabras pedidas, seguidas (y si la consulta lo separa, idéntico)
    s += 4 * sum(w in qs for w in tw) / len(tw)
    s += 1.0 if f" {' '.join(tw)} " in qtext else 0.0
    s += 1.0 if title and _norm(base) == _norm(title) else 0.0
    # 2) el artista: mejor si es él solo o el principal que si solo colabora
    if segs and aw <= qs:
        s += 2.5
    elif segs and set(segs[0]) <= qs:
        s += 2.0
    elif any(set(seg) <= qs for seg in segs[1:]):
        s += 1.0
    # 3) palabras pedidas que este resultado no explica («Stan Eminem» no es «Stan» de Lofi Fruits);
    #    las del disco casi cuentan («Lose Yourself 8 Mile»)
    album = set(_words(r.get("collectionName", "")))
    known = set(tw) | aw | set(feats) | set(tagtext.split())
    real = [w for w in qw if w not in _FILLER] or qw
    s -= 3 * sum(0.1 if w in album else 1.0 for w in real if w not in known) / len(real)
    # 4) versiones raras (directo, remix, karaoke…) solo si se piden, o si pides al invitado del remix
    asked_feat = bool(feats) and any(w in qs for w in feats)
    bad = {m.group(1) for m in _BAD.finditer(tagtext)}
    if bad - qs and not asked_feat:
        s -= 3.0
    elif _MILD.search(tagtext) and not asked_feat:
        s -= 0.8
    if _BAD_ARTIST.search(" ".join(_words(r.get("artistName", "")))) and not _BAD_ARTIST.search(qtext):
        s -= 4.0
    # 4b) la original antes que la versión de otro: si no pides artista, una del mismo título de otro artista que
    #     el catálogo pone por delante y salió antes delata que esta es una versión («Jacob and the Stone»)
    if later and segs and (" ".join(segs[0]), _norm(base)) in later and not set(segs[0]) <= qs:
        s -= 1.5
    coll = " ".join(_words(r.get("collectionName", "")))
    if (m := _BAD_ALBUM.search(coll)) and m.group(1) not in qs:
        s -= 1.5
    # 5) el disco original antes que recopilatorios, bandas sonoras o la cara B de otro single
    if _COMPILATION.search(coll) and not _COMPILATION.search(qtext):
        s -= 0.7
    if _norm(r.get("collectionArtistName", "")) in _VARIOUS:
        s -= 0.2
    if _SOUNDTRACK.search(coll):
        s -= 0.2
    single = re.match(r"^(.*?)\s+-\s+(?:single|ep)$", r.get("collectionName", ""), re.I)
    if single and _norm(_parts(single.group(1))[0]) != _norm(base):
        s -= 0.8
    if _EDITION.search(coll):
        s -= 0.1
    if re.search(r"\s(?:19|20)\d\d$", _parts(r.get("collectionName", ""))[0]):  # «Superventas 2020», «VERANO … 2024»
        s -= 0.4
    # 6) la versión explícita antes que la censurada; y que se pueda escuchar
    s += _RATING.get(r.get("trackExplicitness", ""), 0.0)
    if r.get("isStreamable") is False:
        s -= 5.0
    # 7) desempates: el artista que más veces sale con ese título (el original tiene remixes, versiones,
    #    recopilatorios; una versión de otro, uno o dos), lo que el catálogo pone antes, el primer disco y
    #    las primeras pistas (menos saltos hasta llegar)
    s += 0.25 * min(votes[(" ".join(segs[0]) if segs else "", _norm(base))] - 1, 3)
    s -= 0.005 * min(pos, 25)
    s -= 0.3 * (int(r.get("discNumber") or 1) > 1)
    s -= 0.01 * min(int(r.get("trackNumber") or 1), 30)
    return s


def _pick(query: str, pool: dict, found: list[dict] | None = None) -> dict | None:
    title, _ = _split_query(query)
    votes = Counter()
    for r, _ in pool.values():
        segs = _artist_segments(r.get("artistName", ""))
        votes[(" ".join(segs[0]) if segs else "", _norm(_parts(r.get("trackName", ""))[0]))] += 1
    later = _later_versions(found or [])
    return max(pool.values(), key=lambda x: _score(query, title, x[0], x[1], votes, later), default=(None, 0))[0]


def _key(r: dict) -> tuple[str, str]:
    """(artista principal, título base): «Creep (Acoustic)» de Radiohead → ('radiohead', 'creep')."""
    segs = _artist_segments(r.get("artistName", ""))
    return (" ".join(segs[0]) if segs else "", _norm(_parts(r.get("trackName", ""))[0]))


def _later_versions(found: list[dict]) -> set[tuple[str, str]]:
    """Las (artista, título) que parecen versiones de otra: hay una con el mismo título, de otro artista, que el
    catálogo pone antes (se escucha más) y salió antes. Así «Jacob and the Stone» es la de Emile Mosseri (2021, la
    primera de la lista) y no la de Andrew Christison (2024), aunque esta sea un single y aquella una banda sonora.
    La primera de la lista nunca cuenta como versión: si es otra canción con el mismo título, manda el catálogo."""
    best: dict[tuple[str, str], tuple[int, str]] = {}  # (artista, título) → (mejor posición, fecha más antigua)
    for i, r in enumerate(found):
        if _BAD_ARTIST.search(" ".join(_words(r.get("artistName", "")))):
            continue  # «Piano Covers», «Karaoke…»: ni cuentan ni hacen falta
        key = _key(r)
        if not key[0] or not key[1]:
            continue
        date = (r.get("releaseDate") or "9999")[:10]
        pos, old = best.get(key, (i, date))
        best[key] = (min(pos, i), min(old, date))
    later = set()
    for (artist, title), (pos, date) in best.items():
        if any(t == title and a != artist and p < pos and d < date for (a, t), (p, d) in best.items()):
            later.add((artist, title))
    return later


def _deezer_lead(title: str) -> str | None:
    """Quién canta de verdad `title` cuando un artista lo domina claramente (Deezer, sin clave, ~0,2 s): la
    búsqueda de iTunes esconde las canciones explícitas, así que «Boulevard of Broken Dreams» de Green Day o
    «Tusa» de KAROL G ni salen y solo quedan versiones. None si no hay uno claro (p. ej. «Hallelujah»)."""
    url = f"https://api.deezer.com/search/track?q={urllib.parse.quote(title)}&limit=25"
    hit = _CACHE.get(url)
    if hit and time.time() - hit[0] < 600:
        data = hit[1]
    else:
        with urllib.request.urlopen(url, timeout=3) as r:
            data = json.load(r).get("data", [])
        _CACHE[url] = (time.time(), data)
    want, ranks = _norm(title), {}
    for t in data:
        if _norm(_parts(t.get("title", ""))[0]) == want and (name := (t.get("artist") or {}).get("name")):
            ranks[name] = max(ranks.get(name, 0), int(t.get("rank") or 0))
    top = sorted(ranks.items(), key=lambda x: x[1], reverse=True)
    if top and (len(top) == 1 or top[0][1] >= 1.3 * top[1][1]):
        return top[0][0]
    return None


def _deezer_artist(title: str) -> dict | None:
    """El artista de iTunes que domina `title` según Deezer (se busca en paralelo a la búsqueda de la canción)."""
    lead = _deezer_lead(title)
    if not lead:
        return None
    found = _get(f"https://itunes.apple.com/search?term={urllib.parse.quote(lead)}&entity=musicArtist"
                 f"&country={COUNTRY}&limit=3")
    return next((a for a in found if a.get("artistId") and _similar(a.get("artistName", ""), lead) >= 0.85), None)


def _rescue_hidden(best: dict, pool: dict, artist: dict | None) -> bool:
    """El artista que domina ese título (Deezer) no sale en la búsqueda de iTunes (su canción es explícita): esa
    canción suya al montón, que la consulta por artista sí la trae. Primero entre sus 25 más escuchadas (~0,6 s);
    solo si no está, entre 200 (~2,5 s). True si ha añadido algo."""
    if not artist:
        return False
    title = _key(best)[1]
    lead_key = " ".join((_artist_segments(artist.get("artistName", "")) or [[]])[0])
    if not title or any(_key(r) == (lead_key, title) for r, _ in pool.values()):
        return False  # ya está entre las candidatas: decide la puntuación
    for limit in (25, 200):
        songs = _get(f"https://itunes.apple.com/lookup?id={artist['artistId']}&entity=song&country={COUNTRY}"
                     f"&limit={limit}")
        hits = [(i, r) for i, r in enumerate(x for x in songs if x.get("wrapperType") == "track")
                if r.get("trackId") and _key(r)[1] == title]
        if hits:
            for i, r in hits:
                pool.setdefault(r["trackId"], (r, i))
            return True
    return False


def _lead_artist_songs(found: list[dict], best: dict, pool: dict) -> bool:
    """Lo primero del catálogo con ese título es una versión rara de otro artista («Creep (Acoustic)» de
    Radiohead) y su versión normal no ha salido (la búsqueda no trae las explícitas): sus canciones al montón.
    True si ha añadido algo (una consulta más, solo en este caso)."""
    title = _key(best)[1]
    lead = next((r for r in found if _key(r)[1] == title and r.get("artistId")
                 and not _BAD_ARTIST.search(" ".join(_words(r.get("artistName", ""))))), None)
    if lead is None or _key(lead)[0] == _key(best)[0]:
        return False
    if any(_key(r) == _key(lead) and not _BAD.search(_OK_VERSION.sub("", " ".join(_parts(r.get("trackName", ""))[2])))
           for r, _ in pool.values()):
        return False  # su versión normal ya está: que decida la puntuación
    songs = _get(f"https://itunes.apple.com/lookup?id={lead['artistId']}&entity=song&country={COUNTRY}&limit=200")
    added = False
    for i, r in enumerate(x for x in songs if x.get("wrapperType") == "track"):
        if r.get("trackId") and r["trackId"] not in pool:
            pool[r["trackId"]] = (r, i)
            added = True
    return added


def _artist_ids(query: str, results: list[dict]) -> list[int]:
    """Artistas pedidos en la consulta (para buscar entre sus canciones, que sí incluyen las explícitas)."""
    qs = set(_words(query))
    full, primary = [], []
    for r in results:
        segs = _artist_segments(r.get("artistName", ""))
        if segs and r.get("artistId"):
            if {w for s in segs for w in s} <= qs:
                full.append(r["artistId"])
            elif set(segs[0]) <= qs:
                primary.append(r["artistId"])
    ids = list(dict.fromkeys(full + primary))
    if not ids:  # el artista no salió en la búsqueda (p. ej. todas sus versiones son explícitas)
        _, artist = _split_query(query)
        if artist:
            found = _get(f"https://itunes.apple.com/search?term={urllib.parse.quote(artist)}&entity=musicArtist"
                         f"&country={COUNTRY}&limit=3")
            ids = [a["artistId"] for a in found if _similar(a.get("artistName", ""), artist) >= 0.85][:1]
    return ids[:2]


def _good_enough(query: str, r: dict) -> bool:
    """La mejor de la búsqueda ya es la buena (título y artista pedidos, versión normal, sin censura, de
    un disco suyo): no hace falta mirar las canciones del artista."""
    qs = set(_words(query))
    base, _, tags = _parts(r.get("trackName", ""))
    segs = _artist_segments(r.get("artistName", ""))
    coll = " ".join(_words(r.get("collectionName", "")))
    return (r.get("trackExplicitness") != "cleaned" and bool(segs) and set(segs[0]) <= qs
            and set(_words(base)) <= qs and not _BAD.search(_OK_VERSION.sub("", " ".join(tags)))
            and not _COMPILATION.search(coll) and not _BAD_ALBUM.search(coll))


def _best_song(query: str) -> dict | None:
    """La canción del catálogo que mejor encaja con lo pedido («Título - Artista», «Título Artista»,
    «Título de Artista» o solo el título).
    Ojo con la búsqueda de iTunes: nunca devuelve canciones explícitas (solo las «cleaned»), y las quita
    DESPUÉS de cortar por `limit` (con limit=1 a veces no sale nada). Las que solo existen en explícito
    («Tusa») ni aparecen. Por eso se piden 25 y, si se nombra a un artista, se miran también sus
    canciones más escuchadas (la consulta por artista sí trae las explícitas)."""
    term = re.sub(r"\s+[-–—]\s+", " ", query.strip())
    if not _words(term):
        return None
    title, artist = _split_query(query)
    dz: dict = {}
    if not artist:  # sin artista pedido: a la vez, quién la canta de verdad (por si iTunes la esconde)
        def ask_deezer() -> None:
            try:
                dz["artist"] = _deezer_artist(title or term)
            except Exception:  # noqa: BLE001  sin Deezer, como siempre
                pass
        dz_thread = threading.Thread(target=ask_deezer, daemon=True)
        dz_thread.start()
    found = _get(f"https://itunes.apple.com/search?term={urllib.parse.quote(term)}&entity=song"
                 f"&country={COUNTRY}&limit=25")
    pool = {r["trackId"]: (r, i) for i, r in enumerate(found) if r.get("trackId")}
    best = _pick(query, pool, found)
    try:  # lo de abajo mejora la elección; si falla (red, límite de la API) vale lo de la búsqueda
        if best is None or not _good_enough(query, best):
            ids = _artist_ids(query, found)
            if best and best.get("trackExplicitness") == "cleaned" and best.get("artistId") not in ids:
                ids.append(best["artistId"])  # «Lose Yourself 8 Mile»: es suya, y seguro que la tiene sin censura
            for aid in ids[:2]:
                songs = _get(f"https://itunes.apple.com/lookup?id={aid}&entity=song&country={COUNTRY}&limit=200")
                for i, r in enumerate(x for x in songs if x.get("wrapperType") == "track"):
                    pool.setdefault(r.get("trackId"), (r, i))
            pool.pop(None, None)
            best = _pick(query, pool, found)
            if best and not ids and _lead_artist_songs(found, best, pool):  # sin artista pedido: la del original
                best = _pick(query, pool, found)
            if best and not artist:
                dz_thread.join(timeout=1.5)
                if _rescue_hidden(best, pool, dz.get("artist")):
                    best = _pick(query, pool, found)
        if best and best.get("trackExplicitness") == "cleaned":  # canción poco conocida: su disco sin censura
            best = _explicit_twin(best) or best
    except Exception:  # noqa: BLE001
        pass
    return best


def _explicit_twin(r: dict) -> dict | None:
    """La misma canción en la edición explícita del mismo disco (la búsqueda solo da la «cleaned»)."""
    if not r.get("artistId"):
        return None
    albums = _get(f"https://itunes.apple.com/lookup?id={r['artistId']}&entity=album&country={COUNTRY}&limit=200")
    want, base = _norm(r.get("collectionName", "")), _norm(_parts(r["trackName"])[0])
    for a in albums:
        if a.get("collectionExplicitness") == "explicit" and _norm(a.get("collectionName", "")) == want:
            songs = _get(f"https://itunes.apple.com/lookup?id={a['collectionId']}&entity=song&country={COUNTRY}")
            same = [x for x in songs if x.get("wrapperType") == "track" and x.get("isStreamable") is not False
                    and _norm(_parts(x.get("trackName", ""))[0]) == base]
            if same:  # mejor con el mismo nombre exacto (mismos invitados)
                return next((x for x in same if _norm(x["trackName"]) == _norm(r["trackName"])), same[0])
    return None


def _find_song(query: str) -> tuple[dict | None, list[str]]:
    """(la canción del catálogo que mejor encaja, sugerencias si ninguna se parece a lo pedido)."""
    best = _best_song(query)
    if best and _coverage(query, f"{best.get('trackName', '')} {best.get('artistName', '')} "
                                 f"{best.get('collectionName', '')}") >= 0.6:
        return best, []
    try:
        if fuzzy := _fuzzy_by_artist(query):  # título mal oído («Confidence Chance» de Hans Zimmer)
            return fuzzy, []
    except Exception:  # noqa: BLE001
        pass
    return None, [f"{best.get('trackName')} de {best.get('artistName')}"] if best else []


def _fuzzy_by_artist(query: str) -> dict | None:
    """Whisper a veces oye mal el título pero bien el artista: entre las canciones de ese artista, la que más
    suena parecido, solo si se parece bastante y claramente más que la siguiente (si no, mejor preguntar)."""
    title, artist = _split_query(query)
    if not title or not artist:
        return None
    a = _search(artist, "musicArtist")
    if not a or _similar(artist, a.get("artistName", "")) < 0.8:
        return None
    songs = [s for s in _get(f"https://itunes.apple.com/lookup?id={a['artistId']}&entity=song"
                             f"&country={COUNTRY}&limit=200") if s.get("wrapperType") == "track"]
    best: dict[str, tuple[float, dict]] = {}
    for s in songs:
        name = _norm(_short(s.get("trackName", "")))
        if name and name not in best:  # la primera (la más escuchada) de cada título
            best[name] = (difflib.SequenceMatcher(None, _norm(title), name).ratio(), s)
    ranked = sorted(best.values(), key=lambda x: x[0], reverse=True)
    if not ranked or ranked[0][0] < 0.6 or (len(ranked) > 1 and ranked[0][0] - ranked[1][0] < 0.12):
        return None
    return ranked[0][1]


_HISTORY = Path.home() / ".jarvis" / "music_artists"


def _remember_artist(name: str) -> None:
    try:
        names = [n for n in (_HISTORY.read_text().splitlines() if _HISTORY.exists() else []) if n != name]
        _HISTORY.write_text("\n".join(([name] + names)[:60]))
    except OSError:
        pass


_SONGS = Path.home() / ".jarvis" / "music_songs"


def _remember_song(name: str) -> None:
    """Títulos que ya has puesto, para que Whisper los reconozca la próxima vez («Jacob and the Stone»)."""
    name = _short(name)
    try:
        names = [n for n in (_SONGS.read_text().splitlines() if _SONGS.exists() else []) if n != name]
        _SONGS.write_text("\n".join(([name] + names)[:15]))
    except OSError:
        pass


POPULAR = ("Adele, Queen, AC/DC, Coldplay, Estopa, Rosalía, Bad Bunny, Shakira, Taylor Swift, Ed Sheeran, "
           "Imagine Dragons, Dua Lipa, The Weeknd, Bizarrap, Quevedo, Aitana, Melendi, Extremoduro, Fito y "
           "Fitipaldis, Mecano, Alejandro Sanz, Pablo Alborán, Beyoncé, Rihanna, Eminem, Drake, Metallica, "
           "Nirvana, Guns N' Roses, Bon Jovi, Michael Jackson, The Beatles, Pink Floyd, Led Zeppelin, Eagles, "
           "Bruno Mars, Billie Eilish, Harry Styles, Karol G, Myke Towers, Rauw Alejandro, Duki, Sen Senra")


def _known_artists() -> list[str]:
    mine = _HISTORY.read_text().splitlines() if _HISTORY.exists() else []
    return list(dict.fromkeys(mine + [a.strip() for a in POPULAR.split(",")]))


def _resolve_artist(name: str) -> tuple[str | None, list[str]]:
    """(nombre en Apple Music, sugerencias). Whisper a veces oye mal los nombres («Adelaide» por «Adele»),
    así que primero se miran tus artistas y los conocidos; luego solo coincidencias casi exactas del
    catálogo. None si no está claro (entonces se pregunta)."""
    known = _known_artists()
    best_known = max(known, key=lambda n: _similar(n, name), default=None)
    if best_known and _similar(best_known, name) >= 0.75:
        return best_known, [best_known]
    url = (f"https://itunes.apple.com/search?term={urllib.parse.quote(name)}&entity=musicArtist"
           f"&country={COUNTRY}&limit=5")
    with urllib.request.urlopen(url, timeout=10) as r:
        names = list(dict.fromkeys(x["artistName"] for x in json.load(r).get("results", [])))
    close = [n for n in names if _similar(n, name) >= 0.9]  # en orden del catálogo (≈ popularidad)
    if close:
        return close[0], names
    near_known = sorted(known, key=lambda n: -_similar(n, name))[:2]
    return None, list(dict.fromkeys([n for n in near_known if _similar(n, name) >= 0.5] + names[:2]))


def _artist_hit(artist: str) -> dict | None:
    """La canción más popular del artista (el catálogo las ordena por popularidad). Se pone con su disco,
    que suele ser un recopilatorio o su disco más conocido: detrás siguen más éxitos.
    (El «Reproducir» de la página del artista en Apple Music pone su último lanzamiento, no sus éxitos.)"""
    url = (f"https://itunes.apple.com/search?term={urllib.parse.quote(artist)}&entity=song&attribute=artistTerm"
           f"&country={COUNTRY}&limit=10")
    with urllib.request.urlopen(url, timeout=10) as r:
        results = json.load(r).get("results", [])
    want = _norm(artist)
    return next((x for x in results if _norm(x.get("artistName", "")) == want),
                next((x for x in results if want in _norm(x.get("artistName", ""))), None))


def _music_pid() -> int | None:
    """PID de Música, consultado al sistema (la lista de apps de NSWorkspace puede estar desfasada)."""
    out = subprocess.run(["pgrep", "-x", "Music"], capture_output=True, text=True).stdout.split()
    return int(out[0]) if out else None


class _AX:
    def __init__(self) -> None:
        import ApplicationServices as AS
        from AppKit import NSWorkspace
        self.AS = AS
        pid = _music_pid()
        self.app = AS.AXUIElementCreateApplication(pid) if pid else None

    def attr(self, el, name):
        err, v = self.AS.AXUIElementCopyAttributeValue(el, name, None)
        return v if err == 0 else None

    def actions(self, el) -> list[str]:
        err, v = self.AS.AXUIElementCopyActionNames(el, None)
        return list(v) if err == 0 and v else []

    def title(self, el) -> str:
        return " ".join(str(x) for x in (self.attr(el, "AXTitle"), self.attr(el, "AXDescription")) if x)

    def press(self, el) -> bool:
        return self.AS.AXUIElementPerformAction(el, "AXPress") == 0

    def windows(self) -> list:
        return list(self.attr(self.app, "AXWindows") or []) if self.app is not None else []

    def find_all(self, root, pred, limit: int = 8000) -> list:
        out, stack, seen = [], [(root, 0)], 0
        while stack and seen < limit:
            el, depth = stack.pop()
            seen += 1
            if pred(el):
                out.append(el)
            if depth < 40:
                stack.extend((ch, depth + 1) for ch in (self.attr(el, "AXChildren") or []))
        return out

    def point(self, el) -> tuple[float, float] | None:
        """Posición (x, y) de un elemento o ventana."""
        v = self.attr(el, "AXPosition")
        if v is None:
            return None
        ok, pt = self.AS.AXValueGetValue(v, self.AS.kAXValueCGPointType, None)
        return (pt.x, pt.y) if ok else None

    def alive(self, el) -> bool:
        return self.attr(el, "AXRole") is not None

    def popup_menus(self) -> list:
        """Menús desplegables abiertos (no los de la barra de menús)."""
        out = []
        for ch in self.attr(self.app, "AXChildren") or []:
            if self.attr(ch, "AXRole") == "AXMenu":
                out.append(ch)
        for w in self.windows():
            out += self.find_all(w, lambda el: self.attr(el, "AXRole") == "AXMenu", limit=3000)
        return out

    def close_menus(self) -> None:
        """Un menú abierto bloquea Música (deja de responder a AppleScript): siempre lo cerramos."""
        for m in self.popup_menus():
            self.AS.AXUIElementPerformAction(m, "AXCancel")


def _near_title(ax: _AX, el, want: str) -> bool:
    """¿Este elemento está en el mismo bloque que el título esperado? (sube unos niveles y busca el texto)"""
    node = el
    for _ in range(6):
        node = ax.attr(node, "AXParent")
        if node is None:
            return False
        texts = ax.find_all(node, lambda x: ax.attr(x, "AXRole") in ("AXStaticText", "AXHeading"), limit=600)
        if any(want == _norm(ax.title(t) or str(ax.attr(t, "AXValue") or "")) for t in texts):
            return True
    return False


def _ensure_music_running() -> bool:
    """Deja Música abierta y con su ventana visible (con la ventana invisible no carga páginas), sin
    ponerla delante. Devuelve True si su ventana acaba de aparecer (entonces hay que subir la tuya)."""
    appeared = False
    if _AX().app is None:
        subprocess.run(["open", "-g", "-a", "Music"])
        for _ in range(40):
            time.sleep(0.25)
            if _AX().app is not None:
                break
        time.sleep(1.0)
        appeared = True
    if _osa('tell application "Music" to return visible of browser window 1', timeout=8) != "true":
        _osa('tell application "Music" to set visible of browser window 1 to true', timeout=8)
        appeared = True
    for _ in range(20):
        if _AX().windows():
            break
        time.sleep(0.25)
    return appeared


class _Background:
    """Música trabaja en segundo plano: nunca se pone delante ni te quita el foco.

    Los enlaces se abren con `open -g` (sin activar Música) y los botones se pulsan por accesibilidad,
    que funciona con la app en segundo plano. Si su ventana estaba minimizada, al abrir el enlace macOS
    la vuelve a sacar: en ese instante se vuelven a poner tus ventanas por encima y se deja detrás."""

    ACTIVE: "_Background | None" = None

    def __init__(self) -> None:
        self.prev = None
        self.was_hidden = False

    def __enter__(self) -> "_Background":
        from AppKit import NSWorkspace
        front = NSWorkspace.sharedWorkspace().frontmostApplication()
        if front is not None and front.bundleIdentifier() != "com.apple.Music":
            self.prev = front
        appeared = _ensure_music_running()
        ax = _AX()
        self.was_hidden = appeared or any(ax.attr(w, "AXMinimized") for w in ax.windows())
        if appeared:
            self.cover()
        _Background.ACTIVE = self
        return self

    def cover(self) -> None:
        """Si la ventana de Música acaba de aparecer, tu ventana vuelve a quedar por encima (se «sube» por
        accesibilidad: reactivar tu app no sirve si ya está activa)."""
        if not self.was_hidden or self.prev is None:
            return
        self.was_hidden = False
        if self.prev.processIdentifier() == os.getpid():  # la ventana de Jarvis: por accesibilidad la subiría
            _raise_own_windows()                           # este hilo y AppKit cerraría la app
            return
        import ApplicationServices as AS
        app = AS.AXUIElementCreateApplication(self.prev.processIdentifier())
        err, wins = AS.AXUIElementCopyAttributeValue(app, "AXWindows", None)
        for w in reversed(list(wins or [])[:3]):  # de atrás hacia delante: la suya queda arriba del todo
            AS.AXUIElementPerformAction(w, "AXRaise")

    def __exit__(self, *exc) -> None:
        _Background.ACTIVE = None


def _raise_own_windows() -> None:
    """Vuelve a poner encima las ventanas visibles de Jarvis. AppKit solo deja tocarlas desde el hilo principal."""
    from AppKit import NSApplication
    from PyObjCTools import AppHelper

    def lift() -> None:
        wins = [w for w in NSApplication.sharedApplication().orderedWindows() if w.isVisible()][:3]
        for w in reversed(wins):  # de atrás hacia delante, como con las de otras apps
            w.orderFront_(None)

    AppHelper.callAfter(lift)


def _open_in_music(url: str, ready, expect: str = "") -> tuple[_AX, list]:
    """Abre el enlace en Música EN SEGUNDO PLANO y devuelve los elementos buscados de la página nueva.

    Música guarda las páginas anteriores ocultas (para el botón «Atrás»), así que el botón «Reproducir»
    de antes sigue existiendo: se descartan los que ya había y se prefiere el que está junto al título
    esperado (`expect`: disco o artista)."""
    from CoreFoundation import CFEqual
    ax0 = _AX()
    old = [el for w in ax0.windows() for el in ax0.find_all(w, ready(ax0))] if ax0.app is not None else []
    subprocess.run(["open", "-g", url.replace("https://", "music://")])
    start = time.time()
    want = _norm(expect)
    while time.time() - start < 14:
        time.sleep(0.2)
        ax = _AX()
        wins = ax.windows()
        if wins and _Background.ACTIVE is not None:
            _Background.ACTIVE.cover()
        if not wins:
            continue
        found = [el for w in wins for el in ax.find_all(w, ready(ax))]
        fresh = [el for el in found if not any(CFEqual(el, o) for o in old)]
        if want:
            near = [el for el in fresh or found if _near_title(ax, el, want)]
            if near:
                return ax, near
            if time.time() - start < 6:
                continue  # la página nueva aún no muestra su título
        if fresh:
            return ax, fresh
        if found and time.time() - start > 3:  # ya estábamos en esa misma página: lo de antes vale
            return ax, found
    return _AX(), []


def _in_toolbar(ax: _AX, el) -> bool:
    """¿Está en la barra superior de Música (los ▶ ◀◀ ▶▶ generales)?"""
    node = el
    for _ in range(12):
        node = ax.attr(node, "AXParent")
        if node is None:
            return False
        if ax.attr(node, "AXRole") == "AXToolbar":
            return True
        if ax.attr(node, "AXRole") == "AXWindow":  # sin barra identificable: por posición (≈ primeros 80 px)
            win_p, el_p = ax.point(node), ax.point(el)
            return bool(win_p and el_p) and el_p[1] - win_p[1] < 80  # type: ignore[index]
    return False


def _page_play_button(ax: _AX):
    # El botón rojo «Reproducir» de la página (artista o disco). En los discos lleva título; en los artistas
    # solo descripción. El ▶ general de la barra superior también se llama «reproducir»: lo descartamos.
    def pred(el) -> bool:
        if ax.attr(el, "AXRole") != "AXButton" or ax.attr(el, "AXEnabled") is not True:
            return False
        label = str(ax.attr(el, "AXTitle") or ax.attr(el, "AXDescription") or "").lower()
        return label in ("reproducir", "play") and not _in_toolbar(ax, el)
    return pred


def _play_page(url: str, expect: str = "") -> bool:
    """Artista o disco: su botón «Reproducir» (cuando la página ya muestra `expect` como título)."""
    ax, buttons = _open_in_music(url, _page_play_button, expect)

    def top(el) -> float:  # el de la cabecera (el más arriba), no el de una tarjeta como «último lanzamiento»
        pt = ax.point(el)
        return pt[1] if pt else 1e9
    buttons.sort(key=top)
    time.sleep(0.3)  # la página acaba de aparecer: si se pulsa al instante, a veces Música no hace caso
    for _ in range(3):
        if buttons and ax.press(buttons[0]):
            return True
        time.sleep(0.6)
        ax = _AX()
        buttons = [el for w in ax.windows() for el in ax.find_all(w, _page_play_button(ax))]
    return False


def _album_position(result: dict) -> tuple[int, int]:
    """Posición de la canción en su disco completo (contando discos anteriores) y total de pistas."""
    try:
        url = f"https://itunes.apple.com/lookup?id={result['collectionId']}&entity=song&country={COUNTRY}"
        with urllib.request.urlopen(url, timeout=10) as r:
            songs = [x for x in json.load(r).get("results", [])  # sin los videoclips, que no están en el disco
                     if x.get("wrapperType") == "track" and x.get("kind", "song") == "song"]
        songs.sort(key=lambda x: (x.get("discNumber", 1), x.get("trackNumber", 0)))
        idx = next(i for i, x in enumerate(songs) if x.get("trackId") == result.get("trackId"))
        return idx, len(songs)
    except Exception:  # noqa: BLE001
        return max(0, int(result.get("trackNumber", 1)) - 1), int(result.get("trackCount", 30))


def _play_song(result: dict, start: bool = True) -> bool:
    """Canción del catálogo: se reproduce su disco (en pausa) y se avanza hasta ella, comprobando el nombre.
    Es lo único fiable sin ratón: Música no deja elegir una canción suelta del catálogo por AppleScript.
    Con start=False se queda preparada en pausa."""
    name = result["trackName"]
    idx, total = _album_position(result)
    album, url = result.get("collectionName", ""), result["collectionViewUrl"].split("?")[0]

    def album_started() -> bool:
        out = _osa('tell application "Music" to if player state is playing then return (album of current track)',
                   timeout=5)
        return bool(out) and not out.startswith("Error") and _norm(album)[:15] in _norm(out)

    for _ in range(2):  # si el disco no arranca en ~5 s, se vuelve a pulsar «Reproducir» una vez
        if not _play_page(url, album):
            return False
        started = False
        for _ in range(25):
            if album_started():
                started = True
                break
            time.sleep(0.2)
        if started:
            break
    else:
        return False
    _osa('tell application "Music" to pause', timeout=5)  # …y lo pausamos para que no se oigan los saltos
    if idx:
        _osa(f'tell application "Music"\n repeat {idx} times\n  next track\n end repeat\nend tell', timeout=15)
    # Comprobación: si el número de pista no cuadraba (ediciones con pistas de más o de menos), se avanza o se
    # retrocede según el disco y la pista hasta dar con ella.
    want = (int(result.get("discNumber") or 1), int(result.get("trackNumber") or 0))
    found, seen = False, set()
    for _ in range(min(total, 40)):
        out = _osa('tell application "Music" to return (name of current track) & tab & '
                   '(disc number of current track as text) & tab & (track number of current track as text)', timeout=5)
        if out.startswith("Error"):
            break
        current, d, t = (out.split("\t") + ["", "", ""])[:3]
        if _norm(_short(current)) == _norm(_short(name)):
            found = True
            break
        here = (int(d) if d.isdigit() and int(d) else 1, int(t) if t.isdigit() else 0)
        if here in seen:  # ya hemos pasado por aquí: en este disco no está
            break
        seen.add(here)
        back = here > want and want[1] > 0 and here[1] > 0
        _osa(f'tell application "Music" to {"previous" if back else "next"} track', timeout=5)
    if start:
        _osa('tell application "Music" to play', timeout=5)
    return found or start  # para sonar vale el disco; para guardarla tiene que ser justo esa


# ---------------------------------------------------------------- herramienta
_LAST = Path.home() / ".jarvis" / "music_last.json"
_resolved: str = ""  # la canción exacta que acaba de poner el catálogo («Cornfield Chase - Hans Zimmer»)


def _save_last(args: dict) -> None:
    """Lo último que ha sonado porque lo pediste: «ponla otra vez» lo vuelve a poner (aunque reinicies Jarvis
    o cierres Música)."""
    try:
        _LAST.write_text(json.dumps(args, ensure_ascii=False))
    except OSError:
        pass


def reciente(segundos: float = 20 * 60) -> bool:
    """¿Ha sonado algo pedido hace poco? («pon la original» habla de eso)"""
    try:
        return time.time() - _LAST.stat().st_mtime < segundos
    except OSError:
        return False


def last_request() -> dict | None:
    try:
        d = json.loads(_LAST.read_text())
        return d if isinstance(d, dict) and (d.get("query") or d.get("playlist")) else None
    except (OSError, ValueError):
        return None


def play(query: str, kind: str = "auto", show: bool = False, playlist: str = "", n: int = 0,
         options: list[dict] | None = None) -> str:
    """show=True solo si pides ver la app («ábreme Música y pon…»): entonces se pone delante.
    playlist: busca `query` (canción o artista) dentro de esa playlist tuya; con `query` vacío, una cualquiera.
    kind="pista" + n: la canción n.º n de ese disco o banda sonora («la segunda canción de Interstellar»).
    options: «pon X o Y»: la primera de ellas que exista."""
    query = re.sub(r'["«»“”„]', "", query or "").strip()  # la transcripción pone comillas: la biblioteca no la encontraba
    if sys.platform == "win32":  # en Windows suena en el reproductor de Jarvis (winmusic.py), no en Música
        from . import winmusic
        return winmusic.play(query, kind, show, playlist, n, options)
    if options:
        result = ""
        for opt in options:
            result = play(**{k: v for k, v in opt.items() if k != "show"}, show=show)
            if not result.startswith("Error: no encuentro"):
                break
        return result
    global _resolved
    with _LOCK:
        _resolved = ""
        try:
            result = _play(query, kind, playlist, n)
        finally:
            try:
                _AX().close_menus()  # pase lo que pase, Música no se queda con un menú abierto
            except Exception:  # noqa: BLE001
                pass
        if not result.startswith("Error"):
            _save_last({"query": _resolved, "kind": "cancion"} if _resolved
                       else {"query": query, "kind": kind, "playlist": playlist})
        if show:
            show_app()
        return result


def show_app() -> None:
    _osa('tell application "Music"\n activate\n try\n  set minimized of browser window 1 to false\n'
         '  set visible of browser window 1 to true\n end try\nend tell', timeout=8)


def _play(query: str, kind: str = "auto", playlist: str = "", n: int = 0) -> str:
    kind = (kind or "auto").lower().replace("canción", "cancion").replace("álbum", "album")
    query, playlist = (query or "").strip(), (playlist or "").strip()
    if playlist and kind == "playlist" and not query:  # la playlist entera, desde el principio
        query, playlist = playlist, ""
    if playlist:
        return _play_in_playlist(query, playlist)
    if kind == "pista":
        with _Background():
            return _play_catalog(query, kind, n)
    if kind == "cancion" and (again := _restart_if_loaded(query)):
        return again
    if lib := _play_library(query, kind):
        return lib
    with _Background():  # lo del catálogo, en segundo plano: Música no se pone delante
        return _play_catalog(query, kind)


def _restart_if_loaded(query: str) -> str | None:
    """«Ponla otra vez» con la canción aún cargada en Música (sonando, en pausa o acabada): desde el principio al
    momento, sin volver a abrir su disco (eso tarda ~3 s). None si Música está cerrada o tiene otra."""
    title, artist = _split_query(query)
    if not title or _music_pid() is None:  # cerrada: no la abrimos solo para mirar
        return None
    out = _osa('tell application "Music"\n try\n  return (name of current track) & "|" & (artist of current track)\n'
               ' end try\n return ""\nend tell', timeout=5)
    name, _, cur_artist = out.partition("|")
    if out.startswith("Error") or not name or _norm(_short(name)) != _norm(_short(title)) \
            or not (_norm(artist) in _norm(cur_artist) or _norm(cur_artist) in _norm(artist)):
        return None
    _osa('tell application "Music"\n set player position to 0\n play\nend tell', timeout=5)
    time.sleep(0.3)
    return _playing_msg() or None


def _not_found(query: str, suggestions: list[str]) -> str:
    alt = f" Lo más parecido: {', '.join(suggestions)}." if suggestions else ""
    return (f"Error: no encuentro «{query}» en Apple Music.{alt} No pongas otra cosa ni pruebes nombres: "
            "pregúntale al usuario si se refiere a alguna sugerencia o cómo se escribe.")


def _album_track(query: str, n: int) -> dict | None:
    """La canción n.º n del disco o banda sonora que más se parece a `query` («Interestelar» → la de Hans Zimmer)."""
    albums = _get(f"https://itunes.apple.com/search?term={urllib.parse.quote(query)}&entity=album"
                  f"&country={COUNTRY}&limit=5")
    album = next((a for a in albums if int(a.get("trackCount") or 0) >= n), None)
    if album is None:
        return None
    tracks = [t for t in _get(f"https://itunes.apple.com/lookup?id={album['collectionId']}&entity=song"
                              f"&country={COUNTRY}") if t.get("wrapperType") == "track"]
    tracks.sort(key=lambda t: (int(t.get("discNumber") or 1), int(t.get("trackNumber") or 0)))
    return tracks[n - 1] if 0 < n <= len(tracks) else None


def _play_catalog(query: str, kind: str, n: int = 0) -> str:
    global _resolved
    try:
        if kind == "pista":
            r = _album_track(query, n)
            if r is None:
                return _not_found(f"la canción {n} de {query}", [])
            ok = _play_song(r)
            want = r.get("trackName", "")
            _resolved = f"{want} - {r.get('artistName', '')}"
        elif kind == "artista":
            name, suggestions = _resolve_artist(query)
            if name is None:
                return _not_found(query, suggestions)
            r = _artist_hit(name)
            if r is None:
                return _not_found(query, [name])
            ok = _play_song(r)
            want = r.get("artistName", "")
        elif kind == "album":
            r = _search(query, "album")
            if r is None or _coverage(query, f"{r.get('collectionName', '')} {r.get('artistName', '')}") < 0.6:
                return _not_found(query, [f"{r.get('collectionName')} de {r.get('artistName')}"] if r else [])
            ok = bool(r) and _play_page(r["collectionViewUrl"], r.get("collectionName", ""))
            want = r and r.get("artistName", "")
        else:
            r, sug = _find_song(query)
            if r is None:  # nada se parece a lo pedido: no ponemos otra cosa
                return _not_found(query, sug)
            ok = _play_song(r)
            want = r.get("trackName", "")
            _resolved = f"{want} - {r.get('artistName', '')}"
    except Exception as e:  # noqa: BLE001
        return f"Error: no he podido buscar en Apple Music ({e})."
    if not r:
        return f"Error: no encuentro «{query}» en Apple Music."
    for _ in range(15):  # comprobamos qué suena de verdad
        state, name, artist = now_playing()
        if state == "playing":
            break
        time.sleep(0.3)
    state, name, artist = now_playing()
    if state == "playing" and (_norm(str(want)) in _norm(name + artist)):
        if artist:
            _remember_artist(artist)
        if kind not in ("artista", "album") and name:
            _remember_song(name)
        return f"Sonando: {_label(name, artist)}."
    if state == "playing":
        return f"Está sonando {_label(name, artist)}, que no es exactamente lo que buscaba («{query}»)."
    return ("Error: he abierto Apple Music pero no ha empezado a sonar. "
            + ("" if ok else "No encontré el botón para reproducir; "
               f"puede que {PERMISSIONS_APP} no tenga permiso de Accesibilidad o que Música aún estuviera cargando."))


# ---------------------------------------------------------------- añadir a playlists (sin abrir nada)
_THIS_SONG = re.compile(r"^(?:esta|esto|la|lo|la actual|la de ahora)?\s*(?:canci[oó]n|tema)?\s*(?:actual|de ahora)?\s*"
                        r"(?:que (?:suena|est[aá] sonando|estoy escuchando|escucho))?$", re.I)


def _short(name: str) -> str:
    """«Hotel California (Remastered)» → «Hotel California» (para decirlo en voz alta)."""
    return re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", name).strip() or name


def _user_playlists(playable: bool = False) -> list[tuple[str, str]]:
    """(nombre, id) de tus playlists normales (no las inteligentes ni las carpetas). playable=True: también las
    inteligentes, que se pueden poner aunque no se les pueda añadir canciones."""
    which = "special kind is none" if playable else "smart is false and special kind is none"
    out = _osa('tell application "Music"\n set out to ""\n'
               f' repeat with p in (every user playlist whose {which})\n'
               '  set out to out & (persistent ID of p) & tab & (name of p) & linefeed\n end repeat\n'
               ' return out\nend tell', timeout=10)
    if out.startswith("Error"):
        return []
    return [(name, pid) for pid, _, name in (line.partition("\t") for line in out.splitlines()) if pid]


def _find_playlist(name: str, playable: bool = False) -> tuple[tuple[str, str] | None, list[str]]:
    """((nombre, id) o None, sugerencias). Tolera que el micro entienda «Regueton» por «Reggeton»."""
    pls = _user_playlists(playable)
    q = re.sub(r"^(?:la |mi |una )?(?:playlist|lista)(?: de reproducci[oó]n)?(?: de| que se llama| llamada)?\s+", "",
               name.strip(), flags=re.I)
    want = _norm(q)
    if not want:
        return None, []
    exact = [p for p in pls if _norm(p[0]) == want]
    if exact:
        return exact[0], []
    part = [p for p in pls if _norm(p[0]) and (want in _norm(p[0]) or _norm(p[0]) in want)]
    if len({_norm(p[0]) for p in part}) == 1:
        return part[0], []
    ranked = sorted(pls, key=lambda p: -_similar(p[0], q))
    if ranked and _similar(ranked[0][0], q) >= 0.8:
        return ranked[0], []
    return None, list(dict.fromkeys([p[0] for p in part] + [p[0] for p in ranked[:3] if _similar(p[0], q) >= 0.45]))[:4]


def _current() -> dict | None:
    """Lo que hay en el reproductor ahora (sonando, en pausa o parado con una canción cargada).
    Ojo: tras saltar pistas en pausa, Música dice «stopped» aunque tenga la canción puesta."""
    out = _osa('tell application "Music"\n try\n  set t to current track\n on error\n  return ""\n end try\n'
               ' return (player state as text) & tab & (name of t) & tab & (artist of t) & tab & (album of t)'
               ' & tab & (class of t as text) & tab & (persistent ID of t) & tab & (player position as text)\nend tell',
               timeout=5)
    parts = out.split("\t")
    if out.startswith("Error") or len(parts) < 7:
        return None
    try:
        pos = float(parts[6].replace(",", "."))
    except ValueError:
        pos = 0.0
    return {"state": parts[0], "name": parts[1], "artist": parts[2], "album": parts[3], "cls": parts[4],
            "pid": parts[5], "pos": pos}


def _library_track(name: str, artist: str) -> str | None:
    """Id de esa canción en tu biblioteca (mismo título y artista), si la tienes."""
    out = _osa(f'tell application "Music"\n set r to (every track of library playlist 1 whose name is "{_q(name)}"'
               f' and artist is "{_q(artist)}")\n if (count of r) > 0 then return persistent ID of item 1 of r\n'
               f' return ""\nend tell', timeout=10)
    return out if out and not out.startswith("Error") else None


def _library_search(query: str) -> tuple[str, str, str] | None:
    """(id, título, artista) de la canción de tu biblioteca que mejor encaja con lo pedido."""
    out = _osa(f'tell application "Music"\n set out to ""\n set r to (search library playlist 1 for "{_q(query)}"'
               f' only songs)\n repeat with i from 1 to (count of r)\n  if i > 15 then exit repeat\n'
               f'  set t to item i of r\n  set out to out & (persistent ID of t) & tab & (name of t) & tab & (artist of t)'
               f' & tab & (album of t) & linefeed\n end repeat\n return out\nend tell', timeout=10)
    best, best_score = None, 0.0
    for line in ("" if out.startswith("Error") else out).splitlines():
        pid, name, artist, album = (line.split("\t") + ["", "", "", ""])[:4]
        cov = _coverage(query, f"{name} {artist} {album}")
        score = cov + _similar(name, query) * 0.1
        if pid and cov >= 0.6 and score > best_score:
            best, best_score = (pid, name, artist), score
    return best


def _save_current(name: str, artist: str) -> str | None:
    """Guarda en tu biblioteca la canción del reproductor (del catálogo) y devuelve su id.
    Música solo deja copiar a la biblioteca la canción actual; tarda unos segundos en aparecer."""
    if pid := _library_track(name, artist):
        return pid
    if _osa('tell application "Music" to duplicate current track to source 1', timeout=15).startswith("Error"):
        return None
    for _ in range(40):
        time.sleep(0.3)
        if pid := _library_track(name, artist):
            return pid
    return None


def _cue(result: dict) -> bool:
    """Deja preparada en pausa una canción del catálogo, sin que se oiga (el disco arranca un instante)."""
    vol = _osa('tell application "Music" to return sound volume', timeout=5)
    _osa('tell application "Music" to set sound volume to 0', timeout=5)
    try:
        with _Background():
            return _play_song(result, start=False)
    finally:
        _osa('tell application "Music" to pause', timeout=5)
        if vol.isdigit():
            _osa(f'tell application "Music" to set sound volume to {vol}', timeout=5)


def _resume(prev: dict) -> None:
    """Vuelve a poner lo que sonaba antes de preparar otra canción (por detrás, después de contestar)."""
    with _LOCK:
        try:
            now = _current()
            if now and now["state"] == "playing":  # ya has puesto otra cosa: no la pisamos
                return
            lib = _library_track(prev["name"], prev["artist"]) if prev["cls"] != "URL track" else None
            if lib:
                _osa(f'tell application "Music"\n play (first track of library playlist 1 whose persistent ID is '
                     f'"{lib}")\n set player position to {prev["pos"]:.1f}\nend tell', timeout=10)
                return
            r = _search(f'{prev["name"]} {prev["artist"]}', "song")
            if r and _norm(r.get("trackName", "")) == _norm(prev["name"]) and _cue(r):
                _osa(f'tell application "Music"\n set player position to {prev["pos"]:.1f}\n play\nend tell', timeout=10)
        except Exception:  # noqa: BLE001  (es un extra: si falla, se queda en pausa)
            pass


def add_to_playlist(playlist: str, song: str = "", songs: list[str] | None = None) -> str:
    """Añade canciones a una de tus playlists sin abrir Música. `song` vacío = la que suena; `songs` = varias
    de una vez (se guardan en orden y al final vuelve a sonar lo de antes)."""
    if sys.platform == "win32":
        from . import winmusic
        return winmusic.add_to_playlist(playlist, song, songs)
    if isinstance(songs, str):
        songs = [songs]
    wanted = [s.strip() for s in [song or "", *(songs or [])] if s and s.strip()]
    wanted = list(dict.fromkeys(wanted)) or [""]  # sin repetidas; nada = la que suena
    with _LOCK:
        try:
            return _add_to_playlist(playlist, wanted)
        finally:
            try:
                _AX().close_menus()
            except Exception:  # noqa: BLE001
                pass


class _Fail(Exception):
    """No se ha podido añadir una canción: el texto es la frase entera (si era solo una) y `short`, el motivo
    corto para el resumen de una lista."""

    def __init__(self, msg: str, short: str) -> None:
        super().__init__(msg)
        self.short = short


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} y {items[-1]}"


def _add_to_playlist(playlist: str, songs: list[str]) -> str:
    if _music_pid() is None:
        with _Background():  # Música cerrada: se abre detrás, sin ponerse delante
            pass
    target, suggestions = _find_playlist(playlist)
    if target is None:
        alt = f" Las más parecidas: {', '.join(suggestions)}." if suggestions else ""
        return (f"Error: no encuentro tu playlist «{playlist}».{alt} Pregúntale al usuario a cuál se refiere "
                "(no la crees sin que te lo pida).")
    pl_name, pl_id = target
    before = _current()  # lo que sonaba: si hay que preparar canciones del catálogo, al final se vuelve a ello
    added: list[str] = []
    already: list[str] = []
    failed: list[tuple[str, _Fail]] = []
    try:
        for song in songs:
            try:
                new, name = _add_one(pl_id, song)
            except _Fail as f:
                failed.append((song, f))
                continue
            (added if new else already).append(idiomas.tag(_short(name)))
    finally:
        if before and before["state"] == "playing":  # si sigue sonando (no hizo falta preparar nada), no se toca
            threading.Thread(target=_resume, args=(before,), daemon=True, name="music-resume").start()
    pl = idiomas.tag(pl_name)
    if len(songs) == 1:
        if failed:
            return str(failed[0][1])
        return (f"Hecho. {added[0]} está en tu playlist {pl}." if added
                else f"Hecho. {already[0]} ya estaba en tu playlist {pl}.")
    parts = []
    if added:
        parts.append(f"{_join(added)} {'está' if len(added) == 1 else 'están'} en tu playlist {pl}")
    if already:
        parts.append(f"{_join(already)} ya {'estaba' if len(already) == 1 else 'estaban'}"
                     + ("" if added else f" en tu playlist {pl}"))
    bad = "; ".join(f"«{s}» ({f.short})" for s, f in failed)
    if not parts:
        return f"Error: no he podido añadir ninguna a «{pl_name}»: {bad}."
    msg = "Hecho. " + "; ".join(parts) + "."
    return msg + (f" No he podido con {bad}." if failed else "")


def _add_one(pl_id: str, song: str) -> tuple[bool, str]:
    """Añade una canción (de tu biblioteca, del catálogo o la que suena) a la playlist: (nueva, título).
    Si no puede, lanza _Fail con el motivo."""
    cur = _current()
    if not song or _THIS_SONG.match(song):
        if cur is None:
            raise _Fail("Error: no está sonando nada; dime qué canción quieres añadir.", "no está sonando nada")
        name, artist = cur["name"], cur["artist"]
        pid = _save_current(name, artist)
    elif hit := _library_search(song):
        pid, name, artist = hit
    else:
        try:
            r, sug = _find_song(song)
        except Exception as e:  # noqa: BLE001
            raise _Fail(f"Error: no he podido buscar en Apple Music ({e}).", "no he podido buscar en Apple Music") from e
        if r is None:
            raise _Fail(_not_found(song, sug),
                        "no la encuentro en Apple Music" + (f"; lo más parecido: {sug[0]}" if sug else ""))
        name, artist = r["trackName"], r["artistName"]
        pid = _library_track(name, artist)
        if pid is None and cur and _norm(cur["name"]) == _norm(name) and _norm(cur["artist"]) == _norm(artist):
            pid = _save_current(cur["name"], cur["artist"])  # es justo la que suena
        elif pid is None:
            # Música solo guarda la canción actual: se prepara en pausa (en silencio) y luego se vuelve a lo de antes.
            # A veces, justo después, Música se pasa sola a la siguiente: se comprueba que sigue en ella antes de
            # guardar (si no, guardaríamos otra) y, si se ha movido, se prepara otra vez.
            fail = _Fail("Error: no he podido llegar a esa canción en Apple Music para guardarla.",
                         "no he podido llegar a ella en Apple Music")
            for _ in range(2):
                if not _cue(r):
                    continue
                time.sleep(0.4)
                now = _current()
                if now and _norm(_short(now["name"])) == _norm(_short(name)):
                    break
                fail = _Fail("Error: Apple Music ha puesto otra canción en vez de esa; no la he guardado.",
                             "Apple Music ha puesto otra en su lugar")
            else:
                raise fail
            name, artist = now["name"], now["artist"]
            pid = _save_current(name, artist)
    if pid is None:
        raise _Fail("Error: Apple Music no me ha dejado guardar la canción en tu biblioteca.",
                    "Apple Music no me ha dejado guardarla")
    out = _osa(f'tell application "Music"\n set p to (first user playlist whose persistent ID is "{pl_id}")\n'
               f' set t to (first track of library playlist 1 whose persistent ID is "{pid}")\n'
               f' set n to name of t\n set a to artist of t\n'
               f' if (count of (every track of p whose name is n and artist is a)) > 0 then return "ya"\n'
               f' duplicate t to p\n return "ok"\nend tell', timeout=20)
    if out == "ya":
        return False, name
    if out != "ok":
        why = out.removeprefix("Error: ")[:120]
        raise _Fail(f"Error: no he podido añadirla a la playlist ({why}).", why)
    if artist:
        _remember_artist(artist)
    return True, name


def control(action: str, value: int | None = None) -> str:
    if sys.platform == "win32":
        from . import winmusic
        return winmusic.control(action, value)
    with _LOCK:
        return _control(action, value)


def _control(action: str, value: int | None = None) -> str:
    scripts = {
        "pausa": "pause", "pause": "pause", "seguir": "play", "play": "play", "reanudar": "play",
        "siguiente": "next track", "next": "next track", "anterior": "previous track", "previous": "previous track",
    }
    a = (action or "").lower()
    if a in ("subir", "bajar"):
        cur = _osa('tell application "Music" to return sound volume', timeout=5)
        cur_v = int(cur) if cur.isdigit() else 50
        return _control("volumen", cur_v + (20 if a == "subir" else -20))
    if a in ("volumen", "volume"):
        if value is None:
            return "Error: dime el volumen (0–100)."
        from . import ducking
        if ducking.set_volume("Music", max(0, min(100, int(value)))):
            return f"Volumen al {int(value)} (lo notarás cuando termine de hablar)."
        return _osa(f'tell application "Music" to set sound volume to {max(0, min(100, int(value)))}') or "Volumen cambiado."
    if a in ("que suena", "qué suena", "now", "info"):
        state, name, artist = now_playing()
        return f"Sonando: {_label(name, artist)}." if state == "playing" else f"Música está en {state}."
    if a not in scripts:
        return "Error: acciones válidas: pausa, seguir, siguiente, anterior, volumen, qué suena."
    out = _osa(f'tell application "Music" to {scripts[a]}')
    time.sleep(0.4)
    return out if out.startswith("Error") else (_playing_msg() or "Hecho.")


# ---------------------------------------------------------------- órdenes rápidas (sin pasar por Claude)
_NOT_MUSIC = re.compile(r"recordatorio|alarma|temporizador|aviso|evento|tarea|correo|mensaje|nota|calendario|"
                        r"pel[ií]cula|serie|v[ií]deo|youtube|netflix|\bluz|luces|\btele\b|pantalla|app|aplicaci", re.I)
_CONTROLS = [
    (r"^(para|pausa|pausar|det[eé]n|quita|apaga|silencia)( la| esta)? (m[uú]sica|canci[oó]n)$|^pausa( la m[uú]sica)?$", "pausa"),
    (r"^(sigue|contin[uú]a|reanuda|vuelve a poner|quita la pausa)( la| con la)? ?(m[uú]sica|canci[oó]n)?$", "seguir"),
    (r"^(siguiente|la siguiente|p[aá]sala|pasa|salta|s[aá]ltala|otra)( canci[oó]n)?$|^pon la siguiente( canci[oó]n)?$", "siguiente"),
    (r"^(anterior|la anterior|la de antes|vuelve a la anterior)( canci[oó]n)?$|^pon la anterior( canci[oó]n)?$", "anterior"),
    (r"^sube (el |la )?(volumen|m[uú]sica)( un poco)?$", "subir"),
    (r"^baja (el |la )?(volumen|m[uú]sica)( un poco)?$", "bajar"),
    (r"^(qu[eé] (canci[oó]n )?(es esta|suena|est[aá] sonando)|c[oó]mo se llama esta canci[oó]n)$", "que suena"),
]


def _clean(text: str) -> str:
    t = text.lower().strip()
    t = re.sub(r"^(oye |hey |ok |vale )?jarvis[,.]?\s*", "", t)
    t = re.sub(r"[¿?¡!.,;:]+", " ", t)
    t = re.sub(r"\s+(por favor|porfa)$", "", t.strip())
    return re.sub(r"\s+", " ", t).strip()


_ADD = re.compile(r"^(?:a[ñn]ade|a[ñn][aá]de(?:la|lo)|a[ñn]adir|mete|m[eé]te(?:la|lo)|guarda|gu[aá]rda(?:la|lo)|agrega|"
                  r"agr[eé]ga(?:la|lo)|incluye|incl[uú]ye(?:la|lo)|p[oó]n(?:la|lo))\s+(?:(.+?)\s+)?(?:a|en)\s+"
                  r"(?:la |mi |una |tu )?(?:play ?list|lista de reproducci[oó]n)(?: de| que se llama| llamada)?\s+(.+)$")
# «pon la de Adele que tengo en la playlist Melancholic», «una canción de mi playlist Relax»: dentro de esa playlist
_IN_PLAYLIST = re.compile(r"^(.*?)\s*\b(?:de|en|que (?:tengo|hay|est[aá]n?)(?: en)?)\s+(?:la |mi |una )?"
                          r"(?:play ?list|lista)(?: de reproducci[oó]n)?(?: que se llama| llamada)?\s+(.+)$")
_PL_SONG = re.compile(r"^(?:(?:la|una|alguna|otra|algo|el|un)\s+)?(?:canci[oó]n(?:es)?|tema|m[uú]sica|algo)?\s*(?:de\s+)?")
_OPEN_APP = re.compile(r"^(?:abre|[aá]breme|abrir|ens[eé][ñn]ame)\s+(?:la )?(?:app |aplicaci[oó]n )?(?:de )?(?:apple )?"
                       r"(?:m[uú]sica|music)\s+y\s+(.+)$")


# «ponla otra vez», «ponme la canción otra vez», «repítela», «vuelve a ponerla»: lo último que pediste, NUNCA una
# canción que se llame «Otra vez»
_REPEAT_SIGNAL = re.compile(r"\b(?:otra vez|de nuevo|una vez m[aá]s|repite|rep[ií]te(?:la|lo|me|mela|melo)|"
                            r"vuelve a pon\w*|la misma)\b")
_REPEAT_FILLER = re.compile(
    r"\b(?:pon|ponme|p[oó]nme|ponla|ponlo|p[oó]nmela|p[oó]nmelo|reproduce|reprod[uú]ce(?:la|lo)|toca|t[oó]ca(?:la|lo)|"
    r"repite|rep[ií]te(?:la|lo|me|mela|melo)|vuelve a pon\w*|quiero (?:escuchar|o[ií]r)(?:la|lo)?|"
    r"otra vez|de nuevo|una vez m[aá]s|m[aá]s|la|lo|el|esa|ese|esta|este|misma|mismo|canci[oó]n|tema|m[uú]sica|"
    r"playlist|lista|disco|[aá]lbum|de antes|anterior|que (?:te )?(?:he|hab[ií]a) pedido|que (?:me )?(?:has puesto|"
    r"pusiste)|antes|que sonaba|que estaba sonando|venga|porfa|por favor|y)\b")


# que hable de música: «otra vez» o «repítemelo» a secas puede ser «repite lo que has dicho» (eso es de Claude)
_REPEAT_MUSIC = re.compile(r"\b(?:pon\w*|p[oó]n\w*|reprod\w*|t[oó]ca\w*|vuelve a pon\w*|rep[ií]te(?:la|mela)|"
                           r"canci[oó]n|tema|m[uú]sica|playlist|lista|disco|[aá]lbum)\b")


def _is_repeat(t: str) -> bool:
    return (bool(_REPEAT_SIGNAL.search(t)) and bool(_REPEAT_MUSIC.search(t))
            and not _REPEAT_FILLER.sub(" ", t).strip())


_ORDINALS = {"primera": 1, "segunda": 2, "tercera": 3, "cuarta": 4, "quinta": 5, "sexta": 6, "septima": 7,
             "séptima": 7, "octava": 8, "novena": 9, "decima": 10, "décima": 10, "ultima": 0, "última": 0}
_NTH_TRACK = re.compile(r"^(?:la )?(?:(primera|segunda|tercera|cuarta|quinta|sexta|s[eé]ptima|octava|novena|"
                        r"d[eé]cima)\s+(?:canci[oó]n|pista|tema)|(?:canci[oó]n|pista|tema) (?:n[uú]mero )?(\d{1,2}))"
                        r"\s+(?:de|del)\s+(?:la )?(?:banda sonora|bso|pel[ií]cula|disco|[aá]lbum)?\s*(?:de )?(.+)$")


def _parse_play(rest: str, show: bool) -> tuple[str, dict]:
    """Lo que va detrás de «pon…»."""
    if mm := _NTH_TRACK.match(rest):  # «la segunda canción de Interestelar»
        n = _ORDINALS.get((mm.group(1) or "").replace("é", "e"), 0) or int(mm.group(2) or 0)
        if n:
            return "play", {"query": mm.group(3).strip(), "kind": "pista", "n": n, "show": show}
    if mm := _IN_PLAYLIST.match(rest):
        q = _PL_SONG.sub("", mm.group(1).strip(), count=1).strip()
        if " de " in q:
            title, _, artist = q.rpartition(" de ")
            q = f"{title} {artist}"
        return "play", {"query": q, "kind": "cancion", "playlist": mm.group(2).strip(), "show": show}
    for prefix, kind in ((r"(?:algo|m[uú]sica|canciones|un poco|temas|[eé]xitos|una canci[oó]n|alguna canci[oó]n|"
                          r"un tema|alg[uú]n tema|el [uú]ltimo|lo [uú]ltimo) de ", "artista"),
                         (r"(?:la |mi )?(?:playlist|lista) ", "playlist"),
                         (r"(?:el )?(?:disco|[aá]lbum) ", "album"),
                         (r"(?:la )?canci[oó]n ", "cancion")):
        mm = re.match(f"^{prefix}(.+)$", rest)
        if mm:
            q = mm.group(1)
            if kind in ("album", "cancion") and " de " in q:
                title, _, artist = q.rpartition(" de ")
                q = f"{title} - {artist}"
            return "play", {"query": q, "kind": kind, "show": show}
    if " de " in rest:  # «pon Thunderstruck de AC/DC»
        title, _, artist = rest.rpartition(" de ")
        return "play", {"query": f"{title} - {artist}", "kind": "cancion", "check": title, "show": show}
    return "play", {"query": rest, "kind": "auto_name", "check": rest, "show": show}  # «pon Queen» / «pon Thunderstruck»


def parse_command(text: str) -> tuple[str, dict] | None:
    """Órdenes de música claras → (acción, argumentos). None si no es una orden de música simple
    (entonces la decide Claude, que entiende cualquier cosa)."""
    t = _clean(text)
    show = False
    if m := _OPEN_APP.match(t):  # «ábreme Música y pon…»: esta vez sí quieres ver la app
        show, t = True, m.group(1)
    if not t or re.search(r"\by (luego|despu[eé]s|tambi[eé]n)\b", t) or _NOT_MUSIC.search(t):
        return None
    if _is_repeat(t):  # «ponla otra vez»: lo último que pediste (sin último, que lo decida Claude)
        last = last_request()
        return ("play", {**last, "show": show}) if last else None
    if (m := _ADD.match(t)) and len(t.split()) <= 18:  # «añade esta canción a mi playlist Relax»
        song = (m.group(1) or "").strip()
        song = re.sub(r"^(?:la )?canci[oó]n ", "", song) if not _THIS_SONG.match(song) else ""
        if " de " in song:
            title, _, artist = song.rpartition(" de ")
            song = f"{title} {artist}"
        playlist = re.sub(r"\s+(?:esta|la)(?: canci[oó]n)?(?: que suena| actual)?$", "", m.group(2).strip())
        return "add", {"playlist": playlist, "song": song}
    if len(t.split()) > 12 and not (len(t.split()) <= 22 and " o " in t):
        return None
    for pattern, action in _CONTROLS:
        if re.match(pattern, t):
            return None if show else ("control", {"action": action})
    m = re.match(r"^(?:pon|ponme|pon el|sube el|baja el)?\s*(?:el )?volumen (?:al|a|en) (\d{1,3})( ?%| por ciento)?$", t)
    if m:
        return None if show else ("control", {"action": "volumen", "value": int(m.group(1))})
    m = re.match(r"^(?:pon|ponme|p[oó]nme|reproduce|quiero escuchar|me apetece escuchar|toca)\s+(.+)$", t)
    if not m:
        return None
    rest = m.group(1)
    # «pon X o la segunda de Interestelar»: alternativas, suena la primera que exista (cada una tiene que ser clara)
    alts = [a.strip() for a in re.split(r"\s+o\s+(?=(?:la|el|una|un|si no)\b)", rest) if a.strip()]
    if len(alts) > 1:
        options = [_parse_play(a, show)[1] for a in alts]
        if any(o["kind"] == "auto_name" or o.get("playlist") for o in options):
            return None
        return "play", {"query": "", "kind": "alternativas",
                        "options": [{k: v for k, v in o.items() if k not in ("check", "show")} for o in options],
                        "show": show}
    if len(t.split()) > 12:
        return None
    return _parse_play(rest, show)


def resolve_name(query: str) -> tuple[str, str] | None:
    """«pon X» sin más: ¿X es un artista o una canción del catálogo? None si no parece música."""
    try:
        art = _search(query, "musicArtist")
        if art and _norm(art.get("artistName", "")) == _norm(query):
            return query, "artista"
        song = _search(query, "song")
        if song and (_norm(query) in _norm(song.get("trackName", "")) or _norm(song.get("trackName", "")) in _norm(query)):
            return query, "cancion"
    except Exception:  # noqa: BLE001
        pass
    return None

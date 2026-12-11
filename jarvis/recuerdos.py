"""Memoria de los chats: Jarvis se acuerda de lo que hablasteis en otros chats, aunque sea de hace meses.

Claude Code guarda cada chat en ~/.claude/projects/<carpeta de Jarvis>/<id>.jsonl, pero la limpieza
(maintenance.py) los borra a las dos semanas. Antes de eso, cada petición se copia aquí, a un archivo propio
que no caduca (~/.jarvis/recuerdos.db, solo texto: nunca capturas): lo que pediste, cómo lo hizo Jarvis (las
herramientas que usó) y lo que contestó.

De ahí salen dos cosas:
- contexto(): con cada petición, si en otros chats pediste algo parecido, va con ella un resumen corto de cómo
  lo pediste y cómo se hizo (como la memoria de la app de Claude, sin que tengas que decir «acuérdate»).
- buscar(): la herramienta `recordar`, para lo demás («¿qué comí ayer?», «lo que te dije la semana pasada»).
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
import threading
import unicodedata
from pathlib import Path
from typing import Any

from .config import DATA_DIR

DB = DATA_DIR / "recuerdos.db"
SESSIONS = Path.home() / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(DATA_DIR))

_lock = threading.Lock()  # un solo indexado a la vez (ventana, Telegram, limpieza y agentes lo piden)

# Herramientas cuyo detalle no dice nada de «cómo se hizo» (coordenadas, capturas): solo el nombre
_JUST_NAME = {"take_screenshot", "click", "scroll", "highlight", "point_at", "ToolSearch"}
_NUDGE = "(Aviso interno de Jarvis"
_SHOT = "(Captura de tu pantalla"
_WORKER = "(Tarea encargada por"
_BOSS = re.compile(r"^\[[^\]]*Equipo ahora:.*?\]\n\n", re.S)

# Palabras que no sirven para saber de qué va una petición
_STOP = set("""
a al algo alguna alguno algunos ahi ahora asi aqui antes aun bien cada casi como con contra cual cuales cuando
de del desde donde dos el ella ellas ello ellos en entre era eres es esa ese eso esta este esto estos estas esas
esos estoy estas estamos fue fui ha han has hay hace haz hazme hacer hacerlo he hola la las le les lo los me mi
mis mas muy nada ni no nos o otra otro otras otros para pero poco por porque pues puedes puede podrias que quien
se sea ser si sin sobre solo su sus tambien tan te tengo tienes ti toda todo todos tu tus un una uno unos unas
vale va vas voy vamos ya y yo oye jarvis favor gracias quiero quieres dime dame ponme pon mira mirame venga
porfa vez veces cosa cosas eso esto oki ok vale bueno mejor luego despues sigue seguir tal ver
entra entrar entres abre abrir abreme abras busca buscar buscame
ayer anteayer semana pasada pasado dia dias ultima ultimo rato finde manana tarde noche
lunes martes miercoles jueves viernes sabado domingo acuerdas recuerdas dije pedi conte siempre
""".split())


def _plain(text: str) -> str:
    return unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()


def _words(text: str) -> list[str]:
    """Las palabras con contenido, sin tildes ni repetidas, en el orden en que salen."""
    seen: list[str] = []
    for w in re.findall(r"[a-z0-9]{3,}", _plain(text)):
        if w not in _STOP and not w.isdigit() and w not in seen:
            seen.append(w)
    return seen


def _stem(w: str) -> str:
    """Raíz tosca para que «descárgame», «descargué» y «descargar» (o «creaste» y «creado») casen: prefijo."""
    return w if len(w) <= 5 else w[:max(4, len(w) - 3)]


def _db() -> sqlite3.Connection:
    con = sqlite3.connect(DB, timeout=10)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE IF NOT EXISTS archivos(session TEXT PRIMARY KEY, size INTEGER, mtime REAL)")
    con.execute("CREATE VIRTUAL TABLE IF NOT EXISTS turnos USING fts5(pedido, pasos, respuesta, session UNINDEXED, "
                "ts UNINDEXED, origen UNINDEXED, tokenize='unicode61 remove_diacritics 2')")
    return con


# ---------------------------------------------------------------- indexar
def _clean(text: str) -> str:
    try:
        from .agent_claude_code import clean_prompt
        text = clean_prompt(text)
    except Exception:  # noqa: BLE001  (sin Claude Code: lo mínimo)
        text = re.sub(r"^\(Fecha y hora[^\n]*\)\n", "", text)
    return _BOSS.sub("", text).strip()


def _user_text(content: Any) -> str | None:
    """Lo que escribió el usuario (None si es el resultado de una herramienta)."""
    if isinstance(content, str):
        return content
    blocks = content or []
    if any(b.get("type") == "tool_result" for b in blocks):
        return None
    return "\n".join(b.get("text", "") for b in blocks
                     if b.get("type") == "text" and not b.get("text", "").startswith(_SHOT))


def _step(name: str, args: dict[str, Any]) -> str:
    name = name.removeprefix("mcp__jarvis__")
    if name.startswith("mcp__"):  # mcp__claude_ai_Gmail__search_threads → Gmail.search_threads
        server, _, tool = name[5:].partition("__")
        name = f"{server.removeprefix('claude_ai_')}.{tool}"
    if name in _JUST_NAME or not isinstance(args, dict):
        return name
    parts = []
    for k, v in list(args.items())[:4]:
        v = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
        v = " ".join(v.split())
        parts.append(f"{k}={v[:70] + '…' if len(v) > 70 else v}")
    return f"{name}({', '.join(parts)})"


def _parse(path: Path) -> list[dict[str, str]]:
    """Las peticiones de un chat: qué pidió, qué herramientas usó Jarvis y qué contestó."""
    lines = []
    with open(path, errors="ignore") as f:
        for line in f:
            if '"type":"user"' not in line and '"type":"assistant"' not in line:
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("type") in ("user", "assistant") and not e.get("isSidechain") and isinstance(e.get("message"), dict):
                lines.append(e)
    with_tools = {e["message"].get("id") for e in lines if e["type"] == "assistant"
                  and any(b.get("type") == "tool_use" for b in e["message"].get("content") or [])}
    turns: list[dict[str, Any]] = []
    origen = "app"
    for e in lines:
        msg = e["message"]
        if e["type"] == "user":
            text = _user_text(msg.get("content"))
            if text is None or not text.strip() or text.startswith(_NUDGE):
                continue
            if text.startswith(("[Request interrupted", "This session is being continued")):
                continue
            if not turns:
                origen = ("telegram" if "(Mensaje por Telegram" in text else "iphone" if "(Encargo del Jarvis del iPhone" in text
                          else "agente" if _WORKER in text else "equipo" if _BOSS.match(text) else "app")
            pedido = _clean(text)
            if pedido.startswith(_WORKER) and ".)\n" in pedido:
                pedido = pedido.split(".)\n", 1)[1].strip()  # sin las instrucciones fijas del jefe, solo el encargo
            if not pedido:
                continue
            when = e.get("timestamp", "")
            try:
                ts = dt.datetime.fromisoformat(when.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M")
            except ValueError:
                ts = ""
            turns.append({"pedido": pedido, "pasos": [], "respuesta": [], "ts": ts, "origen": origen})
            continue
        if not turns:
            continue
        for b in msg.get("content") or []:
            if b.get("type") == "tool_use":
                s = _step(b.get("name", ""), b.get("input") or {})
                if not turns[-1]["pasos"] or turns[-1]["pasos"][-1] != s:
                    turns[-1]["pasos"].append(s)
            elif b.get("type") == "text" and msg.get("id") not in with_tools and b.get("text", "").strip():
                turns[-1]["respuesta"].append(b["text"].strip())
    out = []
    for t in turns:
        pasos = _squash(t["pasos"])
        if len(pasos) > 30:
            pasos = pasos[:20] + [f"… ({len(pasos) - 25} pasos más) …"] + pasos[-5:]
        out.append({"pedido": t["pedido"][:3000], "pasos": " → ".join(pasos)[:4000],
                    "respuesta": " ".join(t["respuesta"])[:3000], "ts": t["ts"], "origen": t["origen"]})
    return out


def _squash(pasos: list[str]) -> list[str]:
    """«take_screenshot → click → take_screenshot → click…» → «pantalla (mirar y pulsar ×6)»: solo ruido."""
    out: list[str] = []
    run = 0
    for p in pasos + [""]:
        if p in _JUST_NAME and p != "ToolSearch":
            run += 1
            continue
        if run:
            out.append(f"pantalla (mirar y pulsar ×{run})" if run > 1 else "take_screenshot")
            run = 0
        if p and p != "ToolSearch":
            out.append(p)
    return out


def indexar(solo: str | None = None) -> int:
    """Copia al archivo de recuerdos los chats nuevos o cambiados (o solo el chat `solo`). Devuelve cuántos."""
    if not SESSIONS.is_dir() or not _lock.acquire(blocking=False):
        return 0
    n = 0
    try:
        con = _db()
        known = {s: (size, mtime) for s, size, mtime in con.execute("SELECT session, size, mtime FROM archivos")}
        files = [SESSIONS / f"{solo}.jsonl"] if solo else list(SESSIONS.glob("*.jsonl"))
        for path in files:
            try:
                st = path.stat()
            except OSError:
                continue
            sid = path.stem
            if known.get(sid) == (st.st_size, st.st_mtime):
                continue
            try:
                turns = _parse(path)
            except OSError:
                continue
            with con:
                con.execute("DELETE FROM turnos WHERE session = ?", (sid,))
                con.executemany("INSERT INTO turnos(pedido, pasos, respuesta, session, ts, origen) VALUES (?,?,?,?,?,?)",
                                [(t["pedido"], t["pasos"], t["respuesta"], sid, t["ts"], t["origen"]) for t in turns])
                con.execute("INSERT OR REPLACE INTO archivos VALUES (?,?,?)", (sid, st.st_size, st.st_mtime))
            n += 1
        con.close()
    finally:
        _lock.release()
    return n


def indexar_en_segundo_plano(solo: str | None = None) -> None:
    threading.Thread(target=lambda: _safe(indexar, solo), daemon=True, name="recuerdos").start()


def _safe(fn: Any, *args: Any) -> Any:
    try:
        return fn(*args)
    except Exception:  # noqa: BLE001  la memoria nunca debe tumbar a Jarvis
        return None


# ---------------------------------------------------------------- buscar
_DIAS = ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]
_ORIGEN = {"telegram": " (por Telegram)", "iphone": " (desde el iPhone)", "agente": " (un agente del equipo)",
           "equipo": " (al jefe del equipo)"}


def _fecha(ts: str) -> str:
    try:
        d = dt.datetime.strptime(ts, "%Y-%m-%d %H:%M")
    except ValueError:
        return ts or "¿?"
    return f"{_DIAS[d.weekday()]} {d:%d/%m/%Y %H:%M}"


def _cut(text: str, n: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[:n].rstrip() + "…"


def _match_query(words: list[str]) -> str:
    return " OR ".join(f'"{_stem(w)}"*' for w in words[:12])


def _overlap(words: list[str], text: str) -> int:
    plain = _plain(text)
    return sum(1 for w in words if re.search(r"\b" + re.escape(_stem(w)), plain))


def _query(con: sqlite3.Connection, words: list[str], desde: str, hasta: str, excluir: str | None,
           limite: int) -> list[tuple[Any, ...]]:
    where, params = ["ts >= ?", "ts <= ?"], [desde, hasta]
    if excluir:
        where.append("session != ?")
        params.append(excluir)
    if words:
        sql = (f"SELECT pedido, pasos, respuesta, session, ts, origen FROM turnos WHERE turnos MATCH ? AND "
               f"{' AND '.join(where)} ORDER BY bm25(turnos, 4.0, 1.0, 1.5) LIMIT ?")
        return con.execute(sql, [_match_query(words), *params, limite]).fetchall()
    sql = (f"SELECT pedido, pasos, respuesta, session, ts, origen FROM turnos WHERE {' AND '.join(where)} "
           f"ORDER BY ts DESC, rowid DESC LIMIT ?")
    return con.execute(sql, [*params, limite]).fetchall()


def chats_sobre(consulta: str, limite: int = 30) -> list[dict[str, str]]:
    """Para el buscador de la ventana (⌘K): los chats en los que se habló de esto (todas las palabras, también a medio
    escribir), el más relevante primero, con lo que se pidió allí."""
    words = [w for w in re.findall(r"[a-z0-9]{2,}", _plain(consulta)) if w not in _STOP][:8]
    if not words or not DB.exists():
        return []
    con = _db()
    try:
        rows = con.execute("SELECT session, pedido, ts FROM turnos WHERE turnos MATCH ? "
                           "ORDER BY bm25(turnos, 4.0, 1.0, 1.5) LIMIT ?",
                           (" AND ".join(f'"{w}"*' for w in words), limite * 4)).fetchall()
    except sqlite3.OperationalError:
        return []
    finally:
        con.close()
    out: list[dict[str, str]] = []
    for session, pedido, ts in rows:
        if session and all(o["id"] != session for o in out):
            out.append({"id": session, "pedido": _cut(pedido or "", 110), "ts": ts or ""})
            if len(out) >= limite:
                break
    return out


def buscar(consulta: str = "", desde: str = "", hasta: str = "", limite: int = 8,
           excluir: str | None = None) -> str:
    """Para la herramienta `recordar`: lo que se habló en chats anteriores sobre algo, o en unas fechas."""
    _safe(indexar)  # lo de hace un momento también cuenta
    words = _words(consulta)
    desde = (desde or "0000-00-00")[:10]
    hasta = (hasta or "9999-99-99")[:10] + " 99:99"
    limite = max(1, min(int(limite or 8), 30))
    if not DB.exists():
        return "Aún no tengo recuerdos de otros chats."
    con = _db()
    try:
        rows = _query(con, words, desde, hasta, excluir, limite * 3)
    except sqlite3.OperationalError as e:
        return f"Error al buscar en los recuerdos: {e}"
    finally:
        con.close()
    if words:  # primero lo que más se parece; a igualdad, lo más reciente
        rows.sort(key=lambda r: (_overlap(words, r[0]) * 2 + _overlap(words, r[1] + " " + r[2]), r[4]), reverse=True)
    else:
        rows.sort(key=lambda r: r[4])  # un día o unas fechas: en orden, como pasó
        rows = rows[-limite:]
    rows = rows[:limite]
    if not rows:
        que = f"sobre «{consulta}»" if consulta else ""
        cuando = "" if desde.startswith("0000") and hasta.startswith("9999") else " en esas fechas"
        return f"No encuentro nada {que}{cuando} en los chats anteriores.".replace("  ", " ")
    out = []
    for pedido, pasos, respuesta, _sid, ts, origen in rows:
        item = f"• {_fecha(ts)}{_ORIGEN.get(origen, '')}. Pidió: «{_cut(pedido, 400)}»"
        if pasos:
            item += f"\n  Cómo lo hiciste: {_cut(pasos, 600)}"
        if respuesta:
            item += f"\n  Respondiste: «{_cut(respuesta, 400)}»"
        out.append(item)
    return "\n".join(out)


# ---------------------------------------------------------------- con cada petición
CONTEXT_HEAD = ("(Recuerdos de otros chats que se parecen a esta petición, por si sirven: cómo lo pidió entonces y "
                "cómo lo hiciste. Úsalos para hacerlo igual que la otra vez si le valió, o mejor si se quejó; los datos "
                "de entonces pueden estar viejos. Si no vienen a cuento, ignóralos y no los menciones.)\n")
CONTEXT_END = "(Fin de los recuerdos)\n"
PAST_HEAD = ("(Habla de algo de otro chat o de otro día{cuando}. Lo de entonces que parece encajar va aquí abajo: úsalo "
             "directamente, sin preguntarle cuál es. Si no está aquí, búscalo con recordar (por palabras y/o fechas) "
             "antes de preguntarle o de decir que no lo sabes.)\n")
PAST_ONLY = ("(Habla de algo de otro chat o de otro día{cuando}: búscalo con recordar (por palabras y/o fechas) antes "
             "de preguntarle o de decir que no lo sabes.)\n")

_WEEKDAYS = ["lunes", "martes", "miercoles", "jueves", "viernes", "sabado", "domingo"]
_NUM = {"un": 1, "una": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6, "siete": 7, "diez": 10, "quince": 15}
# «lo que me creaste», «lo que te pedí», «¿te acuerdas…?», «la otra vez», «como siempre»: algo de otro chat
_PAST = re.compile(
    r"\b(?:que (?:me |te |le )?(?:creaste|hiciste|dijiste|pasaste|mandaste|enviaste|descargaste|bajaste|guardaste|"
    r"preparaste|buscaste|escribiste|abriste|subiste|pusiste|recomendaste)|que te (?:dije|pedi|conte|mande|pase)|"
    r"(?:te )?(?:acuerdas|recuerdas)|la otra vez|el otro dia|la ultima vez|como siempre|como (?:la|aquella) vez|"
    r"de nuevo|otra vez lo (?:de|mismo))\b")
_PRETERITE = re.compile(r"\b[a-z]{2,}(?:aste|iste)\b|\b(?:dije|pedi|hice|comi|fui|estuve|vimos|tuve|puse|mande|conte|"
                        r"hablamos|quedamos|cene|desayune|compre|vi)\b")


def _when(plain: str, today: dt.date | None = None) -> tuple[str, str, str] | None:
    """«ayer», «anteayer», «el lunes», «la semana pasada», «hace tres días»… → (desde, hasta, cómo se dijo)."""
    today = today or dt.date.today()

    def day(d: dt.date, label: str) -> tuple[str, str, str]:
        return d.isoformat(), d.isoformat(), label

    if re.search(r"\b(?:anteayer|antes de ayer|antier)\b", plain):
        return day(today - dt.timedelta(days=2), "anteayer")
    if re.search(r"\bayer\b", plain):
        return day(today - dt.timedelta(days=1), "ayer")
    if re.search(r"\b(?:esta manana|hace un rato|hace nada|antes hoy)\b", plain):
        return day(today, "hoy")
    if m := re.search(r"\bhace (\d+|" + "|".join(_NUM) + r") (dias?|semanas?)\b", plain):
        n = int(m.group(1)) if m.group(1).isdigit() else _NUM[m.group(1)]
        n *= 7 if m.group(2).startswith("semana") else 1
        d = today - dt.timedelta(days=n)
        return (d - dt.timedelta(days=1)).isoformat(), (d + dt.timedelta(days=1)).isoformat(), m.group(0)
    if re.search(r"\b(?:la semana pasada|el finde|el fin de semana)\b", plain):
        return (today - dt.timedelta(days=9)).isoformat(), (today - dt.timedelta(days=1)).isoformat(), "hace unos días"
    # «el lunes» puede ser lo que viene («el lunes tengo examen»): solo cuenta si habla en pasado
    if (m := re.search(r"\b(?:el|este|del) (" + "|".join(_WEEKDAYS) + r")\b", plain)) and (
            _PAST.search(plain) or _PRETERITE.search(plain)):
        back = (today.weekday() - _WEEKDAYS.index(m.group(1))) % 7 or 7
        return day(today - dt.timedelta(days=back), f"el {m.group(1)}")
    return None


def _line(r: tuple[Any, ...], long: bool = False) -> str:
    pedido, pasos, respuesta, _sid, ts, origen = r
    line = f"- {_fecha(ts)}{_ORIGEN.get(origen, '')}: «{_cut(pedido, 300 if long else 200)}»"
    if pasos:
        line += f" → hiciste: {_cut(pasos, 400 if long else 260)}"
    if respuesta:
        line += f" → dijiste: «{_cut(respuesta, 400 if long else 160)}»"
    return line


def _past_context(words: list[str], plain: str, sesion_actual: str | None, maximo: int) -> str | None:
    """Si habla de algo de otro chat («el proyecto que me creaste ayer»): lo de ese día (o de siempre) que encaja.
    None = no habla del pasado."""
    when = _when(plain)
    if when is None and not _PAST.search(plain):
        return None
    cuando = f" ({when[2]})" if when else ""
    rows: list[tuple[Any, ...]] = []
    if words:
        con = _db()
        try:
            if when:  # ese día entero, y se escoge por palabras aquí (sin FTS: «chatgpt» y «Chat GPT» no casan)
                where, params = "ts >= ? AND ts <= ?", [when[0], when[1] + " 99:99"]
                if sesion_actual:
                    where += " AND session != ?"
                    params.append(sesion_actual)
                rows = con.execute(f"SELECT pedido, pasos, respuesta, session, ts, origen FROM turnos WHERE {where}",
                                   params).fetchall()
            else:
                rows = _query(con, words, "0000-00-00", "9999-99-99", sesion_actual, 80)
        except sqlite3.OperationalError:
            rows = []
        finally:
            con.close()
    scored = []
    for r in rows:
        score = 2 * _overlap(words, r[0]) + _overlap(words, f"{r[1]} {r[2]}")
        if score >= 2:
            scored.append((score, r[4], r))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    picked = [r for _s, _ts, r in scored[:maximo]]
    if not picked:
        return PAST_ONLY.format(cuando=cuando) + CONTEXT_END
    picked.sort(key=lambda r: r[4])  # en el orden en que pasó
    return PAST_HEAD.format(cuando=cuando) + "\n".join(_line(r, long=True) for r in picked) + "\n" + CONTEXT_END


def contexto(user_text: str, sesion_actual: str | None = None, maximo: int = 3) -> str:
    """Los pocos recuerdos que de verdad se parecen a lo que pide ahora, para ir con la petición."""
    if not DB.exists():
        return ""
    words = _words(user_text)
    past = _past_context(words, _plain(user_text), sesion_actual, maximo)
    if past is not None:
        return past
    if len(words) < 2:
        return ""
    con = _db()
    try:
        rows = _query(con, words, "0000-00-00", "9999-99-99", sesion_actual, 60)
    except sqlite3.OperationalError:
        return ""
    finally:
        con.close()
    need = 2 if len(words) <= 4 else 3  # que casen varias palabras de lo que pide, no una suelta
    scored = []
    for r in rows:
        hits = _overlap(words, r[0])
        if hits >= need and hits / len(words) >= 0.4:
            scored.append((hits, r[4], r))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    seen, picked = set(), []
    for _hits, _ts, r in scored:
        key = " ".join(_words(r[0]))
        if key in seen:  # la misma petición repetida otros días: basta con la última
            continue
        seen.add(key)
        picked.append(r)
        if len(picked) >= maximo:
            break
    if not picked:
        return ""
    return CONTEXT_HEAD + "\n".join(_line(r) for r in picked) + "\n" + CONTEXT_END


CARRY_HEAD = ("(Lo último del chat anterior (era muy largo y he empezado uno nuevo, más rápido). Si dice «otra vez», "
              "«de nuevo», «lo de antes» o sigue con ello, se refiere a esto:\n")


def ultimos(sesion: str | None, n: int = 3) -> str:
    """Las últimas peticiones de ese chat, para seguir el hilo al empezar uno nuevo («ponla otra vez»)."""
    if not sesion:
        return ""
    _safe(indexar, sesion)  # que esté al día: lo último acaba de pasar
    if not DB.exists():
        return ""
    con = _db()
    try:
        rows = con.execute("SELECT pedido, pasos, respuesta, session, ts, origen FROM turnos WHERE session = ? "
                           "ORDER BY ts DESC, rowid DESC LIMIT ?", (sesion, n)).fetchall()
    except sqlite3.OperationalError:
        return ""
    finally:
        con.close()
    if not rows:
        return ""
    return CARRY_HEAD + "\n".join(_line(r) for r in reversed(rows)) + "\n" + CONTEXT_END

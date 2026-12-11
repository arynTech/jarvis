"""Lo que une el Jarvis del Mac y el de Windows, sin gastar Claude y sin tocar ~/.jarvis ni la partición COMPARTIDO:
todo pasa en carpetas temporales (una «~/.jarvis» para cada sistema y una «COMPARTIDO»).

- compartido.py: llevar y traer, mezclar si los dos cambiaron (memoria, avisos, recuerdos, playlists, proyectos),
  respaldos, que solo queden 5 instantáneas y que una instantánea a medias (apagón) no cuenta.
- avisos: `sistema` (los del otro sistema ni se tocan), tareas con modelo y documentos de base.
- modelos: «hazlo con Opus», el modelo de una tarea programada.
- Telegram: al arrancar se atiende lo reciente y se descarta lo viejo (sin red: la API va simulada).

    .venv\\Scripts\\python.exe pruebas\\probar_compartido.py
    .venv\\Scripts\\python.exe pruebas\\probar_compartido.py --en E:\\   (la «COMPARTIDO» de prueba, en esa unidad:
                                                                   p. ej. la exFAT de verdad; se borra al acabar)
"""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
TMP = Path(tempfile.mkdtemp(prefix="jarvis-compartido-"))
if "--en" in sys.argv:  # la carpeta compartida de prueba en otra unidad (exFAT), dentro de TMP para borrarla al final
    COMPARTIDA = Path(tempfile.mkdtemp(prefix="jarvis-prueba-", dir=sys.argv[sys.argv.index("--en") + 1]))
else:
    COMPARTIDA = TMP / "COMPARTIDO"
    COMPARTIDA.mkdir()
os.environ["JARVIS_COMPARTIDO"] = str(COMPARTIDA)

from jarvis import atajos, avisos, compartido, modelos  # noqa: E402

fallos: list[str] = []


def ok(cond: bool, que: str) -> None:
    print(("  ✔ " if cond else "  ✘ ") + que)
    if not cond:
        fallos.append(que)


def sistema(nombre: str) -> Path:
    """Hace como si estuviéramos en ese sistema: su ~/.jarvis temporal (compartido y avisos apuntan ahí)."""
    d = TMP / nombre
    d.mkdir(exist_ok=True)
    compartido.DATA_DIR = d
    compartido.ESTADO = d / "compartido.json"
    compartido.RESPALDOS = d / "respaldos"
    compartido.SISTEMA = avisos.SISTEMA = nombre
    avisos.FILE = d / "avisos.json"
    avisos._FILE_LOCK = d / "avisos.json.lock"
    return d


def recuerdos_db(ruta: Path, filas: list[tuple[str, ...]]) -> None:
    con = sqlite3.connect(ruta)
    con.execute("PRAGMA journal_mode=WAL")  # como recuerdos.py
    con.execute("CREATE TABLE IF NOT EXISTS archivos(session TEXT PRIMARY KEY, size INTEGER, mtime REAL)")
    con.execute("CREATE VIRTUAL TABLE IF NOT EXISTS turnos USING fts5(pedido, pasos, respuesta, session UNINDEXED, "
                "ts UNINDEXED, origen UNINDEXED, tokenize='unicode61 remove_diacritics 2')")
    con.executemany("INSERT INTO turnos VALUES (?, ?, ?, ?, ?, ?)", filas)
    con.commit()
    con.close()


def pedidos(ruta: Path) -> list[str]:
    con = sqlite3.connect(ruta)
    try:
        return sorted(r[0] for r in con.execute("SELECT pedido FROM turnos"))
    finally:
        con.close()


try:
    base = compartido.raiz()
    print(f"Carpeta compartida de prueba: {base}")

    # ------------------------------------------------------------ 1. Windows lleva por primera vez
    print("1. Windows lleva lo suyo")
    w = sistema("windows")
    (w / "memory.md").write_text("- Me llamo Alex\n", encoding="utf-8")
    (w / "proyectos" / "empresa").mkdir(parents=True)
    (w / "proyectos" / "empresa" / "instrucciones.md").write_text("Tono cercano", encoding="utf-8")
    (w / "proyectos" / "activo.json").write_text('{"id": "empresa"}', encoding="utf-8")
    (w / "playlists.json").write_text(json.dumps({"Relax": [{"title": "A", "artist": "X"}]}), encoding="utf-8")
    recuerdos_db(w / "recuerdos.db", [("abre chrome", "", "hecho", "s1", "1", "app")])
    avisos.add(dt.datetime.now() + dt.timedelta(days=1), "Llamar al médico")
    print("  " + compartido.llevar())
    act = json.loads((base / "actual.json").read_text(encoding="utf-8"))
    ok(act["gen"] == 1 and act["sistema"] == "windows", "actual.json apunta a la generación 1 de Windows")
    ok(compartido.llevar() == "Nada que llevar.", "sin cambios no se escribe otra instantánea")

    # ------------------------------------------------------------ 2. El Mac arranca y lo trae
    print("2. El Mac arranca y lo trae todo")
    m = sistema("mac")
    print("  " + compartido.traer())
    ok((m / "memory.md").read_text(encoding="utf-8") == "- Me llamo Alex\n", "la memoria llega igual")
    ok((m / "proyectos" / "empresa" / "instrucciones.md").exists(), "los proyectos llegan")
    ok(not (m / "proyectos" / "activo.json").exists(), "el proyecto activo no se comparte")
    ok(pedidos(m / "recuerdos.db") == ["abre chrome"], "los recuerdos (SQLite) llegan")
    ok([a["text"] for a in avisos.pending()] == ["Llamar al médico"], "los avisos llegan")
    ok(compartido.traer() == "Al día.", "la segunda vez ya está al día")

    # ------------------------------------------------------------ 3. El Mac cambia cosas y lleva
    print("3. El Mac apunta cosas y lleva")
    with open(m / "memory.md", "a", encoding="utf-8") as f:
        f.write("- Prefiere Opus para programar\n")
    avisos.add(dt.datetime.now() + dt.timedelta(days=2), "Grabar la pantalla", kind="tarea", sistema="mac")
    recuerdos_db(m / "recuerdos.db", [("pon estopa", "", "suena", "s9", "2", "app")])
    pl = json.loads((m / "playlists.json").read_text(encoding="utf-8"))
    pl["Relax"].append({"title": "B", "artist": "Y"})
    (m / "playlists.json").write_text(json.dumps(pl), encoding="utf-8")
    print("  " + compartido.llevar())

    # ------------------------------------------------------------ 4. Windows se apagó sin llevar lo último
    print("4. Windows tenía cambios sin llevar (apagón): al arrancar, se mezclan")
    w = sistema("windows")
    with open(w / "memory.md", "a", encoding="utf-8") as f:
        f.write("- Juega al CS los viernes\n")
    avisos.add(dt.datetime.now() + dt.timedelta(days=3), "Pagar el gimnasio")
    recuerdos_db(w / "recuerdos.db", [("cierra spotify", "", "cerrado", "s2", "3", "app")])
    print("  " + compartido.traer())
    mem = (w / "memory.md").read_text(encoding="utf-8")
    ok(all(x in mem for x in ("Me llamo Alex", "Opus para programar", "CS los viernes")), "memoria mezclada por líneas")
    textos = sorted(a["text"] for a in avisos.pending())
    ok(textos == ["Grabar la pantalla", "Llamar al médico", "Pagar el gimnasio"], f"avisos mezclados por id ({textos})")
    ok(pedidos(w / "recuerdos.db") == ["abre chrome", "cierra spotify", "pon estopa"], "recuerdos mezclados por turno")
    ok(len(json.loads((w / "playlists.json").read_text(encoding="utf-8"))["Relax"]) == 2, "playlists del Mac llegan")
    ok(any((w / "respaldos").iterdir()), "antes de pisar nada hay respaldo en ~/.jarvis/respaldos")
    print("  " + compartido.llevar())
    ok(json.loads((base / "actual.json").read_text(encoding="utf-8"))["gen"] == 3, "lo mezclado se lleva (generación 3)")

    # ------------------------------------------------------------ 5. Avisos por sistema
    print("5. Avisos y tareas por sistema")
    ahora = dt.datetime.now()
    with avisos._Store() as data:  # los dos ya tocan
        for a in data["avisos"]:
            if a["text"] in ("Grabar la pantalla", "Pagar el gimnasio"):
                a["when"] = (ahora - dt.timedelta(minutes=1)).isoformat(timespec="minutes")
    due = [a["text"] for a in avisos._claim_due(ahora)]
    ok(due == ["Pagar el gimnasio"], f"Windows hace el de cualquiera y deja el del Mac ({due})")
    ok("Grabar la pantalla" in [a["text"] for a in avisos.pending()], "la tarea del Mac sigue pendiente para el Mac")
    print("  " + compartido.llevar())
    m = sistema("mac")
    print("  " + compartido.traer())
    due = [a["text"] for a in avisos._claim_due(ahora)]
    ok(due == ["Grabar la pantalla"], f"el Mac hace la suya al encenderse ({due})")

    # ------------------------------------------------------------ 6. Apagón a medio llevar
    print("6. Una instantánea a medias no cuenta")
    (base / ".tmp-roto").mkdir()
    (base / ".tmp-roto" / "memory.md").write_text("basura", encoding="utf-8")
    ok(compartido.traer() == "Al día.", "la carpeta temporal se ignora")
    for i in range(7):
        with open(m / "memory.md", "a", encoding="utf-8") as f:
            f.write(f"- nota {i}\n")
        compartido.llevar()
    snaps = sorted(p.name for p in base.glob("instantanea-*"))
    ok(len(snaps) == compartido.GUARDAR_INSTANTANEAS, f"solo quedan las {compartido.GUARDAR_INSTANTANEAS} últimas ({len(snaps)})")

    # ------------------------------------------------------------ 7. Modelos y tareas con documentos
    print("7. Modelos y tareas con documentos de base")
    ok(modelos.pedido("hazlo con opus por favor") == "claude-opus-5-5", "«hazlo con opus» → Opus 5.5")
    ok(modelos.pedido("abre la calculadora") is None, "sin pedirlo, ninguno")
    doc = TMP / "base.md"
    doc.write_text("# Guion\nHablar de la empresa.", encoding="utf-8")
    p = avisos.task_prompt("Escribe el post", "claude-opus-5-5", [str(doc)])
    ok(modelos.pedido(p) == "claude-opus-5-5", "la tarea programada lleva su modelo en la cabecera")
    ok("Hablar de la empresa" in p and "DOCUMENTOS DE BASE" in p, "y el contenido de su documento")

    # ------------------------------------------------------------ 8. Atajos
    print("8. Atajos (lo que Jarvis hizo sin Claude) en la siguiente petición")

    class Agente:
        pass

    ag = Agente()
    atajos.apuntar(ag, "pon creep", "Suena Creep (Acoustic), de Radiohead")
    ctx = atajos.contexto(ag)
    ok("pon creep" in ctx and ctx.endswith(atajos.FIN), "el contexto lleva el atajo")
    ok(atajos.contexto(ag) == "", "y se consume")

    # ------------------------------------------------------------ 9. Telegram al arrancar
    print("9. Telegram: lo reciente se atiende, lo viejo se descarta")
    from jarvis import telegram_bot as tg
    llamadas: list[dict] = []
    t0 = int(time.time())

    def api_falsa(method: str, http_timeout: float = 20, **params):  # noqa: ANN001, ANN202
        llamadas.append({"method": method, **params})
        if params.get("offset") == 0:
            return [{"update_id": 10, "message": {"date": t0 - 3 * 3600, "text": "viejo"}},
                    {"update_id": 11, "callback_query": {"id": "x"}},
                    {"update_id": 12, "message": {"date": t0 - 60, "text": "pon estopa"}}]
        return []

    tg._api = api_falsa
    offset, recientes, viejos = tg._al_arrancar()
    ok(offset == 13, "el siguiente offset confirma todo lo leído")
    ok([u["message"]["text"] for u in recientes] == ["pon estopa"], "se atiende el de hace un minuto")
    ok(viejos == 1, "se descarta el de hace 3 horas (y el botón viejo)")
    ok(llamadas[-1].get("offset") == 13, "y se confirma a Telegram para que no vuelvan")
finally:
    shutil.rmtree(TMP, ignore_errors=True)
    shutil.rmtree(COMPARTIDA, ignore_errors=True)

print()
print("TODO BIEN" if not fallos else f"FALLOS ({len(fallos)}): " + "; ".join(fallos))
sys.exit(1 if fallos else 0)

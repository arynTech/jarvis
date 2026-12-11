"""La música de Windows (winmusic.py): buscar, que suene de verdad, pausa, siguiente y playlists, sin Claude.

    <py> pruebas\\probar_musica.py          en silencio (volumen 0): solo comprueba que todo funciona
    <py> pruebas\\probar_musica.py --oir    se oye unos segundos de cada cosa

Las playlists de prueba van a una carpeta temporal: no toca las de verdad (%USERPROFILE%\\.jarvis\\playlists.json).
"""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
from jarvis import music, winmusic as m  # noqa: E402

tmp = Path(tempfile.mkdtemp(prefix="jarvis-musica-"))
m.STORE, music._LAST = tmp / "playlists.json", tmp / "music_last.json"
m.PLAYER.volume = 0.5 if "--oir" in sys.argv else 0.0
fallos: list[str] = []


def paso(nombre: str, res: str, ok: bool | None = None) -> None:
    bien = not res.startswith("Error") if ok is None else ok
    print(f"{'OK   ' if bien else 'FALLO'} {nombre}: {res}")
    if not bien:
        fallos.append(nombre)


t = time.time()
paso("pon una canción", m.play("Como Camarón Estopa", "cancion") + f" ({time.time() - t:.1f} s)")
time.sleep(3)
paso("qué suena", m.control("qué suena"))
paso("pausa", m.control("pausa"))
time.sleep(1)
paso("sigue", m.control("seguir"))
paso("artista", m.play("Estopa", "artista"))
time.sleep(3)
paso("siguiente", m.control("siguiente"))
time.sleep(3)
paso("añadir a una playlist nueva", m.add_to_playlist("Prueba", ""))
paso("pon la playlist", m.play("prueba", "auto"))
paso("playlist que no existe", m.play("", "auto", playlist="No existe"), ok=True)
paso("entender «pon Vino Tinto de Estopa»", str(music.parse_command("pon Vino Tinto de Estopa")), ok=True)
m.PLAYER.stop()
print()
print("Todo bien." if not fallos else f"{len(fallos)} fallos: {', '.join(fallos)}")
sys.exit(1 if fallos else 0)

"""rm y unlink de Jarvis: borrar sin preguntarte, pero sin que pierdas nada.

run_shell pone esta carpeta delante en el PATH, así que cada `rm` o `unlink` de Jarvis llega aquí y lo que
nombra va a la Papelera (con «Volver a colocar»): si se equivoca, lo recuperas. Nunca borra de verdad
(su carpeta de trabajo ya la vacía maintenance.py) y no toca enteras las carpetas principales.

Va sin dependencias (python -I -S) y no se fía del entorno: la carpeta personal sale de la cuenta del sistema.
"""
from __future__ import annotations

import os
import pwd
import subprocess
import sys

HOME = os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)
RM_FLAGS = set("dfiIPRrvWx")
CHUNK = 500  # rutas por llamada a /usr/bin/trash (que no pase del límite de argumentos)


def _ident(path: str, follow: bool) -> tuple[int, int] | None:
    try:
        st = os.stat(path) if follow else os.lstat(path)
    except OSError:
        return None
    return st.st_dev, st.st_ino


def _keep() -> set[tuple[int, int]]:
    """Carpetas principales, por identidad en disco: da igual cómo se escriba la ruta (mayúsculas, enlaces…)."""
    roots = ["/", "/Users", "/Applications", "/System", "/Library", "/Volumes", "/private", HOME,
             *(os.path.join(HOME, d) for d in ("Desktop", "Documents", "Downloads", "Library", "Pictures", "Movies",
                                               "Music", "Public", "Applications", ".jarvis", "jarvis"))]
    for parent in (os.path.join(HOME, "Library", "CloudStorage"), "/Volumes", HOME):
        try:
            roots += [os.path.join(parent, n) for n in os.listdir(parent)
                      if parent != HOME or n.startswith(("OneDrive", "Google Drive", "Dropbox", "iCloud", "."))]
        except OSError:
            pass
    ids = {_ident(r, follow) for r in roots for follow in (True, False)}
    ids.discard(None)
    return ids  # type: ignore[return-value]


def _where(op: str) -> str:
    """Lo que se borraría de verdad: la carpeta se resuelve como lo hace el sistema (enlaces antes que «..») y
    el último nombre no se sigue (rm quita el enlace), salvo con «/» al final, que rm sí sigue."""
    if op.rstrip("/") != op:
        return os.path.realpath(op)
    head, tail = os.path.split(op)
    return os.path.join(os.path.realpath(head or "."), tail)


def _trash(paths: list[str]) -> list[str]:
    """A la Papelera. Devuelve lo que no se ha podido mover (eso no se borra)."""
    failed = []
    for i in range(0, len(paths), CHUNK):
        part = paths[i:i + CHUNK]
        try:
            subprocess.run(["/usr/bin/trash", *part], capture_output=True, text=True, stdin=subprocess.DEVNULL)
        except OSError:
            pass
        failed += [p for p in part if os.path.lexists(p)]
    return failed


def main(prog: str, args: list[str]) -> int:
    flags: list[str] = []
    if prog == "unlink":  # como el de macOS: `unlink archivo` o `unlink -- archivo`, nada más
        ops = args[1:] if len(args) == 2 and args[0] == "--" else args
        if len(ops) != 1 or (ops is args and ops[0].startswith("-")):
            print("usage: rm [-f | -i] [-dIPRrvWx] file ...\n       unlink [--] file", file=sys.stderr)
            return 64
    else:
        i = 0
        while i < len(args) and args[i].startswith("-") and args[i] != "-":
            if args[i] == "--":
                i += 1
                break
            if set(args[i][1:]) - RM_FLAGS:  # que /bin/rm dé su error de uso (solo con opciones no borra nada)
                return subprocess.run(["/bin/rm", args[i]], stdin=subprocess.DEVNULL).returncode
            flags.append(args[i])
            i += 1
        ops = args[i:]
        if not ops:  # sin nada que borrar: el mismo mensaje y código de salida que /bin/rm
            return subprocess.run(["/bin/rm", *flags], stdin=subprocess.DEVNULL).returncode
    letters = "".join(f[1:] for f in flags)
    recursive, force = bool(set(letters) & set("rR")), "f" in letters
    keep = _keep()
    rc, trash, shown = 0, [], []
    for op in ops:
        if os.path.basename(op.rstrip("/")) in (".", ".."):
            print(f'{prog}: "." and ".." may not be removed', file=sys.stderr)
            rc = 1
            continue
        if not os.path.lexists(op):
            if not force:
                print(f"{prog}: {op}: No such file or directory", file=sys.stderr)
                rc = 1
            continue
        where = _where(op)
        if _ident(where, follow=False) in keep or _ident(op, follow=op.endswith("/")) in keep:
            print(f"{prog}: {op}: es una carpeta principal; Jarvis no la borra entera", file=sys.stderr)
            rc = 1
            continue
        if os.path.isdir(where) and not os.path.islink(where) and (prog == "unlink" or not recursive):
            try:
                empty = not os.listdir(where)
            except OSError:
                empty = False
            if prog == "unlink" or "d" not in letters or not empty:
                print(f"{prog}: {op}: {'Directory not empty' if 'd' in letters else 'is a directory'}",
                      file=sys.stderr)
                rc = 1
                continue
        if where not in trash and not any(where.startswith(t + os.sep) for t in trash):
            trash.append(where)
            shown.append(op)
    failed = _trash(trash)
    for p in failed:
        print(f"{prog}: {p}: no se pudo mover a la Papelera; no lo he borrado", file=sys.stderr)
    if "v" in letters:
        print("\n".join(op for op, w in zip(shown, trash) if w not in failed))
    return 1 if failed else rc


if __name__ == "__main__":
    sys.exit(main(os.path.basename(sys.argv[1]), sys.argv[2:]))

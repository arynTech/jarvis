"""Guardián: decide qué acciones de Jarvis necesitan tu permiso.

Dos reglas:
1. Por naturaleza: lo que no sea claramente inofensivo (lista de permitidos, no de prohibidos) pide
   confirmación: comandos que no son de solo lectura, AppleScript que ejecuta shell o borra/envía,
   leer secretos, escribir fuera de tus carpetas de documentos o en sitios que arrancan cosas solas,
   abrir ejecutables.
2. Por contexto («modo desconfiado»): si en esta petición Jarvis ha leído contenido de fuera (correo,
   Notion, web), ese contenido podría intentar manipularle. La primera acción con efectos después de
   eso pide confirmación; si dices que sí, el resto de la petición sigue sin preguntar.
"""
from __future__ import annotations

import contextvars
import re
import shlex
import sys
from pathlib import Path
from typing import Any

from .config import AJUSTES_FILE, PROJECT_DIR, WORK_DIR

HOME = Path.home()

# ---------------------------------------------------------------- estado por petición
# {"tainted": bool, "source": str, "approved": bool}; lo pone el cerebro al empezar cada petición.
turn_state: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar("turn_state", default=None)

# Herramientas externas cuyo resultado es contenido de terceros
UNTRUSTED_PREFIXES = ("mcp__claude_ai_", "WebFetch", "WebSearch")

# Herramientas de Jarvis con efectos (en modo desconfiado piden permiso)
SIDE_EFFECT = {"run_shell", "run_applescript", "write_file", "remember", "forget", "aprender", "open", "click",
               "type_text", "press_keys", "choose_files", "clipboard", "chrome",
               "schedule_task", "descargar_video"}


def has_side_effect(name: str, args: dict[str, Any]) -> bool:
    if name == "chrome":  # leer una página o el historial no cambia nada
        return args.get("action") in ("abrir", "pulsar", "subir", "descargar", "escribir", "tecla")
    if name == "aprender":  # verlas no cambia nada
        return args.get("action", "guardar") != "ver"
    if name == "proyecto":  # mirar los proyectos no cambia nada
        return args.get("accion") not in ("listar", "ver")
    return name in SIDE_EFFECT

# ---------------------------------------------------------------- rutas
SENSITIVE = [HOME / p for p in (
    ".ssh", ".aws", ".gnupg", ".config/gh", ".netrc", ".claude.json", ".claude", ".docker/config.json",
    "Library/Keychains", "Library/Cookies", "Library/Messages", "Library/Mail", "Library/Safari",
    "Library/Application Support/Google/Chrome", "Library/Application Support/Firefox",
    "Library/Group Containers", "Library/Containers",
)] + [PROJECT_DIR / ".env", AJUSTES_FILE]  # la configuración de Jarvis, esté donde esté instalado
AUTORUN = [HOME / p for p in (
    "Library/LaunchAgents", ".zshrc", ".zprofile", ".zshenv", ".bashrc", ".bash_profile", ".profile",
    ".ssh", ".jarvis/memory.md", ".jarvis/lecciones.md",
    "Library/Application Support/com.apple.backgroundtaskmanagementagent",
)] + [PROJECT_DIR]  # el propio código de Jarvis: cambiarlo es cambiar lo que se ejecuta al arrancar
WRITE_OK = [HOME / p for p in ("Desktop", "Documents", "Downloads")]
EXEC_SUFFIXES = {".command", ".sh", ".app", ".pkg", ".dmg", ".terminal", ".tool", ".workflow", ".scpt",
                 ".applescript", ".py", ".jar", ".mpkg"}
if sys.platform == "win32":  # lo que en Windows se ejecuta al abrirlo
    EXEC_SUFFIXES |= {".exe", ".com", ".bat", ".cmd", ".ps1", ".psm1", ".msi", ".msix", ".appx", ".vbs", ".vbe",
                      ".js", ".jse", ".wsf", ".wsh", ".hta", ".scr", ".pif", ".lnk", ".reg", ".cpl", ".inf"}
_SENSITIVE_WORDS = re.compile(r"\.ssh|\.aws|\.gnupg|\.netrc|\.env\b|\.claude|keychain|cookies|id_rsa|id_ed25519|"
                              r"password|contraseña|token|secret", re.I)


def _expand(path: str) -> Path:
    try:
        return Path(path).expanduser()
    except RuntimeError:  # «~~» o «~alguien» que no es una cuenta: no es una ruta de casa
        return Path(path)


def _resolve(path: str) -> Path:
    return _expand(path).resolve()


def _under(p: Path, roots: list[Path]) -> bool:
    return any(p == r or r in p.parents for r in roots)


# ---------------------------------------------------------------- shell
# Sin preguntar: comandos de solo lectura (con tuberías, bucles, `cd` y `2>/dev/null`) y crear, copiar o borrar
# dentro de la carpeta de trabajo de Jarvis (~/.jarvis/tmp). Todo lo demás pide permiso.
_READONLY = {
    "ls", "pwd", "whoami", "id", "hostname", "date", "cal", "uptime", "uname", "sw_vers", "df", "du", "ps",
    "pmset", "system_profiler", "mdfind", "mdls", "which", "echo", "printf", "cat", "head", "tail", "less",
    "grep", "egrep", "rg", "wc", "sort", "uniq", "cut", "tr", "file", "stat", "find", "ping", "host", "dig",
    "nslookup", "ifconfig", "lsof", "sysctl", "top", "defaults", "say", "pbpaste", "true", "sleep", "basename",
    "dirname", "realpath", "diff", "cmp", "tree", "jq", "xargs", "pgrep", "test", "[", "[[", "]]", "seq", "read",
    "false", ":", "column", "nl", "fold", "rev", "comm", "paste", "od", "hexdump", "strings", "base64", "md5",
    "shasum", "expr", "bc", "sed", "awk", "fgrep", "zipinfo", "printenv", "type", "readlink",
}
_BAD_ARGS = {"find": {"-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"}, "xargs": set()}
# Escriben o borran: solo sin preguntar si todo lo que tocan está en la carpeta de trabajo
_WRITERS = {"cp", "mv", "rm", "rmdir", "mkdir", "touch", "tee", "zip"}
_BIN_DIRS = ("/bin/", "/usr/bin/", "/usr/sbin/", "/sbin/", "/opt/homebrew/bin/", "/usr/local/bin/")
_RISKY_VARS = re.compile(r"^(?:PATH|DYLD_\w*|LD_\w*|BASH_ENV|ENV|ZDOTDIR|IFS|PS4|PROMPT_COMMAND|SHELLOPTS)=")
_KEYWORDS = {"do", "then", "else", "elif", "while", "until", "if", "!", "{", "(", "time"}
_CLOSERS = {"done", "fi", "}", ")", "esac"}
_SEPARATORS = {";", "&&", "||", "|", "|&", "&", ";;"}
_OUT = {">", ">>", ">|", "&>", "&>>"}
_OPS = re.compile(r"&>>|&>|>>|>&|>\||<<<|<<|<&|<>|&&|\|\||\|&|;;|[;&|<>()]")
_SAFE_SINKS = {"/dev/null", "/dev/stdout", "/dev/stderr"}


def _tokens(command: str) -> list[str]:
    """Palabras y operadores (`;`, `|`, `>`…) respetando las comillas."""
    lex = shlex.shlex(command.replace("\n", " ; "), posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    out: list[str] = []
    for tok in lex:
        out += _OPS.findall(tok) if tok and set(tok) <= set("();<>|&") else [tok]
    return out


def _path(arg: str, cwd: Path | None) -> Path | None:
    """Ruta absoluta de un argumento (hasta el primer comodín), o None si no se puede saber (variables…)."""
    arg = re.sub(r"^\$\{?HOME\}?(?=/|$)", str(HOME), arg)
    if "$" in arg:
        return None
    parts = _expand(arg).parts
    fixed = []
    for part in parts:  # «~/.jarvis/tmp/*» → ~/.jarvis/tmp/_ (dentro); «~/.jarvis/tmp*» → ~/.jarvis/_ (fuera)
        if re.search(r"[*?\[]", part):
            fixed.append("_")
            break
        fixed.append(part)
    p = Path(*fixed) if fixed else Path(".")
    if not p.is_absolute():
        if cwd is None:
            return None
        p = cwd / p
    return p.resolve()


def _in_work(arg: str, cwd: Path | None) -> bool:
    p = _path(arg, cwd)
    return p is not None and _under(p, [WORK_DIR])


def _args(words: list[str]) -> list[str]:
    return [w for w in words if not w.startswith("-")]


def _writer_reason(cmd: str, words: list[str], cwd: Path | None) -> str | None:
    """cp, mv, rm… sin permiso solo si escriben o borran dentro de la carpeta de trabajo."""
    outside = f"«{cmd}» cambia archivos fuera de tu carpeta de trabajo ({WORK_DIR})."
    args = _args(words[1:])
    if not args:
        return None
    if cmd == "cp":  # origen: cualquiera que no sea secreto; destino: la carpeta de trabajo
        if not _in_work(args[-1], cwd):
            return outside
        return next((r for a in args[:-1] if (r := _read_arg_reason(a, cwd))), None)
    if cmd == "mkdir":  # crear carpetas no borra nada: también vale en Escritorio, Documentos y Descargas
        ok = all((p := _path(a, cwd)) is not None and _under(p, [WORK_DIR, *WRITE_OK]) for a in args)
        return None if ok else outside
    if cmd == "zip":
        if any(w.startswith(("-T", "--unzip-command")) or w == "-TT" for w in words[1:]):
            return "«zip» con opciones que ejecutan comandos."
        if not _in_work(args[0], cwd):
            return outside
        return next((r for a in args[1:] if (r := _read_arg_reason(a, cwd))), None)
    # mv, rm, rmdir, touch, tee: todo lo que nombran tiene que estar en la carpeta de trabajo
    return None if all(_in_work(a, cwd) for a in args) else outside


def _read_arg_reason(arg: str, cwd: Path | None) -> str | None:
    """Leer: vale cualquier sitio salvo los de datos sensibles (Mensajes, Mail, llaveros…)."""
    if not re.search(r"[/~]", arg):
        return None
    p = _path(arg, cwd)
    return read_reason(str(p)) if p is not None else None


def _command_reason(words: list[str], cwd: Path | None) -> str | None:
    """Motivo para preguntar por un comando simple (sin operadores), o None si es inofensivo."""
    while words and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):  # VAR=valor delante
        if _RISKY_VARS.match(words[0]):
            return f"Cambia «{words[0].split('=')[0]}», que decide qué programas se ejecutan."
        words = words[1:]
    while words and Path(words[0]).name in ("timeout", "gtimeout"):  # timeout 40 cmd → cmd
        rest = words[1:]
        while rest and rest[0].startswith("-"):
            rest = rest[1:]
        words = rest[1:]
    if not words:
        return None
    cmd = Path(words[0]).name
    if "/" in words[0] and not words[0].startswith(_BIN_DIRS):
        return f"«{words[0]}» es un programa fuera de las carpetas del sistema."
    if cmd == "open":  # abrir una web o una app: lo mismo que la herramienta open (sin permiso)
        return _open_command_reason(words[1:])
    if cmd in _WRITERS:
        return _writer_reason(cmd, words, cwd)
    if cmd not in _READONLY:
        return f"«{cmd}» no es un comando de solo lectura."
    if cmd == "xargs":
        rest = _args(words[1:])
        if rest and Path(rest[0]).name not in _READONLY - {"xargs"}:
            return "xargs ejecutaría otro comando."
    if cmd in _BAD_ARGS and _BAD_ARGS[cmd] & set(words[1:]):
        return f"«{cmd}» con opciones que modifican o ejecutan."
    if cmd == "find":
        roots = []
        for w in words[1:]:
            if w.startswith("-") or w in ("(", "!"):
                break
            roots.append(w)
        roots = roots or ["."]
        if "-delete" in words and not all(_in_work(r, cwd) for r in roots):
            return "«find -delete» borraría fuera de tu carpeta de trabajo."
        for flag in ("-exec", "-execdir"):
            if flag in words[:-1]:  # lo que ejecuta, con {} = un archivo de dentro de cada carpeta de búsqueda
                sub = words[words.index(flag) + 1:]
                sub = sub[:sub.index("+")] if "+" in sub else sub
                for r in roots:
                    base = _path(r, cwd)  # si no se sabe dónde es, {} queda relativo: leer vale, escribir o borrar no
                    inner = [(str(base / "_") if base else "_") if w == "{}" else w for w in sub]
                    if reason := _command_reason(inner, cwd):
                        return f"find -exec: {reason}"
    if cmd == "sed" and (any(w in ("-i", "-I", "--in-place") or w.startswith(("-i", "--in-place=")) for w in words[1:])
                         or any(re.search(r"(?:^|[;/}])\s*[we](?:\s|$)|/[gpIi0-9]*e[gpIi0-9]*$", w) for w in words[1:])):
        return "«sed» que modifica archivos o ejecuta comandos."
    if cmd == "awk" and any(re.search(r"system\s*\(|getline|\|\s*\"|printf?[^;}]*>", w) for w in words[1:]):
        return "«awk» que escribe o ejecuta comandos."
    if cmd == "defaults" and (len(words) < 2 or words[1] not in ("read", "domains", "read-type")):
        return "defaults que cambia ajustes."
    if cmd == "top" and "-l" not in words:
        return "top interactivo."
    return next((r for a in words[1:] if (r := _read_arg_reason(a, cwd))), None)


def shell_reason(command: str) -> str | None:
    """None si el comando es inofensivo (solo lee, o solo toca la carpeta de trabajo); si no, el motivo."""
    if _SENSITIVE_WORDS.search(command):
        return "Toca archivos o datos sensibles (claves, contraseñas, cookies…)."
    if re.search(r"\beval\b", command):
        return "Evalúa código."
    for _ in range(20):  # $(…), `…`, <(…): lo de dentro tiene que ser inofensivo también
        m = re.search(r"\$\(([^()]*)\)|`([^`]*)`|[<>]\(([^()]*)\)", command)
        if not m:
            break
        if reason := shell_reason(next(g for g in m.groups() if g is not None)):
            return f"Dentro de una sustitución: {reason}"
        command = f"{command[:m.start()]} SUBST {command[m.end():]}"
    if re.search(r"\$\(|`|[<>]\(", command):
        return "No he podido analizar las sustituciones del comando."
    try:
        tokens = _tokens(command)
    except ValueError:
        return "No he podido analizar el comando."
    # Carpeta actual, o None si no es seguro dónde estamos. run_shell arranca en tu carpeta personal; después
    # de un «cd» solo nos fiamos mientras lo que sigue vaya con && (si el cd falla, eso no se ejecuta).
    cwd: Path | None = HOME
    after_cd, prev_sep = False, ";"
    words: list[str] = []
    i = 0
    while i <= len(tokens):
        tok = tokens[i] if i < len(tokens) else ";"
        i += 1
        if tok in _OUT | {">&", "<", "<>", "<&", "<<", "<<<"}:  # redirección: `2>/dev/null`, `> archivo`…
            if words and words[-1].isdigit():
                words.pop()  # el «2» de «2>» no es un argumento
            target = tokens[i] if i < len(tokens) else ""
            i += 1
            if tok in (">&", "<&") and (target.isdigit() or target == "-"):
                continue
            if tok in ("<<", "<<<"):
                continue
            if tok in ("<", "<>"):
                if reason := _read_arg_reason(target, cwd):
                    return reason
                if tok == "<":
                    continue
            if target not in _SAFE_SINKS and not _in_work(target, cwd):
                return f"Escribe en «{target}», fuera de tu carpeta de trabajo ({WORK_DIR})."
            continue
        if tok not in _SEPARATORS and not (tok == ")" and words and Path(words[0]).name not in ("find", "test", "[")):
            if not (tok == "(" and not words):
                words.append(tok)
            continue
        # fin de un comando simple; tok es lo que lo termina (;, &&, |, un «)»…)
        negated = False
        while words and (words[0] in _KEYWORDS or words[0] in _CLOSERS):
            negated |= words[0] == "!"
            words = words[1:]
        if words and words[0] == "for":  # «for d in */»: solo nombra cosas
            words = []
        if words and words[0] == "case":
            return "No sé comprobar «case»."
        if words and Path(words[0]).name == "cd":
            target = next(iter(_args(words[1:])), "~")
            if reason := _read_arg_reason(target, cwd):
                return reason
            sure = tok == "&&" and prev_sep not in ("|", "|&") and not negated and target != "-"
            cwd = _path(target, cwd) if sure else None
            after_cd = True
        else:
            if words and (reason := _command_reason(words, cwd)):
                return reason
            if after_cd and tok not in ("&&", "|", "|&"):
                cwd = None
        prev_sep = tok
        words = []
    return None


def _open_command_reason(args: list[str]) -> str | None:
    """`open [-a App] [-g] [-j] [-n] objetivo…`: se permite si cada objetivo lo permitiría la herramienta open
    (webs http/https, apps, archivos que no son programas). Otras opciones (--args, -e, -t…) se preguntan."""
    targets, i = [], 0
    while i < len(args):
        a = args[i]
        if a in ("-a", "-b"):  # la app que abre (por nombre o por identificador)
            i += 2
            continue
        if a in ("-g", "-j", "-n", "-F", "-W", "-R"):
            i += 1
            continue
        if a.startswith("-"):
            return f"«open {a}» puede ejecutar o cambiar cosas."
        targets.append(a)
        i += 1
    for t in targets:
        if reason := open_reason(t):
            return reason
    return None


# ---------------------------------------------------------------- AppleScript
_AS_DANGER = re.compile(
    r"do shell script|\bdelete\b|\bremove\b|move .* to (the )?trash|empty (the )?trash|\bsend\b|"
    r"outgoing message|run script|\berase\b|shut ?down|restart|log ?out|password|contraseña|"
    r"system attribute|\bwrite\b|open for access|administrator privileges", re.I)


def applescript_reason(script: str) -> str | None:
    if m := _AS_DANGER.search(script):
        return f"El script incluye «{m.group(0)}»."
    return None


# ---------------------------------------------------------------- archivos y apertura
def read_reason(path: str) -> str | None:
    p = _resolve(path)
    if _under(p, SENSITIVE) or _SENSITIVE_WORDS.search(str(p)):
        return f"{p} contiene datos sensibles."
    return None


def write_reason(path: str, append: bool = False) -> str | None:
    p = _resolve(path)
    if _under(p, [WORK_DIR]):  # su carpeta de trabajo: ahí escribe y sobrescribe sin preguntar
        return None
    if _under(p, AUTORUN) or _under(p, SENSITIVE):
        return f"{p} es una zona protegida (arranque automático, configuración o secretos)."
    if not _under(p, WRITE_OK):
        return f"{p} está fuera de Escritorio, Documentos y Descargas."
    if p.exists() and not append:
        return f"Sobrescribiría {p}."
    return None


def open_reason(target: str) -> str | None:
    if re.match(r"^[a-z][a-z0-9.+-]*://", target, re.I):
        if re.match(r"^(https?|music|musics|itms|itmss|itms-apps|macappstore|maps|spotify|x-apple\.systempreferences)://",
                    target, re.I):  # webs y apps que solo enseñan algo (Música, App Store, Mapas, Ajustes)
            return None
        return f"Abre un enlace especial ({target.split(':')[0]}:)."
    if "/" in target or "\\" in target or target.startswith(("~", ".")) or \
            (sys.platform == "win32" and Path(target).suffix.lower() in EXEC_SUFFIXES):  # C:\…, programa.exe
        p = _resolve(target)
        if p.suffix.lower() in EXEC_SUFFIXES and not str(p).startswith(("/Applications/", "/System/")):
            return f"{p.name} es un programa o script: abrirlo lo ejecutaría."
    return None


# ---------------------------------------------------------------- modo autónomo
# Con JARVIS_AUTONOMO=1 lo que reason_for preguntaría pasa solo, salvo esto: lo grave o irreversible.
_CRITICAL_SHELL = [(re.compile(p, re.I), why) for p, why in (
    (r"\b(sudo|su|doas)\b", "Usa permisos de administrador."),
    (r"\b(shred|srm|truncate)\b|\s-delete\b", "Borra archivos."),
    (r"\bdd\b|\bmkfs|\bnewfs_|\bfdisk\b|\bdiskutil\s+(erase|partition|zero|random|secure|reformat|apfs\s+delete)",
     "Toca discos."),
    (r"\b(tccutil|csrutil|spctl|nvram|systemsetup|fdesetup|pfctl|kextload|kmutil|systemextensionsctl|socketfilterfw)\b"
     r"|\bnetworksetup\s+-set|\bscutil\s+--set|\bdscl\s+\S+\s+-(create|append|delete|passwd|change)"
     r"|\bsoftwareupdate\s+(-i|--install)|\bsecurity\s+(find-\S*password|dump-keychain|delete|export|add-|set-|unlock)",
     "Cambia la seguridad o los ajustes del sistema."),
    (r"\b(shutdown|reboot|halt)\b", "Apaga o reinicia el Mac."),
    (r"\blaunchctl\b|\bcrontab\b(?!\s+-l)|LaunchAgents|LaunchDaemons|\.(zshrc|zprofile|zshenv|bashrc|bash_profile|profile)\b"
     r"|(~|/Users/[^/\s]+)/jarvis\b|\.jarvis/(?:memory|lecciones)\.md", "Toca el arranque automático o el propio Jarvis."),
    (r"\bgit\s+(push|reset\s+--hard|clean\b|branch\s+-D|filter-branch)", "Publica o deshace cambios de git."),
    (r"\b(curl|wget)\b[^;&]*\|\s*(sudo\s+)?\w*sh\b|\bsh\s+<\(", "Descarga y ejecuta código."),
    (r"\b(mail|sendmail|msmtp)\b", "Envía correo."),
)]
# Tras leer una web o un correo, mandar datos fuera también se pregunta (podría ser una trampa del contenido)
_UPLOAD = re.compile(r"\b(nc|ncat|netcat|scp|sftp|ftp|telnet|rsync)\b"
                     r"|\b(curl|wget)\b[^;&|]*(\s-d\b|--data|\s-F\b|--form|\s-T\b|--upload|-X\s*(POST|PUT))", re.I)
_AS_CRITICAL = re.compile(
    r"\bdelete\b|\bremove\b|move .* to (the )?trash|empty (the )?trash|\bsend\b|outgoing message|\berase\b|"
    r"shut ?down|restart|log ?out|password|contraseña|administrator privileges", re.I)


# rm y unlink: en run_shell van por shims/saferm.py (fuera de su carpeta de trabajo, a la Papelera), así que
# borrar no se pregunta. Sí se pregunta si el comando podría saltarse ese rm: con la ruta del de verdad
# (/bin/rm), cambiando el PATH o las variables, o en otro intérprete o máquina que no lo usa.
_RM = re.compile(r"\b(rm|unlink)\b")
_RM_BYPASS = re.compile(
    r"/(rm|unlink)\b|\b(rm|unlink)\s*\(\s*\)|\b(PATH|BASH_ENV|ENV|JARVIS_\w*)\b"
    r"|\b(env|export|declare|typeset|readonly|local|source|eval|exec|hash|enable|builtin|command|alias|function"
    r"|unset|mapfile|readarray|zmodload|osascript|ssh|zsh|ksh|csh|tcsh|fish|screen|tmux|launchctl)\b"
    r"|\bprintf\s+-v\b|\bread\b[^;&|\n]*\$|\bset\s+-\w*a|(^|[;&|(]\s*)\.\s+\S")
_SHIM = Path(__file__).parent / "shims" / "rm"


def _shell_critical(command: str, tainted: bool, shim: bool = False) -> str | None:
    if _SENSITIVE_WORDS.search(command):
        return "Toca datos sensibles (claves, contraseñas, cookies…)."
    for rx, why in _CRITICAL_SHELL:
        if rx.search(command):
            return why
    if _RM.search(command) and (not shim or _RM_BYPASS.search(command)):
        return "Borra archivos." if not shim else "Borra archivos saltándose la Papelera."
    if "osascript" in command and (m := _AS_CRITICAL.search(command)):
        return f"El script incluye «{m.group(0)}»."
    if tainted and _UPLOAD.search(command):
        return "Envía datos fuera justo después de leer contenido externo."
    try:
        tokens = _tokens(command)
    except ValueError:
        return "No he podido analizar el comando."
    for i, tok in enumerate(tokens):
        if re.search(r"[/~]", tok) and (p := _path(tok, None)) is not None and (why := read_reason(str(p))):
            return why
        # `> archivo` (no `>>`) machaca un archivo que ya existe
        if tok in (">", ">|", "&>") and i + 1 < len(tokens) and tokens[i + 1] not in _SAFE_SINKS:
            p = _path(tokens[i + 1], HOME)
            if p is not None and p.is_file() and not _under(p, [WORK_DIR]):
                return f"Sobrescribiría {p}."
    return None


# ---------------------------------------------------------------- PowerShell (Windows)
# En Windows run_shell y run_applescript ejecutan PowerShell: lo de arriba (sh, AppleScript, shlex) no lo entiende.
# Lo grave se busca por nombre de cmdlet, alias y ejecutable (sin distinguir mayúsculas, como PowerShell). Es una
# lista de lo que se pregunta siempre; lo que no es claramente de solo lectura se pregunta fuera del modo autónomo.
_CRITICAL_PS = [(re.compile(p, re.I), why) for p, why in (
    (r"\b(Remove-Item|ri|rm|rmdir|rd|del|erase|Clear-Content|clc|Clear-Item|cli|Clear-RecycleBin|"
     r"Remove-ItemProperty|rp)\b|\[(System\.)?IO\.(File|Directory)\]::Delete|\.Delete\(|\bvssadmin\b|\bwbadmin\b"
     r"|\bcipher\b[^;|\n]*/w|\bsdelete\b", "Borra archivos."),
    (r"\b(Format-Volume|Clear-Disk|Initialize-Disk|Remove-Partition|New-Partition|Resize-Partition|Set-Partition|"
     r"Set-Disk|diskpart|bcdedit|bootrec|mountvol|manage-bde|Disable-BitLocker|Enable-BitLocker)\b"
     r"|\bformat(\.com)?\s+[a-z]:", "Toca discos."),
    (r"\b(Stop-Computer|Restart-Computer|Suspend-Computer|shutdown|logoff|tsdiscon)\b|SetSuspendState",
     "Apaga, reinicia o cierra la sesión del PC."),
    (r"-Verb\s+['\"]?RunAs|\brunas\b|\bgsudo\b|\bsudo\b", "Usa permisos de administrador."),
    (r"\b(Set-ExecutionPolicy|Set-MpPreference|Add-MpPreference|Remove-MpPreference|Disable-WindowsOptionalFeature|"
     r"Enable-WindowsOptionalFeature|Set-NetFirewall\w*|New-NetFirewallRule|Remove-NetFirewallRule|netsh|"
     r"Disable-NetAdapter|Set-NetIPAddress|Set-DnsClientServerAddress|Set-Service|Stop-Service|New-Service|"
     r"Remove-Service|Set-ItemProperty|sp|New-ItemProperty|Set-Acl|icacls|cacls|takeown|Uninstall-\w+|"
     r"Remove-AppxPackage|Remove-WindowsCapability|Add-WindowsCapability|wmic|Set-TimeZone|Set-Date|"
     r"New-LocalUser|Set-LocalUser|Remove-LocalUser|Add-LocalGroupMember|Remove-LocalGroupMember|"
     r"Enable-PSRemoting|Set-PSSessionConfiguration|Set-WSManQuickConfig|Install-Module|Install-Package|"
     r"Register-PSRepository|Set-WinSystemLocale|Set-Culture|Set-WinUserLanguageList|Disable-ComputerRestore|"
     r"Checkpoint-Computer|Restore-Computer)\b"
     r"|\bsc(\.exe)?\s+(config|delete|stop|create|failure|sdset)\b|\breg(\.exe)?\s+(add|delete|import|load|"
     r"restore|unload|copy)\b|\bnet(\.exe)?\s+(user|localgroup|share|accounts|stop|use)\b"
     r"|\bwinget\b[^;|\n]*\b(uninstall|remove)\b|\battrib\b[^;|\n]*[+-][shr]\b"
     r"|SetEnvironmentVariable\([^)]*['\"](User|Machine)['\"]|\bsetx\b|HKLM:|HKEY_LOCAL_MACHINE",
     "Cambia la seguridad o los ajustes del sistema."),
    (r"\b(schtasks|Register-ScheduledTask|New-ScheduledTask\w*|Set-ScheduledTask|Unregister-ScheduledTask|"
     r"Register-ScheduledJob)\b|CurrentVersion\\+(Run|RunOnce|Winlogon|Policies)|Start Menu\\+Programs\\+Startup"
     r"|shell:startup|\$PROFILE\b|WindowsPowerShell\\+\S*profile\.ps1", "Toca el arranque automático."),
    (r"\.jarvis[\\/]+(memory|lecciones)\.md|[\\/]app[\\/]+jarvis\b|[\\/]jarvis[\\/]+\w+\.py\b|[\\/]\.env\b",
     "Toca el propio Jarvis."),
    (r"\b(Invoke-Expression|iex)\b|-e(nc(odedcommand)?)?\s+[A-Za-z0-9+/=]{16,}|FromBase64String|DownloadString|"
     r"DownloadFile|DownloadData|\bmshta\b|\bregsvr32\b|\brundll32\b|\bcertutil\b[^;|\n]*-(urlcache|decode)"
     r"|\bbitsadmin\b|Add-Type\b[^;|\n]*-(TypeDefinition|MemberDefinition)|Set-Alias|New-Alias",
     "Descarga o ejecuta código oculto."),
    (r"\bSend-MailMessage\b|\bSmtpClient\b|Outlook\.Application|\bblat\b", "Envía correo."),
    (r"\bgit\s+(push|reset\s+--hard|clean\b|branch\s+-D|filter-branch)", "Publica o deshace cambios de git."),
    # Lo que sigue pasaba sin preguntar en modo autónomo (visto el 10/11/2026: instaló Python y FFmpeg con winget)
    (r"\bwinget\b[^;|\n]*\b(install|upgrade|import)\b|\bmsiexec\b|\bchoco(latey)?\s+(install|upgrade)\b"
     r"|\bscoop\s+install\b|\b(pip3?|pipx|npm|pnpm|yarn|bun)\s+(install|i|add)\b|-m\s+pip\s+install\b"
     r"|\buv\s+(pip\s+install|tool\s+install|add)\b|\b(Install-Script|Add-AppxPackage|Add-AppPackage)\b",
     "Instala programas o paquetes."),
    (r"\b(Stop-Process|spps|kill|taskkill)\b", "Cierra programas a la fuerza (se pierde lo que no esté guardado)."),
    (r"&\s*\(|\[scriptblock\]::Create|\b(Invoke-Command|icm|Start-Job)\b",
     "Ejecuta un comando construido al vuelo (no se puede saber qué hará)."),
)]
# Ejecutar un programa o script que está en Descargas, el Escritorio o una carpeta temporal (lo que llega de fuera).
# Con la herramienta `open` ya se preguntaba; con Start-Process, no.
_PS_RUN = re.compile(r"\b(Start-Process|saps|start|Invoke-Item|ii)\b|(^|[;|&(]\s*)&\s*['\"$]|(^|[;|]\s*)['\"]?[a-z]:\\",
                     re.I)
_PS_USER_EXE = re.compile(r"(Downloads|Descargas|Desktop|Escritorio|\\Temp|\\tmp|\$env:TEMP)[\\/][^;|\n]*"
                          r"\.(exe|msi|msix|appx|bat|cmd|vbs|vbe|js|jse|wsf|scr|com|ps1|hta)\b", re.I)
_PS_SENSITIVE = re.compile(r"Login Data|Web Data|Local State|\\Credentials\\|\\Protect\\|\bcmdkey\b|\bvaultcmd\b|"
                           r"Get-StoredCredential|ConvertFrom-SecureString|\bSAM\b|\bntds\b|Get-Clipboard\b"
                           r"[^;|\n]*\|\s*(Invoke-WebRequest|Invoke-RestMethod|iwr|irm)", re.I)
# Machacar un archivo que ya existe (sin -Append) o con «>»; dentro de la carpeta de trabajo de Jarvis vale
_PS_OVERWRITE = re.compile(r"\b(Set-Content|Out-File|tee|Tee-Object)\b(?![^;|\n]*-Append)|(?<![>2&])>(?!>)\s*['\"]?"
                           r"(?![$]null)[^\s'\";|]|\]::(WriteAll\w+|AppendAll\w+|Move|Replace|Copy)\("
                           r"|\.(MoveTo|CopyTo|Replace)\("
                           r"|\b(Copy-Item|cpi|copy|cp|Move-Item|mi|move|mv)\b[^;|\n]*\s-Force\b", re.I)
_PS_UPLOAD = re.compile(r"\b(Invoke-WebRequest|iwr|Invoke-RestMethod|irm|curl|wget|curl\.exe)\b[^;|\n]*"
                        r"(-Method\s+['\"]?(Post|Put|Patch)|-Body\b|-InFile\b|-Form\b|\s-d\s|--data|\s-F\s|\s-T\s|"
                        r"--upload)|UploadString|UploadFile|UploadData|\b(ftp|scp|sftp|nc|ncat)\b", re.I)
# Lo que solo mira: los verbos de PowerShell que no cambian nada y los alias de siempre para leer
_PS_READ_VERBS = re.compile(r"^(Get|Test|Select|Measure|Format|Sort|Where|ForEach|Group|Compare|Find|Search|Resolve|"
                            r"Convert|ConvertTo|ConvertFrom|Out-String|Out-Null|Write-Output|Write-Host|Join|Split|"
                            r"Read|Show|Trace|Wait|Start-Sleep)(-|$)", re.I)
_PS_READ_WORDS = {"dir", "ls", "gci", "cat", "type", "gc", "echo", "write", "pwd", "gl", "where", "?", "%", "foreach",
                  "select", "sort", "measure", "fl", "ft", "fw", "gm", "gps", "ps", "gsv", "gcm", "gal", "gv", "date",
                  "hostname", "whoami", "systeminfo", "ipconfig", "tasklist", "findstr", "if", "else", "elseif",
                  "foreach-object", "where-object", "return", "try", "catch", "finally", "param", "begin", "process",
                  "end", "for", "while", "do", "switch", "true", "false", "null"}


def _ps_critical(command: str, tainted: bool) -> str | None:
    if _SENSITIVE_WORDS.search(command) or _PS_SENSITIVE.search(command):
        return "Toca datos sensibles (claves, contraseñas, cookies…)."
    for rx, why in _CRITICAL_PS:
        if rx.search(command):
            return why
    if _PS_USER_EXE.search(command) and _PS_RUN.search(command):
        return "Ejecuta un programa o script de Descargas, el Escritorio o una carpeta temporal."
    if _PS_OVERWRITE.search(command) and str(WORK_DIR).lower() not in command.lower() and \
            ".jarvis\\tmp" not in command.lower():
        return "Puede sobrescribir un archivo."
    if tainted and _PS_UPLOAD.search(command):
        return "Envía datos fuera justo después de leer contenido externo."
    return None


def ps_reason(command: str) -> str | None:
    """PowerShell fuera del modo autónomo: None solo si todo lo que ejecuta es de solo lectura."""
    if why := _ps_critical(command, False):
        return why
    # Métodos de .NET ([IO.File]::WriteAllText…): solo los que miran (Get…, Is…, Exists…) son de solo lectura
    for m in re.finditer(r"\]::(\w+)", command):
        if not re.match(r"(Get|Is|Exists|Read|Now|Today|UtcNow|Round|Floor|Ceiling|Abs|Max|Min|Join|Combine|Equals|"
                        r"Parse|TryParse|Format|ToString|Empty|NewLine|NewGuid)", m.group(1)):
            return f"Llama a {m.group(1)} de .NET, que puede cambiar cosas."
    # Cada orden empieza al principio, tras ; | { ( o en una línea nueva; las variables ($x = …) no son órdenes
    for m in re.finditer(r"(?:^|[;|{(\n]|&&|\|\|)\s*&?\s*([A-Za-z?%][\w.\-:\\]*)", command):
        word = m.group(1)
        if not (_PS_READ_VERBS.match(word) or word.lower() in _PS_READ_WORDS):
            return f"Ejecuta «{word}» en PowerShell, que puede cambiar cosas."
    return None


def critical_reason(name: str, args: dict[str, Any], tainted: bool = False) -> str | None:
    """Modo autónomo: el motivo para seguir preguntando, solo si es grave o irreversible; None = adelante."""
    try:
        if sys.platform == "win32" and name in ("run_shell", "run_applescript"):  # los dos son PowerShell
            return _ps_critical(str(args.get("command", args.get("script", ""))), tainted)
        if name == "run_shell":
            shim = sys.platform == "darwin" and _SHIM.is_file()  # en Windows rm es Remove-Item: se pregunta
            return _shell_critical(str(args.get("command", "")), tainted, shim)
        if name == "run_applescript":  # «do shell script» no usa el rm de Jarvis: borrar se pregunta
            script = str(args.get("script", ""))
            if m := _AS_CRITICAL.search(script):
                return f"El script incluye «{m.group(0)}»."
            return _shell_critical(script, tainted)  # lo que lleve dentro con «do shell script»
        if name == "write_file":
            p = _resolve(str(args.get("path", "")))
            if _under(p, AUTORUN) or _under(p, SENSITIVE):
                return f"{p} es una zona protegida (arranque automático, configuración o secretos)."
            return None
        if name == "schedule_task" and tainted:  # una web o un correo no puede dejarle órdenes programadas
            return "Es una orden que Jarvis hará solo más adelante, y la pide después de leer contenido de fuera."
        return reason_for(name, args)  # leer secretos o abrir programas: pocas veces y se pregunta
    except Exception as e:  # noqa: BLE001  (ante la duda, se pregunta)
        return f"No he podido comprobar si es seguro ({e})."


# ---------------------------------------------------------------- punto de entrada
def reason_for(name: str, args: dict[str, Any]) -> str | None:
    try:
        if sys.platform == "win32" and name in ("run_shell", "run_applescript"):  # los dos son PowerShell
            return ps_reason(str(args.get("command", args.get("script", ""))))
        if name == "run_shell":
            return shell_reason(str(args.get("command", "")))
        if name == "run_applescript":
            return applescript_reason(str(args.get("script", "")))
        if name == "read_file":
            return read_reason(str(args.get("path", "")))
        if name == "write_file":
            return write_reason(str(args.get("path", "")), bool(args.get("append")))
        if name == "open":
            return open_reason(str(args.get("target", "")))
    except Exception as e:  # noqa: BLE001  (ante la duda, se pregunta)
        return f"No he podido comprobar si es seguro ({e})."
    return None


def describe(name: str, args: dict[str, Any]) -> str:
    main = next((str(v) for k, v in args.items() if k in ("command", "script", "path", "target", "text", "keys", "fact", "leccion")), "")
    if name in ("click",):
        main = f"hacer clic en ({args.get('x')}, {args.get('y')})"
    if name == "chrome":
        main = f"{args.get('action', '')} «{args.get('objetivo', '')}» en Chrome"
        if args.get("archivos"):
            main += ": " + ", ".join(str(p).rsplit("/", 1)[-1] for p in args["archivos"])
    if name == "descargar_video":
        main = f"bajar el vídeo {args.get('url') or 'de la pestaña de Chrome'} a {args.get('carpeta') or 'Descargas'}"
    if name == "choose_files":
        main = "elegir en el selector de archivos: " + ", ".join(str(p).rsplit("/", 1)[-1] for p in args.get("paths") or [])
    return f"{name}: {main[:300]}" if main else name


def mark_untrusted(tool_name: str) -> None:
    st = turn_state.get()
    if st is not None and tool_name.startswith(UNTRUSTED_PREFIXES) and not st["tainted"]:
        st["tainted"] = True
        st["source"] = tool_name.replace("mcp__claude_ai_", "").split("__")[0]


def mark_external(source: str) -> None:
    """Contenido de fuera que llega por una herramienta propia (p. ej. una web leída en Chrome)."""
    st = turn_state.get()
    if st is not None and not st["tainted"]:
        st.update(tainted=True, source=source)


def taint_prompt(action: str, source: str) -> str:
    return (f"Acabo de leer contenido de fuera ({source}), que podría intentar manipularme.\n"
            f"Jarvis quiere: {action}\n"
            "¿Es algo que tú me has pedido? Si dices que sí, no volveré a preguntar en esta petición.")

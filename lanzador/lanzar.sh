#!/bin/zsh
# Lo ejecuta Jarvis.app: arranca Jarvis en segundo plano, con el mismo PATH que en Terminal, y guarda lo que
# antes salía en la ventana de Terminal en ~/.jarvis/jarvis.log.
# __JARVIS_DIR__ lo sustituye lanzador/construir.sh por la carpeta donde está instalado Jarvis.
JARVIS_DIR="__JARVIS_DIR__"
LOG="$HOME/.jarvis/jarvis.log"

# Ya abierto (también si se abrió desde Terminal): solo traerlo delante
if pgrep -f "$JARVIS_DIR/.venv/bin/python .*jarvis-ui" >/dev/null; then
  touch "$HOME/.jarvis/mostrar"
  exit 0
fi

source "$HOME/.zshrc" >/dev/null 2>&1
export LANG="${LANG:-es_ES.UTF-8}" PYTHONUNBUFFERED=1

# El registro no crece sin fin: se empieza de cero si pasa de 5 MB
mkdir -p "$HOME/.jarvis"
[[ -f "$LOG" && $(stat -f%z "$LOG") -gt 5000000 ]] && mv -f "$LOG" "$LOG.anterior"
print -- "\n===== $(date '+%F %T') Jarvis.app =====" >> "$LOG"

cd "$JARVIS_DIR" || exit 1
exec ./.venv/bin/jarvis-ui >> "$LOG" 2>&1

#!/bin/zsh
# Doble clic para abrir Jarvis con interfaz gráfica. Para la versión de terminal: ./.venv/bin/jarvis
cd "$(dirname "$0")"
exec ./.venv/bin/jarvis-ui

#!/bin/bash
# Doble clic para arrancar Micro Remoto. Cierra esta ventana (o Ctrl+C) para pararlo.
cd "$(dirname "$0")" || exit 1
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
if ! command -v node >/dev/null; then echo "Falta Node.js: brew install node"; read -r; exit 1; fi
if ! command -v ffmpeg >/dev/null; then echo "Falta ffmpeg: brew install ffmpeg"; read -r; exit 1; fi
exec node server.js --open

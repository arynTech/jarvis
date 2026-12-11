#!/bin/zsh
# Construye «Jarvis para Windows» portable desde un Mac:
#   construccion/dist/Jarvis-Windows.zip → una carpeta con Jarvis.exe que funciona en Windows 10/11 sin instalar nada
#   (lleva su propio Python, sus dependencias y el modelo de voz Whisper).
# También deja Jarvis.exe en la raíz del proyecto, para quien instale desde el código con Instalar.bat.
#
# Necesita uv (dependencias para Windows), MinGW (`brew install mingw-w64`, para Jarvis.exe) e internet.
# Ejecútalo con zsh (`zsh construccion/construir.sh`): con bash falla `${0:A:h}`.
# Solo el lanzador:  zsh construccion/construir.sh --exe
#
# Dentro no va ninguna clave ni ninguna cuenta: quien lo use elige su proveedor de IA y su voz en la ventana de
# configuración la primera vez que abre Jarvis.
set -euo pipefail

AQUI="${0:A:h}"
RAIZ="${AQUI:h}"
CACHE="$AQUI/build"
DIST="$AQUI/dist"
OUT="$DIST/Jarvis"
SITE="$OUT/runtime/Lib/site-packages"
ZIP="$DIST/Jarvis-Windows.zip"
PY=3.11.9   # la última 3.11 que publica el Python «embeddable» para Windows
PYZIP="$CACHE/python-$PY-embed-amd64.zip"
WHISPER="$HOME/.cache/huggingface/hub/models--Systran--faster-whisper-small"
UV="$(command -v uv || echo "$HOME/.local/bin/uv")"
PYMAC="$RAIZ/.venv/bin/python"  # para precompilar (con Python 3.11 los .pyc valen en Windows)
command -v x86_64-w64-mingw32-gcc >/dev/null || { echo "Falta MinGW: brew install mingw-w64"; exit 1; }

mkdir -p "$CACHE" "$DIST"

echo "▶ Jarvis.exe…"
printf '1 ICON "%s"\n1 24 "%s"\n' "$RAIZ/jarvis/ui/icon.ico" "$AQUI/jarvis.manifest" > "$CACHE/jarvis.rc"
x86_64-w64-mingw32-windres "$CACHE/jarvis.rc" -O coff -o "$CACHE/jarvis.res"
x86_64-w64-mingw32-gcc -municode -mwindows -O2 -s -static -Wall -o "$RAIZ/Jarvis.exe" "$AQUI/lanzador.c" "$CACHE/jarvis.res"
if [ "${1:-}" = "--exe" ]; then
  echo "✅ $RAIZ/Jarvis.exe"
  exit 0
fi

# Lo que no va nunca en un paquete: compilados, el icono del Mac y perfiles de Chrome sueltos (llevan cookies)
EXCLUDES=(--exclude '__pycache__' --exclude '*.pyc' --exclude '.DS_Store' --exclude 'ui/Jarvis.icns' --exclude 'prof/')

rm -rf "$OUT" "$ZIP"
mkdir -p "$OUT"

echo "▶ Python $PY para Windows…"
[ -f "$PYZIP" ] || curl -fsSL -o "$PYZIP" "https://www.python.org/ftp/python/$PY/python-$PY-embed-amd64.zip"
unzip -q "$PYZIP" -d "$OUT/runtime"
# Dónde busca este Python: lo suyo, sus paquetes y Jarvis (app\). «import site» lee los .pth (pywin32).
printf '%s\r\n' python311.zip . 'Lib\site-packages' '..\app' 'import site' > "$OUT/runtime/python311._pth"

echo "▶ Dependencias para Windows…"
"$UV" pip install --quiet --target "$SITE" --python-platform x86_64-pc-windows-msvc --python-version 3.11 \
  -r "$AQUI/requisitos-windows.txt"
rm -rf "$SITE/bin"  # lanzadores de consola con rutas del Mac: aquí no sirven

echo "▶ Jarvis…"
mkdir -p "$OUT/app"
rsync -a "${EXCLUDES[@]}" "$RAIZ/jarvis" "$OUT/app/"
cp "$RAIZ/.env.example" "$OUT/app/.env.example"
cp "$RAIZ/Jarvis.exe" "$OUT/Jarvis.exe"
cp "$RAIZ/LICENSE" "$RAIZ/README.md" "$OUT/"
mkdir -p "$OUT/herramientas"
cp "$RAIZ"/herramientas/* "$OUT/herramientas/"

echo "▶ Oído (Whisper small)…"
mkdir -p "$OUT/modelos/whisper-small"
if [ -d "$WHISPER/snapshots" ]; then
  cp -L "$(ls -d "$WHISPER"/snapshots/* | head -1)"/* "$OUT/modelos/whisper-small/"
else
  "$PYMAC" -c "import sys; from huggingface_hub import snapshot_download as d; d('Systran/faster-whisper-small', local_dir=sys.argv[1])" \
    "$OUT/modelos/whisper-small"
fi
[ -f "$OUT/modelos/whisper-small/model.bin" ] || { echo "Falta el modelo de Whisper"; exit 1; }

echo "▶ Precompilando (arranca antes la primera vez)…"
"$PYMAC" -m compileall -q -j0 --invalidation-mode checked-hash "$SITE" "$OUT/app" >/dev/null || true

echo "▶ Comprimiendo…"
(cd "$DIST" && zip -qrX "${ZIP:t}" "${OUT:t}")
echo
echo "✅ Listo: $ZIP ($(du -h "$ZIP" | cut -f1); descomprimido $(du -sh "$OUT" | cut -f1))"

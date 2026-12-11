#!/bin/zsh
# Instalador de Jarvis para macOS (Intel o Apple Silicon). Necesita internet.
set -e
cd "$(dirname "$0")"
echo "▶ Instalando Jarvis en $(pwd)"

# 1) uv (gestor de Python) si no está
if ! command -v uv >/dev/null 2>&1 && [ ! -x "$HOME/.local/bin/uv" ]; then
  echo "▶ Instalando uv…"
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi
export PATH="$HOME/.local/bin:$PATH"

# 2) Python 3.11 + entorno virtual + dependencias
echo "▶ Creando entorno Python 3.11 (uv descarga Python si hace falta)…"
[ -x .venv/bin/python ] || uv venv --python 3.11 .venv
echo "▶ Instalando dependencias (puede tardar unos minutos)…"
uv pip install --python .venv/bin/python -e .

# 3) Configuración: .env.example → .env (si ya tienes .env, no se toca). Todo es opcional: el cerebro y la voz
#    se eligen en la ventana de configuración la primera vez que se abre Jarvis.
if [ ! -f .env ]; then
  cp .env.example .env
  chmod 600 .env
fi

# 4) Voces locales, solo si las eliges en .env (JARVIS_TTS=kokoro o piper)
V="$HOME/.jarvis/voces"; mkdir -p "$V"
if grep -qE '^JARVIS_TTS=(kokoro|piper)' .env; then
  K=https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0
  P=https://huggingface.co/rhasspy/piper-voices/resolve/main/es/es_ES/davefx/medium/es_ES-davefx-medium
  [ -f "$V/kokoro-v1.0.int8.onnx" ] || { echo "▶ Descargando la voz Kokoro…"; curl -fL# -o "$V/kokoro-v1.0.int8.onnx" "$K/kokoro-v1.0.int8.onnx"; }
  [ -f "$V/voices-v1.0.bin" ] || curl -fL# -o "$V/voices-v1.0.bin" "$K/voices-v1.0.bin"
  [ -f "$V/es_ES-davefx-medium.onnx" ] || { echo "▶ Descargando la voz Piper…"; curl -fL# -o "$V/es_ES-davefx-medium.onnx" "$P.onnx"; curl -fsL -o "$V/es_ES-davefx-medium.onnx.json" "$P.onnx.json"; }
fi

# 5) Lo que se compila en este Mac (necesita las herramientas de Xcode: xcode-select --install)
if command -v swiftc >/dev/null 2>&1; then
  echo "▶ Compilando el oído rápido (reconocimiento de voz de Apple)…"
  zsh oido/construir.sh >/dev/null || echo "⚠ No se pudo compilar el oído rápido; Jarvis usará Whisper."
  echo "▶ Creando Jarvis.app en el Escritorio (abre Jarvis sin Terminal)…"
  zsh lanzador/construir.sh >/dev/null || echo "⚠ No se pudo crear Jarvis.app; usa Jarvis.command."
else
  echo "⚠ Faltan las herramientas de Xcode (xcode-select --install): sin oído rápido ni Jarvis.app."
  echo "  Jarvis funciona igual con Jarvis.command."
fi

# 6) Quitar la cuarentena de macOS a los lanzadores (si vinieron por AirDrop/descarga)
xattr -dr com.apple.quarantine . 2>/dev/null || true
chmod +x Jarvis.command Instalar.command 2>/dev/null || true

echo
echo "✅ Listo. Abre Jarvis con Jarvis.app (en el Escritorio) o con doble clic en Jarvis.command."
echo "   La primera vez te preguntará qué modelo de IA quieres usar (con tu clave de API o tu cuenta) y con qué voz."
echo "   También descargará el modelo de voz Whisper y macOS pedirá permisos de micrófono, grabación de pantalla,"
echo "   accesibilidad y automatización: acéptalos."

#!/bin/zsh
# Construye Jarvis.app (lanzador sin Terminal) en el sitio indicado (por defecto, el Escritorio).
# Ojo: cada vez que se reconstruye, macOS puede volver a pedir los permisos (va firmada «ad hoc»).
set -e
cd "$(dirname "$0")"
APP="${1:-$HOME/Desktop/Jarvis.app}"
TMP="$(mktemp -d)/Jarvis.app"
mkdir -p "$TMP/Contents/MacOS" "$TMP/Contents/Resources"
swiftc -O -o "$TMP/Contents/MacOS/Jarvis" Jarvis.swift
# La app recuerda dónde está instalado Jarvis (esta carpeta): si la mueves, vuelve a pasar este script
RAIZ="$(cd .. && pwd)"
sed "s|__JARVIS_DIR__|$RAIZ|" lanzar.sh > "$TMP/Contents/Resources/lanzar.sh"
cp ../jarvis/ui/Jarvis.icns "$TMP/Contents/Resources/AppIcon.icns"
cat > "$TMP/Contents/Info.plist" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Jarvis</string>
  <key>CFBundleDisplayName</key><string>Jarvis</string>
  <key>CFBundleIdentifier</key><string>com.jarvis.lanzador</string>
  <key>CFBundleExecutable</key><string>Jarvis</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>2.0</string>
  <key>LSUIElement</key><true/>
  <key>NSMicrophoneUsageDescription</key><string>Jarvis te escucha cuando le hablas.</string>
  <key>NSAppleEventsUsageDescription</key><string>Jarvis maneja tus apps cuando se lo pides.</string>
  <key>NSCalendarsUsageDescription</key><string>Jarvis consulta y crea eventos cuando se lo pides.</string>
  <key>NSRemindersUsageDescription</key><string>Jarvis crea recordatorios cuando se lo pides.</string>
</dict>
</plist>
EOF
codesign --force --sign - --identifier com.jarvis.lanzador "$TMP"
rm -rf "$APP"; mv "$TMP" "$APP"
echo "✅ $APP"

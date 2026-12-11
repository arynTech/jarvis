#!/bin/zsh
# Construye JarvisOido.app (el oído rápido: reconocimiento de voz de Apple) junto a este script.
# Ojo: va firmada «ad hoc», así que cada vez que se reconstruye macOS vuelve a pedir su permiso.
set -e
cd "$(dirname "$0")"
APP="${1:-$PWD/JarvisOido.app}"
TMP="$(mktemp -d)/JarvisOido.app"
mkdir -p "$TMP/Contents/MacOS"
swiftc -O -swift-version 5 -o "$TMP/Contents/MacOS/JarvisOido" Oido.swift
cat > "$TMP/Contents/Info.plist" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Jarvis Oído</string>
  <key>CFBundleDisplayName</key><string>Jarvis Oído</string>
  <key>CFBundleIdentifier</key><string>com.jarvis.oido</string>
  <key>CFBundleExecutable</key><string>JarvisOido</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>LSUIElement</key><true/>
  <key>NSSpeechRecognitionUsageDescription</key><string>Jarvis entiende al momento órdenes cortas como «abre WhatsApp», en tu Mac y sin enviar el audio a ningún sitio.</string>
</dict>
</plist>
EOF
codesign --force --sign - --identifier com.jarvis.oido "$TMP"
rm -rf "$APP"; mv "$TMP" "$APP"
echo "✅ $APP"

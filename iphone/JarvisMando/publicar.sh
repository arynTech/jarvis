#!/bin/bash
# Sube la app del iPhone a TestFlight con TU cuenta de desarrollador de Apple, sin cable ni certificados a mano:
# Xcode gestiona la firma con una clave de la API de App Store Connect y sube el build él mismo.
#
# Antes: pon tu identificador (bundle id) propio en el proyecto de Xcode (el de ejemplo es com.example.jarvismando)
# y define estas variables (por ejemplo en tu ~/.zshrc; nunca en el repositorio):
#   APPLE_TEAM_ID   tu Team ID (developer.apple.com › Membership)
#   ASC_KEY_ID      el Key ID de tu clave de App Store Connect (Users and Access › Integrations)
#   ASC_ISSUER_ID   el Issuer ID de esa misma página
#   ASC_KEY_PATH    (opcional) ruta del .p8; por defecto ~/.appstoreconnect/private_keys/AuthKey_<KEY_ID>.p8
#
# Uso: ./publicar.sh BUILD [-n]   (-n = exporta el .ipa pero no lo sube)
set -euo pipefail
cd "$(dirname "$0")"
B=${1:?número de build}; SUBIR=1; [[ "${2:-}" == "-n" ]] && SUBIR=0
TEAM=${APPLE_TEAM_ID:?define APPLE_TEAM_ID (tu Team ID de Apple)}
KEY_ID=${ASC_KEY_ID:?define ASC_KEY_ID (el Key ID de tu clave de App Store Connect)}
ISSUER=${ASC_ISSUER_ID:?define ASC_ISSUER_ID (el Issuer ID de App Store Connect)}
KEY=${ASC_KEY_PATH:-$HOME/.appstoreconnect/private_keys/AuthKey_$KEY_ID.p8}
OUT=build/AppStore; ARCH="$OUT/Jarvis-b$B.xcarchive"; mkdir -p "$OUT"
[ -f "$KEY" ] || { echo "Falta la clave $KEY"; exit 1; }
AUTH=(-allowProvisioningUpdates -authenticationKeyPath "$KEY" -authenticationKeyID "$KEY_ID" -authenticationKeyIssuerID "$ISSUER")

echo "1/3 Archivando build $B"
xcodebuild archive -project JarvisMando.xcodeproj -scheme JarvisMando -configuration Release \
  -destination 'generic/platform=iOS' -archivePath "$ARCH" "${AUTH[@]}" \
  CURRENT_PROJECT_VERSION=$B DEVELOPMENT_TEAM=$TEAM CODE_SIGN_STYLE=Automatic \
  > "$OUT/archive-b$B.log" 2>&1 || { grep -E "error:|rror " "$OUT/archive-b$B.log" | sort -u | head -20; exit 1; }

echo "2/3 Opciones de exportación"
DEST=upload; (( SUBIR )) || DEST=export
cat > "$OUT/ExportOptions-b$B.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>method</key><string>app-store-connect</string>
  <key>destination</key><string>$DEST</string>
  <key>teamID</key><string>$TEAM</string>
  <key>signingStyle</key><string>automatic</string>
  <key>uploadSymbols</key><true/>
  <key>manageAppVersionAndBuildNumber</key><false/>
  <key>testFlightInternalTestingOnly</key><true/>
</dict></plist>
PLIST

echo "3/3 $( (( SUBIR )) && echo 'Exportando y subiendo a App Store Connect' || echo 'Exportando .ipa (sin subir)')"
xcodebuild -exportArchive -archivePath "$ARCH" -exportPath "$OUT/export-b$B" \
  -exportOptionsPlist "$OUT/ExportOptions-b$B.plist" "${AUTH[@]}" > "$OUT/export-b$B.log" 2>&1 \
  || { grep -E "error|rror:" "$OUT/export-b$B.log" | sort -u | head -20; exit 1; }
tail -4 "$OUT/export-b$B.log"

#!/bin/zsh
# Prueba en el Mac la búsqueda de sitios de la app del iPhone (iphone/…/Estado/BuscarSitio.swift) con los mapas de
# Apple de verdad: nombre + dirección → coordenadas, o nil si no son fiables (entonces Waze busca el texto).
# Uso: zsh pruebas/probar_buscar_sitio.sh
set -e
cd "$(dirname "$0")/.."
T=$(mktemp -d)
swiftc -parse-as-library -o "$T/sitio" iphone/JarvisMando/JarvisMando/Estado/BuscarSitio.swift pruebas/probar_buscar_sitio.swift
"$T/sitio"
rm -rf "$T"

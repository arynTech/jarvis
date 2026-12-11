# Abre Jarvis (la ventana de siempre) desde esta consola, con todo lo que escribe a la vista en vez de en
# jarvis-log.txt. Hace lo mismo que Jarvis.exe (lanzador.c): mismas variables, el Whisper que trae la carpeta y, si
# Jarvis sale con 75 (tras guardar la configuración), lo vuelve a abrir.
#   powershell -ExecutionPolicy Bypass -File herramientas\consola.ps1
#   powershell -ExecutionPolicy Bypass -File herramientas\consola.ps1 -Inspeccionar   (DevTools de la ventana)
param([switch]$Inspeccionar)
$raiz = Split-Path -Parent $PSScriptRoot
# Dos formas de tener Jarvis: el portable (runtime\, de Jarvis-Windows.zip) o la carpeta del código (.venv\, Instalar.bat)
$py = Join-Path $raiz 'runtime\python.exe'
$sitio = Join-Path $raiz 'runtime\Lib\site-packages'
if (-not (Test-Path $py)) { $py = Join-Path $raiz '.venv\Scripts\python.exe'; $sitio = Join-Path $raiz '.venv\Lib\site-packages' }
if (-not (Test-Path $py)) { Write-Error 'No encuentro el Python de Jarvis: ni runtime\ ni .venv\ (ejecuta Instalar.bat).'; exit 1 }
& (Join-Path $PSScriptRoot 'reiniciar.ps1') -Cerrar | Out-Null  # nunca dos Jarvis a la vez
$env:PYTHONUTF8 = '1'; $env:PYTHONIOENCODING = 'utf-8'; $env:PYTHONUNBUFFERED = '1'; $env:PYTHONNOUSERSITE = '1'
$modelo = Join-Path $raiz 'modelos\whisper-small'
if (Test-Path $modelo) { $env:JARVIS_WHISPER = $modelo }  # sin esto, el .env dice «small» y lo descargaría
Set-Location $raiz
$argv = @('-m', 'jarvis.ui_app')
if ($Inspeccionar) { $argv += '--debug' }
do {
  & $py @argv
  $code = $LASTEXITCODE
} while ($code -eq 75)
exit $code

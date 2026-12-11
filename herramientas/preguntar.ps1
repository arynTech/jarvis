# Una orden a Jarvis por escrito, sin ventana y sin voz: piensa con el proveedor de IA configurado y usa sus
# herramientas de verdad (Chrome, PowerShell…).
#   powershell -ExecutionPolicy Bypass -File herramientas\preguntar.ps1 "abre la calculadora"
# Es jarvis.main en modo «una pregunta y salir». Si una herramienta pide permiso, lo pregunta aquí (s/n).
param([Parameter(Mandatory = $true, ValueFromRemainingArguments = $true)][string[]]$Orden)
$raiz = Split-Path -Parent $PSScriptRoot
# Dos formas de tener Jarvis: el portable (runtime\, de Jarvis-Windows.zip) o la carpeta del código (.venv\, Instalar.bat)
$py = Join-Path $raiz 'runtime\python.exe'
$sitio = Join-Path $raiz 'runtime\Lib\site-packages'
if (-not (Test-Path $py)) { $py = Join-Path $raiz '.venv\Scripts\python.exe'; $sitio = Join-Path $raiz '.venv\Lib\site-packages' }
if (-not (Test-Path $py)) { Write-Error 'No encuentro el Python de Jarvis: ni runtime\ ni .venv\ (ejecuta Instalar.bat).'; exit 1 }
$env:PYTHONUTF8 = '1'; $env:PYTHONIOENCODING = 'utf-8'; $env:PYTHONUNBUFFERED = '1'; $env:PYTHONNOUSERSITE = '1'
$modelo = Join-Path $raiz 'modelos\whisper-small'
if (Test-Path $modelo) { $env:JARVIS_WHISPER = $modelo }  # sin esto, el .env dice «small» y lo descargaría
Set-Location $raiz
& $py -m jarvis.main --sin-voz ($Orden -join ' ')
exit $LASTEXITCODE

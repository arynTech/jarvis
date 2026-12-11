# Abre Jarvis oculto, sin consola, igual que Jarvis.exe (construccion\lanzador.c), para el arranque con Windows.
# Lo lanza herramientas\arrancar.vbs: desde el acceso directo del Escritorio (si no hay Jarvis.exe) o desde una
# tarea programada al iniciar sesion.
#   - Una sola copia: si Jarvis ya esta abierto, no hace nada.
#   - Mismas variables que lanzador.c y el registro en %USERPROFILE%\.jarvis\jarvis-log.txt.
#   - Si Python sale con 75 (tras guardar la configuracion), lo vuelve a abrir.
$raiz = Split-Path -Parent $PSScriptRoot
$py = Join-Path $raiz 'runtime\python.exe'
if (-not (Test-Path $py)) { $py = Join-Path $raiz '.venv\Scripts\python.exe' }
if (-not (Test-Path $py)) { exit 1 }

$ya = Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" |
  Where-Object { $_.CommandLine -match '-m jarvis\.(ui_app|main)' }
if ($ya) { exit 0 }

$datos = Join-Path $env:USERPROFILE '.jarvis'
New-Item -ItemType Directory -Force $datos | Out-Null
$log = Join-Path $datos 'jarvis-log.txt'

$env:PYTHONUTF8 = '1'; $env:PYTHONIOENCODING = 'utf-8'; $env:PYTHONUNBUFFERED = '1'; $env:PYTHONNOUSERSITE = '1'
$modelo = Join-Path $raiz 'modelos\whisper-small'
if (Test-Path $modelo) { $env:JARVIS_WHISPER = $modelo }
Set-Location $raiz

$vuelta = 0
do {
  $redir = if ($vuelta -eq 0) { '>' } else { '>>' }
  & cmd.exe /d /c "`"$py`" -m jarvis.ui_app $redir `"$log`" 2>&1"
  $code = $LASTEXITCODE
  $vuelta++
} while ($code -eq 75)
exit $code

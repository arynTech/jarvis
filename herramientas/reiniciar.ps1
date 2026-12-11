# Cierra Jarvis (si está abierto) y lo vuelve a abrir con Jarvis.exe, para probar los cambios del código.
#   powershell -ExecutionPolicy Bypass -File herramientas\reiniciar.ps1           cerrar y abrir
#   powershell -ExecutionPolicy Bypass -File herramientas\reiniciar.ps1 -Cerrar   solo cerrar
# Solo toca los procesos de Jarvis (nunca otro Python ni otro Claude Code que tengas abierto). El Chrome de Jarvis se
# queda abierto: es aparte y Jarvis lo reutiliza.
param([switch]$Cerrar)
$raiz = Split-Path -Parent $PSScriptRoot
# Dos formas de tener Jarvis: el portable (runtime\, de Jarvis-Windows.zip) o la carpeta del código (.venv\, Instalar.bat)
$py = Join-Path $raiz 'runtime\python.exe'
$sitio = Join-Path $raiz 'runtime\Lib\site-packages'
if (-not (Test-Path $py)) { $py = Join-Path $raiz '.venv\Scripts\python.exe'; $sitio = Join-Path $raiz '.venv\Lib\site-packages' }
if (-not (Test-Path $py)) { Write-Error 'No encuentro el Python de Jarvis: ni runtime\ ni .venv\ (ejecuta Instalar.bat).'; exit 1 }
$exe = Join-Path $raiz 'Jarvis.exe'
$claude = Join-Path $sitio 'claude_agent_sdk\_bundled\claude.exe'

# Primero Jarvis.exe: si muriera antes su Python, enseñaría «Jarvis se ha cerrado por un error»
Get-Process Jarvis -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe } | Stop-Process -Force
# El Python de Jarvis: el de runtime\ o el de .venv\ (que en Windows lanza por debajo el Python base de uv, con la
# misma orden). Por eso se reconoce por la orden «-m jarvis.ui_app / jarvis.main», no por la ruta.
Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" |
  Where-Object { $_.CommandLine -match '-m jarvis\.(ui_app|main)' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Get-CimInstance Win32_Process -Filter "Name='claude.exe'" |
  Where-Object { $_.ExecutablePath -eq $claude } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Milliseconds 500
if ($Cerrar) { Write-Output 'Jarvis cerrado.'; exit 0 }
if (Test-Path $exe) { Start-Process $exe -WorkingDirectory $raiz }
else { Start-Process wscript.exe -ArgumentList "`"$PSScriptRoot\arrancar.vbs`"" -WorkingDirectory $raiz }
Write-Output "Jarvis abierto. Registro: $env:USERPROFILE\.jarvis\jarvis-log.txt"

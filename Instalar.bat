@echo off
rem Instala Jarvis desde su codigo en Windows 10/11.
rem Crea .venv con Python 3.11 (uv lo descarga), instala las dependencias, baja el oido (Whisper small) y deja un
rem acceso directo "Jarvis" en el Escritorio. Se puede volver a pasar cuando cambie pyproject.toml.
setlocal
cd /d "%~dp0"
echo ^> Instalando Jarvis en %cd%
echo.

set "PATH=%USERPROFILE%\.local\bin;%PATH%"
where uv >nul 2>nul
if errorlevel 1 (
  echo ^> Instalando uv, el gestor de Python...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
  if errorlevel 1 goto :error
)

echo ^> Python 3.11 y dependencias (la primera vez tarda unos minutos)...
if not exist ".venv\Scripts\python.exe" (
  uv venv --python 3.11 .venv
  if errorlevel 1 goto :error
)
uv pip install --python .venv\Scripts\python.exe -e .
if errorlevel 1 goto :error

rem Todo es opcional: el cerebro y la voz se eligen en la ventana de configuracion al abrir Jarvis
if not exist ".env" copy /y ".env.example" ".env" >nul

echo ^> Oido de Jarvis (Whisper small, unos 480 MB la primera vez)...
.venv\Scripts\python.exe -c "from faster_whisper import WhisperModel; WhisperModel('small', device='cpu', compute_type='int8')"
if errorlevel 1 echo AVISO: no he podido bajar Whisper ahora; lo bajara Jarvis la primera vez que se abra.

echo ^> Acceso directo en el Escritorio...
rem Con Jarvis.exe (construccion\construir.sh lo compila) o, si no esta, con el lanzador sin consola de herramientas\
if exist "Jarvis.exe" (
  powershell -NoProfile -ExecutionPolicy Bypass -Command "$d = [Environment]::GetFolderPath('Desktop'); $s = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d 'Jarvis.lnk')); $s.TargetPath = '%cd%\Jarvis.exe'; $s.WorkingDirectory = '%cd%'; $s.IconLocation = '%cd%\Jarvis.exe,0'; $s.Save()"
) else (
  powershell -NoProfile -ExecutionPolicy Bypass -Command "$d = [Environment]::GetFolderPath('Desktop'); $s = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d 'Jarvis.lnk')); $s.TargetPath = (Join-Path $env:WINDIR 'System32\wscript.exe'); $s.Arguments = '\"%cd%\herramientas\arrancar.vbs\"'; $s.WorkingDirectory = '%cd%'; $s.IconLocation = '%cd%\jarvis\ui\icon.ico,0'; $s.Save()"
)

rem La ventana de Jarvis es WebView2: Windows 11 lo trae; en Windows 10 a veces falta
set "WV2={F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
reg query "HKLM\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\%WV2%" /v pv >nul 2>nul
if errorlevel 1 reg query "HKCU\Software\Microsoft\EdgeUpdate\Clients\%WV2%" /v pv >nul 2>nul
if errorlevel 1 (
  echo.
  echo AVISO: falta "WebView2 Runtime" de Microsoft y sin el la ventana de Jarvis sale en blanco. Instalalo desde
  echo https://developer.microsoft.com/microsoft-edge/webview2/
)

echo.
echo Listo. Abre Jarvis con el acceso directo del Escritorio.
echo La primera vez te preguntara que modelo de IA quieres usar (con tu clave de API o tu cuenta) y con que voz.
echo Para verlo con el registro en pantalla: Jarvis.bat
pause
exit /b 0

:error
echo.
echo Ha fallado la instalacion. Copia el texto de esta ventana para pedir ayuda.
pause
exit /b 1

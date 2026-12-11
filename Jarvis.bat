@echo off
rem Abre Jarvis con todo lo que escribe a la vista (para probar y programar). Para usarlo, mejor el acceso directo del Escritorio.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File herramientas\consola.ps1 %*
if errorlevel 1 pause

' Abre Jarvis sin ninguna ventana: lanza arrancar.ps1 con la consola oculta.
' Lo usa el acceso directo del Escritorio (si no hay Jarvis.exe) o una tarea programada al iniciar sesion.
Set fso = CreateObject("Scripting.FileSystemObject")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
Set sh = CreateObject("WScript.Shell")
sh.Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & dir & "\arrancar.ps1""", 0, False

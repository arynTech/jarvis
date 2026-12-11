/* Jarvis.exe: abre Jarvis en Windows sin ninguna ventana negra.
 *
 * Arranca el Python que va al lado (runtime\python.exe en el portable, .venv\Scripts\python.exe en la carpeta del
 * código instalada con Instalar.bat) con `-m jarvis.ui_app` y una consola oculta
 * (CREATE_NO_WINDOW): así tampoco se ven las consolas de sus hijos (Claude Code, PowerShell).
 * Lo que escribe Jarvis va a %USERPROFILE%\.jarvis\jarvis-log.txt.
 * - Si Python sale con 75 (tras guardar la configuración, o al recargar el código), lo vuelve a abrir.
 * - Si sale con error, lo dice en un aviso y ofrece abrir el registro.
 * - Una sola copia a la vez: si Jarvis ya está abierto, trae su ventana delante.
 *
 * Se compila en el Mac con MinGW (construir.sh).
 */
#include <windows.h>
#include <shellapi.h>
#include <wchar.h>

#define REINICIAR 75
#define LARGO 1024

static void ruta(wchar_t *dst, const wchar_t *base, const wchar_t *resto) {
    swprintf(dst, LARGO, L"%ls\\%ls", base, resto);
}

static int existe(const wchar_t *p) { return GetFileAttributesW(p) != INVALID_FILE_ATTRIBUTES; }

int WINAPI wWinMain(HINSTANCE inst, HINSTANCE prev, PWSTR args, int show) {
    (void)inst; (void)prev; (void)args; (void)show;
    CreateMutexW(NULL, TRUE, L"Local\\JarvisUnaSolaVez");
    if (GetLastError() == ERROR_ALREADY_EXISTS) {
        HWND w = FindWindowW(NULL, L"Jarvis");
        if (w) {
            ShowWindow(w, SW_RESTORE);
            SetForegroundWindow(w);
        }
        return 0;
    }

    wchar_t dir[LARGO], py[LARGO], datos[LARGO], log[LARGO], modelo[LARGO], orden[LARGO], home[LARGO];
    GetModuleFileNameW(NULL, dir, LARGO);
    *wcsrchr(dir, L'\\') = 0;
    ruta(py, dir, L"runtime\\python.exe");            // el Jarvis portable (Jarvis-Windows.zip)
    if (!existe(py)) ruta(py, dir, L".venv\\Scripts\\python.exe");  // el del código (Instalar.bat)
    if (!existe(py)) {
        MessageBoxW(NULL, L"No encuentro el Python de Jarvis junto a Jarvis.exe.\n\n"
                    L"Si es el zip de Jarvis, descomprímelo entero y abre Jarvis.exe desde dentro de su carpeta.\n"
                    L"Si es la carpeta del código, ejecuta antes Instalar.bat.",
                    L"Jarvis", MB_OK | MB_ICONWARNING);
        return 1;
    }
    if (!GetEnvironmentVariableW(L"USERPROFILE", home, LARGO)) wcscpy(home, dir);
    ruta(datos, home, L".jarvis");
    CreateDirectoryW(datos, NULL);
    ruta(log, datos, L"jarvis-log.txt");

    SetEnvironmentVariableW(L"PYTHONUTF8", L"1");         // tildes y emojis en el registro sin errores
    SetEnvironmentVariableW(L"PYTHONIOENCODING", L"utf-8");
    SetEnvironmentVariableW(L"PYTHONUNBUFFERED", L"1");   // el registro al momento, aunque se cierre de golpe
    SetEnvironmentVariableW(L"PYTHONNOUSERSITE", L"1");   // solo el Python de la carpeta, nunca otro del PC
    ruta(modelo, dir, L"modelos\\whisper-small");         // el oído va incluido: nada que descargar
    if (existe(modelo)) SetEnvironmentVariableW(L"JARVIS_WHISPER", modelo);

    for (int vuelta = 0;; vuelta++) {
        SECURITY_ATTRIBUTES sa = {sizeof sa, NULL, TRUE};
        HANDLE out = vuelta == 0
            ? CreateFileW(log, GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, &sa, CREATE_ALWAYS, 0, NULL)
            : CreateFileW(log, FILE_APPEND_DATA, FILE_SHARE_READ | FILE_SHARE_WRITE, &sa, OPEN_ALWAYS, 0, NULL);
        STARTUPINFOW si = {0};
        si.cb = sizeof si;
        if (out != INVALID_HANDLE_VALUE) {
            si.dwFlags = STARTF_USESTDHANDLES;
            si.hStdOutput = si.hStdError = out;
        }
        PROCESS_INFORMATION pi;
        swprintf(orden, LARGO, L"\"%ls\" -m jarvis.ui_app", py);
        BOOL ok = CreateProcessW(py, orden, NULL, NULL, TRUE, CREATE_NO_WINDOW, NULL, dir, &si, &pi);
        if (out != INVALID_HANDLE_VALUE) CloseHandle(out);
        if (!ok) {
            MessageBoxW(NULL, L"Windows no me deja arrancar Jarvis. Si un antivirus lo ha bloqueado, "
                        L"permítelo y vuelve a abrir Jarvis.exe.", L"Jarvis", MB_OK | MB_ICONWARNING);
            return 1;
        }
        WaitForSingleObject(pi.hProcess, INFINITE);
        DWORD code = 1;
        GetExitCodeProcess(pi.hProcess, &code);
        CloseHandle(pi.hProcess);
        CloseHandle(pi.hThread);
        if (code == REINICIAR) continue;
        if (code != 0) {
            wchar_t msg[2 * LARGO];
            swprintf(msg, 2 * LARGO, L"Jarvis se ha cerrado por un error.\n\nEl detalle está en:\n%ls\n\n"
                     L"¿Lo abro?", log);
            if (MessageBoxW(NULL, msg, L"Jarvis", MB_YESNO | MB_ICONWARNING) == IDYES)
                ShellExecuteW(NULL, L"open", L"notepad.exe", log, NULL, SW_SHOWNORMAL);
        }
        return (int)code;
    }
}

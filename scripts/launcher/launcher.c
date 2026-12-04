/* "ICC Profiler.exe": starts the portable ICC Profiler as a desktop app.
 *
 * Sets up the bundled Python and ArgyllCMS next to this exe, then runs
 *   runtime\windows\python\pythonw.exe -m icc_profiler.desktop [args]
 * without a console window and exits. Built by scripts/build_portable.py
 * with MinGW-w64:
 *   x86_64-w64-mingw32-windres launcher.rc -O coff -o launcher.res
 *   x86_64-w64-mingw32-gcc -O2 -municode -mwindows -o "ICC Profiler.exe" launcher.c launcher.res
 */
#include <windows.h>
#include <wchar.h>

#define BIG 32768

static void fail(const wchar_t *msg) {
    MessageBoxW(NULL, msg, L"ICC Profiler", MB_ICONERROR | MB_OK);
}

int WINAPI wWinMain(HINSTANCE inst, HINSTANCE prev, PWSTR args, int show) {
    static wchar_t home[MAX_PATH], python[MAX_PATH + 64], path[BIG], value[BIG], cmd[BIG], msg[1024];
    (void)inst; (void)prev; (void)show;

    DWORD n = GetModuleFileNameW(NULL, home, MAX_PATH);
    if (n == 0 || n >= MAX_PATH) { fail(L"Cannot find the program folder (path too long?)."); return 1; }
    wchar_t *slash = wcsrchr(home, L'\\');
    if (slash) slash[1] = L'\0';

    _snwprintf(python, MAX_PATH + 64, L"%lsruntime\\windows\\python\\pythonw.exe", home);
    if (GetFileAttributesW(python) == INVALID_FILE_ATTRIBUTES) {
        _snwprintf(msg, 1024, L"The Windows runtime is missing:\n%ls\n\nCopy the complete ICC_Profiler_Portable folder.", python);
        fail(msg);
        return 1;
    }

    DWORD len = GetEnvironmentVariableW(L"PATH", value, BIG);
    if (len >= BIG) len = 0;
    value[len] = L'\0';
    _snwprintf(path, BIG, L"%lsruntime\\windows\\argyll\\bin;%ls", home, value);
    SetEnvironmentVariableW(L"PATH", path);
    if (GetEnvironmentVariableW(L"ICC_PROFILER_JOBS_ROOT", value, BIG) == 0) {
        _snwprintf(value, BIG, L"%lsjobs", home);
        SetEnvironmentVariableW(L"ICC_PROFILER_JOBS_ROOT", value);
    }

    _snwprintf(cmd, BIG, L"\"%ls\" -m icc_profiler.desktop %ls", python, args ? args : L"");

    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    ZeroMemory(&si, sizeof si);
    si.cb = sizeof si;
    ZeroMemory(&pi, sizeof pi);
    if (!CreateProcessW(python, cmd, NULL, NULL, FALSE, CREATE_NO_WINDOW, NULL, home, &si, &pi)) {
        _snwprintf(msg, 1024, L"Could not start %ls (error %lu).", python, GetLastError());
        fail(msg);
        return 1;
    }
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return 0;
}

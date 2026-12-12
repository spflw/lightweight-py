/* Fixture only: same Job-contained pseudoconsole, never repairs stdio. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <wchar.h>

static int live_console_input(void)
{
    DWORD mode;
    HANDLE h = CreateFileW(L"CONIN$", GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE,
                          NULL, OPEN_EXISTING, 0, NULL);
    if (h == INVALID_HANDLE_VALUE)
        return 0;
    int live = GetConsoleMode(h, &mode) != 0;
    CloseHandle(h);
    return live;
}

int main(void)
{
    static const wchar_t ready[] = L"freehand-conpty-native-probe-ready\r\n";
    static const wchar_t token[] = L"FHCONPTY42";
    HANDLE in = GetStdHandle(STD_INPUT_HANDLE);
    HANDLE out = GetStdHandle(STD_OUTPUT_HANDLE);
    CONSOLE_SCREEN_BUFFER_INFO screen;
    DWORD pids[16] = {0};
    DWORD mode, transferred;
    DWORD count = GetConsoleProcessList(pids, (DWORD)ARRAYSIZE(pids));
    int self_attached = 0;
    for (DWORD i = 0; i < count && i < ARRAYSIZE(pids); ++i)
        if (pids[i] == GetCurrentProcessId())
            self_attached = 1;
    if (!GetConsoleCP() || !self_attached)
        return 120;

    int kind = -1;
    if (in == NULL)
        kind = 0;
    else if (in == INVALID_HANDLE_VALUE)
        kind = 1;
    else if (!GetConsoleMode(in, &mode)) {
        DWORD why = GetLastError();
        DWORD type = GetFileType(in);
        kind = type == FILE_TYPE_PIPE ? 2 : why == ERROR_ACCESS_DENIED ? 3 : 4;
    }
    if (kind >= 0)
        return 121 + 2 * kind + (live_console_input() ? 0 : 1);
    if (!out || out == INVALID_HANDLE_VALUE || !GetConsoleMode(out, &mode))
        return 131;
    if (!GetConsoleScreenBufferInfo(out, &screen)
            || screen.srWindow.Right - screen.srWindow.Left + 1 != 105
            || screen.srWindow.Bottom - screen.srWindow.Top + 1 != 30)
        return 132;
    if (!WriteConsoleW(out, ready, (DWORD)ARRAYSIZE(ready) - 1, &transferred, NULL)
            || transferred != ARRAYSIZE(ready) - 1)
        return 133;

    wchar_t input[32] = {0};
    DWORD used = 0;
    while (used < ARRAYSIZE(token) - 1) {
        if (!ReadConsoleW(in, input + used, (DWORD)ARRAYSIZE(input) - used - 1,
                          &transferred, NULL) || !transferred)
            return 134;
        used += transferred;
    }
    return wcsncmp(input, token, ARRAYSIZE(token) - 1) == 0 ? 0 : 135;
}

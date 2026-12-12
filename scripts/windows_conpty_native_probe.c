/* Fixture only. On the observed inherited PIPE, prove and pass the actual attached console. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <wchar.h>

#define FIXTURE_REOPENED 144
#define FIXTURE_CONTEXT 145
#define FIXTURE_HANDLES 146
#define FIXTURE_ARGUMENT 147
#define FIXTURE_ATTRIBUTES 148
#define FIXTURE_SPAWN 149
#define FIXTURE_JOB 150
#define FIXTURE_RESUME 151
#define FIXTURE_WAIT 152

static const wchar_t bridge_switch[] = L"--bridge-stdio";

static HANDLE open_console(const wchar_t *device, BOOL inherit)
{
    SECURITY_ATTRIBUTES security = { (DWORD)sizeof(security), NULL, inherit };
    return CreateFileW(device, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE,
                       &security, OPEN_EXISTING, 0, NULL);
}

static int is_console(HANDLE h)
{
    DWORD mode;
    return h && h != INVALID_HANDLE_VALUE && GetConsoleMode(h, &mode);
}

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

static int attached(void)
{
    DWORD pids[16] = {0};
    DWORD count = GetConsoleProcessList(pids, (DWORD)ARRAYSIZE(pids));
    for (DWORD i = 0; i < count && i < ARRAYSIZE(pids); ++i)
        if (pids[i] == GetCurrentProcessId())
            return GetConsoleCP() != 0;
    return 0;
}

static int stdin_kind(HANDLE input)
{
    DWORD mode;
    if (input == NULL)
        return 0;
    if (input == INVALID_HANDLE_VALUE)
        return 1;
    if (GetConsoleMode(input, &mode))
        return -1;
    DWORD why = GetLastError();
    return GetFileType(input) == FILE_TYPE_PIPE ? 2 : why == ERROR_ACCESS_DENIED ? 3 : 4;
}

static int console_roundtrip(HANDLE input, HANDLE output)
{
    static const wchar_t ready[] = L"freehand-conpty-native-probe-ready\r\n";
    static const wchar_t token[] = L"FHCONPTY42";
    CONSOLE_SCREEN_BUFFER_INFO screen;
    DWORD transferred;
    if (!is_console(output))
        return 131;
    if (!GetConsoleScreenBufferInfo(output, &screen)
            || screen.srWindow.Right - screen.srWindow.Left + 1 != 105
            || screen.srWindow.Bottom - screen.srWindow.Top + 1 != 30)
        return 132;
    if (!WriteConsoleW(output, ready, (DWORD)ARRAYSIZE(ready) - 1, &transferred, NULL)
            || transferred != ARRAYSIZE(ready) - 1)
        return 133;

    wchar_t input_line[32] = {0};
    DWORD used = 0;
    while (used < ARRAYSIZE(token)) {
        if (!ReadConsoleW(input, input_line + used, (DWORD)ARRAYSIZE(input_line) - used - 1,
                          &transferred, NULL) || !transferred)
            return 134;
        used += transferred;
    }
    const wchar_t terminator = input_line[ARRAYSIZE(token) - 1];
    return (wcsncmp(input_line, token, ARRAYSIZE(token) - 1) == 0
            && (terminator == L'\r' || terminator == L'\n')) ? 0 : 135;
}

static int delimiter(wchar_t c)
{
    return c == L' ' || c == L'\t';
}

/* Preserve the fixture's already-quoted argv tail, including its Python -c program. */
static const wchar_t *child_command(void)
{
    const wchar_t *p = GetCommandLineW();
    while (delimiter(*p)) ++p;
    if (*p == L'"') {
        p = wcschr(p + 1, L'"');
        if (!p) return NULL;
        ++p;
    } else {
        while (*p && !delimiter(*p)) ++p;
    }
    while (delimiter(*p)) ++p;
    const size_t flag_length = ARRAYSIZE(bridge_switch) - 1;
    if (wcsncmp(p, bridge_switch, flag_length) || !delimiter(p[flag_length]))
        return NULL;
    p += flag_length;
    while (delimiter(*p)) ++p;
    return *p ? p : NULL;
}

static int pinned_python_path(const wchar_t *path)
{
    const wchar_t *base = wcsrchr(path, L'\\');
    return wcslen(path) >= 3 && path[1] == L':' && path[2] == L'\\'
        && ((path[0] >= L'A' && path[0] <= L'Z') || (path[0] >= L'a' && path[0] <= L'z'))
        && base && _wcsicmp(base + 1, L"python.exe") == 0;
}

static int launch_same_console(const wchar_t *python, const wchar_t *command, HANDLE streams[3])
{
    STARTUPINFOEXW startup = {0};
    PROCESS_INFORMATION process = {0};
    SIZE_T size = 0;
    BOOL initialized = FALSE;
    BOOL completed = FALSE;
    BOOL inside = FALSE;
    DWORD child_code = 0;
    int result = FIXTURE_JOB;

    if (!IsProcessInJob(GetCurrentProcess(), NULL, &inside) || !inside)
        return result;
    result = FIXTURE_ATTRIBUTES;
    const SIZE_T command_bytes = (wcslen(command) + 1) * sizeof(wchar_t);
    wchar_t *buffer = HeapAlloc(GetProcessHeap(), 0, command_bytes);
    if (!buffer)
        return result;
    CopyMemory(buffer, command, command_bytes);
    InitializeProcThreadAttributeList(NULL, 1, 0, &size);
    if (!size) goto done;
    startup.lpAttributeList = HeapAlloc(GetProcessHeap(), 0, size);
    if (!startup.lpAttributeList) goto done;
    if (!InitializeProcThreadAttributeList(startup.lpAttributeList, 1, 0, &size)) goto done;
    initialized = TRUE;
    if (!UpdateProcThreadAttribute(startup.lpAttributeList, 0,
            PROC_THREAD_ATTRIBUTE_HANDLE_LIST, streams, 3 * sizeof(HANDLE), NULL, NULL)) goto done;

    /* Only these real console handles are inherited, in the already attached console. */
    startup.StartupInfo.cb = (DWORD)sizeof(startup);
    startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
    startup.StartupInfo.hStdInput = streams[0];
    startup.StartupInfo.hStdOutput = streams[1];
    startup.StartupInfo.hStdError = streams[2];
    result = FIXTURE_SPAWN;
    if (!CreateProcessW(python, buffer, NULL, NULL, TRUE,
            EXTENDED_STARTUPINFO_PRESENT | CREATE_SUSPENDED, NULL, NULL,
            &startup.StartupInfo, &process)) goto done;

    /* No breakaway flag: it inherits the containing fixture job before first instruction. */
    result = FIXTURE_JOB;
    if (!IsProcessInJob(process.hProcess, NULL, &inside) || !inside) goto done;
    result = FIXTURE_RESUME;
    if (ResumeThread(process.hThread) != 1) goto done;
    result = FIXTURE_WAIT;
    if (WaitForSingleObject(process.hProcess, 90000) != WAIT_OBJECT_0) goto done;
    completed = TRUE;
    if (GetExitCodeProcess(process.hProcess, &child_code) && child_code <= 255)
        result = (int)child_code;

done:
    if (process.hProcess) {
        if (!completed) {
            TerminateProcess(process.hProcess, FIXTURE_WAIT);
            WaitForSingleObject(process.hProcess, 3000);
        }
        CloseHandle(process.hThread);
        CloseHandle(process.hProcess);
    }
    if (initialized) DeleteProcThreadAttributeList(startup.lpAttributeList);
    if (startup.lpAttributeList) HeapFree(GetProcessHeap(), 0, startup.lpAttributeList);
    HeapFree(GetProcessHeap(), 0, buffer);
    return result;
}

int wmain(int argc, wchar_t **argv)
{
    HANDLE input = GetStdHandle(STD_INPUT_HANDLE);
    HANDLE output = GetStdHandle(STD_OUTPUT_HANDLE);
    if (!attached()) return 120;
    const int kind = stdin_kind(input);

    const int bridge = argc > 1;
    const wchar_t *command = NULL;
    if (bridge) {
        if (argc < 3 || wcscmp(argv[1], bridge_switch) || !pinned_python_path(argv[2]))
            return FIXTURE_ARGUMENT;
        command = child_command();
        if (!command) return FIXTURE_ARGUMENT;
        if (kind != 2) return FIXTURE_CONTEXT;
    } else if (kind != 2) {
        if (kind >= 0)
            return 121 + 2 * kind + (live_console_input() ? 0 : 1);
        return console_roundtrip(input, output);
    }

    /* Only the observed pipe case may use the attached-console fixture handles. */
    HANDLE streams[3] = {0};
    streams[0] = open_console(L"CONIN$", bridge != 0);
    streams[1] = open_console(L"CONOUT$", bridge != 0);
    if (bridge) streams[2] = open_console(L"CONOUT$", TRUE);
    int status = FIXTURE_HANDLES;
    if (is_console(streams[0]) && is_console(streams[1]) && (!bridge || is_console(streams[2]))) {
        /* Repeat the live probe in the actual app's ConPTY before handing it to Python. */
        status = console_roundtrip(streams[0], streams[1]);
        if (!status)
            status = bridge ? launch_same_console(argv[2], command, streams) : FIXTURE_REOPENED;
    }
    for (unsigned i = 0; i < ARRAYSIZE(streams); ++i)
        if (streams[i] && streams[i] != INVALID_HANDLE_VALUE) CloseHandle(streams[i]);
    return status;
}

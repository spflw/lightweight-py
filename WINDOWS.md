# Native Windows x64 source preview

This is a **source-only** Windows preview for Python Lightweight 1.0.0. No frozen application,
Setup executable, or redistributable runtime is part of this source preview.
The Linux edition under WSL2 remains a separate Linux application.

## Run the source client

The tested configuration uses AMD64/x64 Windows and x64 CPython 3.13. For source use, install x64 CPython 3.13+, uv, and an existing
[Git for Windows](https://gitforwindows.org/) installation. The launch guard checks 64-bit pointer width rather than CPU architecture; ARM64 and other architectures were not validated. Native launch requires
Windows build 17763 or newer; the manual source gate uses Windows Server 2022
and pinned x64 CPython 3.13.17. Use a Windows console (for example Windows Terminal)
for the full-screen interface. From this checkout in PowerShell:

~~~powershell
$python = (Get-Command python.exe).Source   # choose the native x64 CPython executable
$env:UV_NO_ENV_FILE = '1'
$env:UV_PYTHON_DOWNLOADS = 'never'
uv --no-config sync --locked --no-default-groups --python $python
uv run --no-sync lightweight --version
uv run --no-sync lightweight doctor
uv run --no-sync lightweight
~~~

`--help`, `--version` and `doctor` do not need a configured provider. For a headless
model turn, use `lightweight -p "<task>"`. The app uses your permissions; only open
workspaces you trust and only enable providers you intend to use.

For a nonstandard Git for Windows location, set `FREEHAND_BASH` and `FREEHAND_GIT`
to absolute paths to that installation's `bash.exe` and `git.exe`. The app does not
search the workspace for either executable or use WSL's Bash as a substitute.
Windows state defaults to `%LOCALAPPDATA%\FreeHand\lightweight`. State and workspace
locks require current-user private storage on a fixed local NTFS volume;
a custom `FREEHAND_HOME` must meet the same checks under that user's LocalAppData.

Native web/desktop, ACP, MCP, `check`, and the Copilot provider are not enabled in
this preview. Native clipboard image paste is unavailable; attach an image by
file path. Use the existing POSIX edition inside WSL2 when you need POSIX-only behavior.

## What the Windows gate covers

The manual **Test Python Lightweight Source on Windows x64** workflow runs only on a
disposable GitHub-hosted Windows x64 runner. It checks private state and locks,
Windows Job containment, and a loopback-only fake provider with a Git Bash tool call
and session resume under a verified standard user. The source console test drives
the real prompt, model picker, Escape and Ctrl+D. On the observed CI inherited-pipe
case the fixture supplies genuine handles from the same ConPTY and the child proves
its own Win32, CRT and Python console streams before running the normal source CLI.
This is a source acceptance test, not a claim that arbitrary redirected stdin,
the frozen app, or an installer works. The normal app still requires a genuine console
for interactive sessions.

The read-only workflow installs the locked test dependencies and source package into a disposable virtual
environment. It does not freeze the app, build or run Setup, install a system app, or upload artifacts.
No real provider account is used. Packaging and
installed-app validation are separate from this source gate.

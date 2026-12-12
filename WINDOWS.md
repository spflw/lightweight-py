# Windows x64 build gate

This repo's Windows build is **staged, not released**. On macOS, WSL or Linux, do not rename a non-Windows build
to .exe. [PyInstaller bundles on the target operating system](https://pyinstaller.org/en/stable/). The
native workflow is manual-only (Actions → **Build Python Lightweight for Windows x64**). It doesn't publish a GitHub
release or a package. A green run retains the verified app as a short-lived Actions artifact with SHA‑256
and license notices. Artifacts follow the repository's Actions access policy.

The gate requires native Windows x64, CPython 3.13, and an absolute path to Git for Windows Bash. It runs file-lock
tests, then uses a new temporary home and a local fake provider to check the edition, command execution and resume.
The same offline smoke runs against the packaged PE32+ console .exe before it can become an artifact. No provider
account is needed. It doesn't validate the full-screen console UI, desktop integration, live sign-in, or every
feature.

**Current blocker:** native Windows model turns are still guarded while credential storage, process capture and
other OS-specific parts are being ported. The gate intentionally stops before packaging an unusable copy.
Use the normal Linux build inside WSL2 for now; that is a Linux app, not a Windows x64 executable.

After the native runtime is enabled, the same gate can run locally from this repo on Windows (use a fresh checkout):

~~~powershell
$python = (Get-Command python.exe).Source   # x64 CPython 3.13
$env:UV_PROJECT_ENVIRONMENT = Join-Path $PWD 'build\windows-venv'
$env:UV_PYTHON_DOWNLOADS = 'never'
$env:UV_NO_ENV_FILE = '1'
uv --no-config sync --locked --no-default-groups --group windows-build --extra dev --no-editable --python $python
$buildPython = Join-Path $env:UV_PROJECT_ENVIRONMENT 'Scripts\python.exe'
& $buildPython -B -m pytest -q -p no:cacheprovider tests/test_filelocks.py
& $buildPython -B scripts/build_windows_x64.py --bash (Join-Path $env:ProgramFiles 'Git\bin\bash.exe')
~~~

If all tests pass, find lightweight-python-windows-x64.exe and SHA256SUMS.txt under dist/windows-x64/.
Build output is unsigned and does not bundle Git for Windows.

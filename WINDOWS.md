# Windows x64 installer candidate

No Windows installer for this Python edition has been verified yet. Keep this branch local until it is reviewed.
The manual Windows x64 workflow runs in a disposable Windows Server 2022 profile with x64 CPython 3.13,
Git for Windows Bash, and NSIS. It has read-only repository permissions and no release step.

The gate checks private storage and file locks, Windows Job Object process-tree cleanup, and a loopback-only
model turn with a Git Bash command and session resume. It then verifies the frozen x64 app, builds Setup,
installs it in the test profile, compares its actual payload, repeats the CLI checks through the installed
app, checks startup and the model picker in a real Windows pseudoconsole, and uninstalls it.
This first diagnostic workflow uploads no artifacts, even if the native checks pass. No provider account, real
prompt data or credentials are required.

The setup executable may use NSIS's 32-bit bootstrap; it checks for native AMD64 Windows and installs the
x64 application. It installs to %LOCALAPPDATA%\Programs\FreeHand\Lightweight Python, adds a Start Menu shortcut
and a current-user Installed Apps entry, and requests no administrator privileges. It does not modify PATH
or remove session data. The installer will be unsigned. Git for Windows is a separate prerequisite and is
not downloaded by Setup. Web/desktop, ACP, MCP and the rest of the console UI are outside this gate.

## Run in a disposable Windows user profile

The tests create and remove a real current-user install, shortcut and uninstall entry. The common Programs parent
and per-user workspace-lock folder can be left in the disposable profile. Do not run these
tests in a profile already running the app. With x64 CPython 3.13, uv, Git for Windows and a complete NSIS
distribution already available:

~~~powershell
$python = (Get-Command python.exe).Source   # x64 CPython 3.13
$env:UV_PROJECT_ENVIRONMENT = Join-Path $PWD 'build\windows-venv'
$env:UV_CACHE_DIR = Join-Path $PWD 'build\uv-cache'
$env:PYINSTALLER_CONFIG_DIR = Join-Path $PWD 'build\pyinstaller'
$env:UV_PYTHON_DOWNLOADS = 'never'
$env:UV_NO_ENV_FILE = '1'
$bash = Join-Path $env:ProgramFiles 'Git\bin\bash.exe'
$nsis = Join-Path ${env:ProgramFiles(x86)} 'NSIS\makensis.exe'
uv --no-config sync --locked --no-default-groups --group windows-build --extra dev --no-editable --python $python
$buildPython = Join-Path $env:UV_PROJECT_ENVIRONMENT 'Scripts\python.exe'
& $buildPython -B -m pytest -q -p no:cacheprovider tests/test_filelocks.py tests/test_windows_private_state.py tests/test_windows_job_runtime.py
& $buildPython -B scripts/build_windows_x64.py --bash $bash --nsis $nsis
~~~

If all tests pass, find lightweight-python-windows-x64-setup.exe and SHA256SUMS.txt under dist/windows-x64/.
Build and smoke-check on the target operating system. A Mac can compile the installer wrapper and check
its embedded files, but that cannot verify Windows session or installation behavior. For current Linux
use inside WSL2, follow the normal source instructions.

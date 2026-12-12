# Run only on a fresh, GitHub-hosted Windows x64 VM. Not for workstation or self-hosted use.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Venv,
    [Parameter(Mandatory)][string]$Bash
)
$ErrorActionPreference = 'Stop'
$WarningPreference = 'SilentlyContinue'
$ProgressPreference = 'SilentlyContinue'
if ($env:GITHUB_ACTIONS -cne 'true' -or $env:RUNNER_ENVIRONMENT -cne 'github-hosted' -or
    $env:RUNNER_OS -cne 'Windows' -or $env:RUNNER_ARCH -ne 'X64' -or -not [Environment]::Is64BitProcess) {
    Write-Output 'Windows standard-user probe: host-not-eligible'
    exit 1
}

# These fixed result labels are the only probe messages that can reach the job log.
$childResults = @{
    '0'  = 'verified-token-private-state-locks-job-tree-and-offline-cli'
    '40' = 'identity-check'
    '41' = 'environment-isolation'
    '42' = 'private-state-tests'
    '43' = 'file-lock-tests'
    '44' = 'job-tree-tests'
    '45' = 'offline-cli-bash-resume-console'
    '60' = 'offline-fixture-sandbox'
    '61' = 'offline-cli-version'
    '62' = 'offline-cli-help'
    '63' = 'offline-cli-doctor'
    '64' = 'offline-native-git-bash-or-job'
    '65' = 'offline-loopback-listener'
    '66' = 'offline-fixture-settings'
    '67' = 'offline-cli-list-connection'
    '68' = 'offline-first-turn-no-callback'
    '69' = 'offline-callback-route'
    '70' = 'offline-callback-unexpected-authorization'
    '71' = 'offline-callback-request-body'
    '72' = 'offline-callback-model'
    '73' = 'offline-callback-request-count'
    '74' = 'offline-callback-transport'
    '75' = 'offline-git-bash-canary'
    '76' = 'offline-first-model-reply'
    '77' = 'offline-session-record'
    '78' = 'offline-session-resume'
    '79' = 'offline-conpty-launch'
    '80' = 'offline-conpty-prompt'
    '81' = 'offline-conpty-picker'
    '82' = 'offline-conpty-dismiss'
    '83' = 'offline-conpty-exit'
    '84' = 'offline-conpty-close'
    '85' = 'offline-edition-tool-schema'
    '86' = 'offline-git-bash-receipt'
    '87' = 'offline-connection-list-process-start'
    '88' = 'offline-connection-list-timeout'
    '89' = 'offline-connection-list-native-known-folder'
    '90' = 'offline-connection-list-outside-local-app-data'
    '91' = 'offline-connection-list-private-home-or-workspace-lock'
    '92' = 'offline-connection-list-config-json-read'
    '93' = 'offline-connection-list-config-json-invalid'
    '94' = 'offline-connection-list-providers-toml-read'
    '95' = 'offline-connection-list-providers-toml-invalid'
    '96' = 'offline-connection-list-local-readiness'
    '97' = 'offline-connection-list-finished-without-fixture'
    '98' = 'offline-connection-list-nonzero-unclassified'
    '99' = 'offline-conpty-not-console-stdio'
    '100' = 'offline-conpty-unexpected-project-trust-dialog'
    '101' = 'offline-conpty-python-venv-launcher-exit'
    '102' = 'offline-conpty-prompt-toolkit-crash'
    '103' = 'offline-conpty-cli-stack-error'
    '104' = 'offline-conpty-child-exited-before-render'
    '105' = 'offline-conpty-stdio-proved-but-no-app-frame'
    '106' = 'offline-conpty-unexpected-app-frame'
    '107' = 'offline-conpty-output-pipe-read'
    '108' = 'offline-conpty-no-native-stdio-handshake'
    '109' = 'offline-conpty-not-attached-to-console'
    '110' = 'offline-conpty-win32-stdin-not-console'
    '111' = 'offline-conpty-win32-stdout-not-console'
    '112' = 'offline-conpty-crt-stdin-not-console'
    '113' = 'offline-conpty-crt-stdout-not-console'
    '114' = 'offline-conpty-direct-python-layout'
    '115' = 'offline-conpty-native-probe-missing'
    '116' = 'offline-conpty-native-probe-launch'
    '117' = 'offline-conpty-native-probe-ready-timeout'
    '118' = 'offline-conpty-native-probe-io-timeout'
    '119' = 'offline-conpty-native-probe-unclassified-exit'
    '120' = 'offline-conpty-native-probe-not-attached'
    '121' = 'offline-conpty-native-stdin-null-conin-works'
    '122' = 'offline-conpty-native-stdin-null-conin-failed'
    '123' = 'offline-conpty-native-stdin-invalid-conin-works'
    '124' = 'offline-conpty-native-stdin-invalid-conin-failed'
    '125' = 'offline-conpty-native-stdin-pipe-conin-works'
    '126' = 'offline-conpty-native-stdin-pipe-conin-failed'
    '127' = 'offline-conpty-native-stdin-denied-conin-works'
    '128' = 'offline-conpty-native-stdin-denied-conin-failed'
    '129' = 'offline-conpty-native-stdin-not-console-conin-works'
    '130' = 'offline-conpty-native-stdin-not-console-conin-failed'
    '131' = 'offline-conpty-native-stdout-not-console'
    '132' = 'offline-conpty-native-wrong-viewport'
    '133' = 'offline-conpty-native-write-console'
    '134' = 'offline-conpty-native-read-console'
    '135' = 'offline-conpty-native-stdin-token-mismatch'
    '140' = 'offline-conpty-native-passed-python-stdin-null'
    '141' = 'offline-conpty-native-passed-python-stdin-invalid'
    '142' = 'offline-conpty-native-passed-python-stdin-pipe'
    '143' = 'offline-conpty-native-passed-python-stdin-access-denied'
    '145' = 'offline-conpty-fixture-not-observed-console-context'
    '146' = 'offline-conpty-fixture-open-console-handles'
    '147' = 'offline-conpty-fixture-pinned-command-arguments'
    '148' = 'offline-conpty-fixture-stdio-handle-list'
    '149' = 'offline-conpty-fixture-python-spawn'
    '150' = 'offline-conpty-fixture-python-job-containment'
    '151' = 'offline-conpty-fixture-python-resume'
    '152' = 'offline-conpty-fixture-python-wait'
    '153' = 'offline-conpty-python-wrong-viewport'
    '154' = 'offline-conpty-python-streams-not-console'
    '155' = 'offline-conpty-python-stderr-not-console'
}
$stage = 'bootstrap'
$success = $false
$cleanupProblem = $false
$user = $null
$password = $null
$child = $null
$madeRoot = $false

function Restrict-Folder([string]$Path, [string]$Grant) {
    & $icacls $Path '/inheritance:r' '/grant:r' '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' $Grant 2>$null |
        Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'ACL setup failed.' }
}

try {
    $nonce = [Guid]::NewGuid().ToString('N')
    $name = 'fhprobe' + $nonce.Substring(0, 10)
    $root = Join-Path ([IO.Path]::GetPathRoot($env:SystemRoot)) ("FreeHandProbe-" + $nonce)
    $source = Join-Path $root 'input'
    $scratch = Join-Path $root 'scratch'
    $icacls = Join-Path $env:SystemRoot 'System32\icacls.exe'
    if (Test-Path -LiteralPath $root) { throw 'Probe path already exists.' }

    $stage = 'create-disposable-account'
    $bytes = [Security.Cryptography.RandomNumberGenerator]::GetBytes(32)
    try {
        # Password exists only for this account and is never passed via arguments or files.
        $password = ConvertTo-SecureString (([Convert]::ToBase64String($bytes)) + '!9FreeHand') -AsPlainText -Force
    } finally { [Array]::Clear($bytes, 0, $bytes.Length) }
    $options = @{Name=$name; Password=$password; AccountExpires=(Get-Date).AddHours(1);
                 Description='Disposable offline FreeHand CI probe'}
    try { $user = New-LocalUser @options } finally { $options.Clear() }
    $sid = $user.SID.Value
    $usersGroup = [Security.Principal.SecurityIdentifier]::new('S-1-5-32-545')
    if (-not (Get-LocalGroupMember -SID $usersGroup | Where-Object { $_.SID -eq $user.SID })) {
        Add-LocalGroupMember -SID $usersGroup -Member $user
    }

    $stage = 'prepare-read-only-input'
    New-Item -ItemType Directory -Path $root | Out-Null
    $madeRoot = $true
    Restrict-Folder $root ("*" + $sid + ":(OI)(CI)RX")
    New-Item -ItemType Directory -Path $source, $scratch | Out-Null
    Restrict-Folder $scratch ("*" + $sid + ":(OI)(CI)M")
    $probeVenv = Join-Path $source 'venv'
    New-Item -ItemType Directory -Path $probeVenv | Out-Null
    foreach ($namePart in @('pyvenv.cfg', 'Scripts', 'Lib')) {
        Copy-Item -LiteralPath (Join-Path $Venv $namePart) -Destination $probeVenv -Recurse
    }
    foreach ($file in @('windows_standard_probe.py', 'windows_smoke.py', 'windows_console_smoke.py')) {
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot $file) -Destination $source
    }
    $fixtureTests = Join-Path (Split-Path $PSScriptRoot -Parent) 'tests'
    $copiedTests = Join-Path $source 'tests'
    New-Item -ItemType Directory -Path $copiedTests | Out-Null
    foreach ($file in @('test_windows_private_state.py', 'test_filelocks.py', 'test_windows_job_runtime.py')) {
        Copy-Item -LiteralPath (Join-Path $fixtureTests $file) -Destination $copiedTests
    }

    $stage = 'build-native-console-probe'
    $programFilesX86 = [Environment]::GetFolderPath([Environment+SpecialFolder]::ProgramFilesX86)
    $vswhere = Join-Path $programFilesX86 'Microsoft Visual Studio\Installer\vswhere.exe'
    if (-not (Test-Path -LiteralPath $vswhere -PathType Leaf)) { throw 'Installed compiler locator is missing.' }
    $install = @(& $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath 2>$null)
    if ($LASTEXITCODE -ne 0 -or $install.Count -ne 1 -or
        -not [IO.Path]::IsPathFullyQualified($install[0]) -or $install[0] -match '["%\r\n]') {
        throw 'Installed Windows x64 compiler is missing.'
    }
    $dev = Join-Path $install[0] 'Common7\Tools\VsDevCmd.bat'
    if (-not (Test-Path -LiteralPath $dev -PathType Leaf)) { throw 'Installed compiler environment is missing.' }
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'windows_conpty_native_probe.c') -Destination $source
    $batch = Join-Path $source 'build-conpty-native-probe.cmd'
    @('@echo off',
      ('call "' + $dev + '" -no_logo -arch=x64 -host_arch=x64'),
      'if errorlevel 1 exit /b 1',
      'cl.exe /nologo /TC /std:c17 /O1 /W4 /WX /MT windows_conpty_native_probe.c /link /SUBSYSTEM:CONSOLE',
      'exit /b %errorlevel%') | Set-Content -LiteralPath $batch -Encoding ascii
    $compile = [System.Diagnostics.ProcessStartInfo]::new()
    $compile.FileName = Join-Path $env:SystemRoot 'System32\cmd.exe'
    $compile.Arguments = '/d /s /c ""' + $batch + '""'
    $compile.WorkingDirectory = $source
    $compile.UseShellExecute = $false
    $compile.RedirectStandardOutput = $true
    $compile.RedirectStandardError = $true
    # The installed compiler gets OS plumbing only, not the hosted job's tokens or config.
    $compile.Environment.Clear()
    foreach ($key in @('SystemRoot', 'SystemDrive', 'WINDIR', 'ComSpec', 'ProgramFiles',
                       'ProgramFiles(x86)', 'ProgramW6432', 'ProgramData', 'PROCESSOR_ARCHITECTURE',
                       'NUMBER_OF_PROCESSORS', 'PATHEXT')) {
        $value = [Environment]::GetEnvironmentVariable($key)
        if ($value) { $compile.Environment[$key] = $value }
    }
    $compile.Environment['PATH'] = Join-Path $env:SystemRoot 'System32'
    $compile.Environment['TEMP'] = $source
    $compile.Environment['TMP'] = $source
    $compiler = [System.Diagnostics.Process]::Start($compile)
    try {
        $compileOut = $compiler.StandardOutput.BaseStream.CopyToAsync([System.IO.Stream]::Null, 4096)
        $compileErr = $compiler.StandardError.BaseStream.CopyToAsync([System.IO.Stream]::Null, 4096)
        if (-not $compiler.WaitForExit(90000)) { throw 'Native compile timed out.' }
        if ($compiler.ExitCode -ne 0 -or -not $compileOut.Wait(3000) -or -not $compileErr.Wait(3000)) {
            throw 'Native console probe build failed.'
        }
    } finally {
        if (-not $compiler.HasExited) { $compiler.Kill($true); [void]$compiler.WaitForExit(5000) }
        $compiler.Dispose()
    }
    $nativeExe = Join-Path $source 'windows_conpty_native_probe.exe'
    if (-not (Test-Path -LiteralPath $nativeExe -PathType Leaf)) { throw 'Native output missing.' }
    Remove-Item -LiteralPath $batch -Force

    $stage = 'launch-unprivileged-profile'
    $start = [System.Diagnostics.ProcessStartInfo]::new()
    $start.FileName = Join-Path $probeVenv 'Scripts\python.exe'
    $start.WorkingDirectory = $scratch
    $start.UseShellExecute = $false
    $start.LoadUserProfile = $true
    $start.UserName = $name
    $start.Domain = $env:COMPUTERNAME
    $start.Password = $password
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $start.Environment.Clear()
    foreach ($key in @('SystemRoot', 'SystemDrive', 'WINDIR', 'ComSpec', 'ProgramFiles',
                       'ProgramFiles(x86)', 'ProgramW6432', 'PATHEXT', 'PROCESSOR_ARCHITECTURE')) {
        $value = [Environment]::GetEnvironmentVariable($key)
        if ($value) { $start.Environment[$key] = $value }
    }
    $start.Environment['PATH'] = Join-Path $env:SystemRoot 'System32'
    $start.Environment['TEMP'] = $scratch
    $start.Environment['TMP'] = $scratch
    $start.Environment['NO_PROXY'] = '127.0.0.1,localhost'
    $start.Environment['PYTHONUTF8'] = '1'
    foreach ($arg in @('-I', '-B', (Join-Path $source 'windows_standard_probe.py'), $sid, $Bash)) {
        $start.ArgumentList.Add($arg)
    }
    $child = [System.Diagnostics.Process]::Start($start)

    $stage = 'bounded-child-run'
    # Drain both pipes without storing or printing raw stdout/stderr. Buffers and waits are fixed.
    $outTask = $child.StandardOutput.BaseStream.CopyToAsync([System.IO.Stream]::Null, 4096)
    $errTask = $child.StandardError.BaseStream.CopyToAsync([System.IO.Stream]::Null, 4096)
    if (-not $child.WaitForExit(360000)) { throw 'Child timed out.' }
    $stage = 'bounded-output-drain'
    if (-not $outTask.Wait(5000) -or -not $errTask.Wait(5000)) { throw 'Output drain incomplete.' }
    $code = [string]$child.ExitCode
    $stage = 'unexpected-child-result'
    if ($childResults.ContainsKey($code)) { $stage = $childResults[$code] }
    $success = $code -ceq '0'
} catch {
    # Never echo exception objects: they can contain disposable account, profile or machine paths.
    $success = $false
} finally {
    try {
        if ($child) {
            try {
                if (-not $child.HasExited) {
                    $child.Kill($true)
                    if (-not $child.WaitForExit(15000)) { $cleanupProblem = $true }
                }
            } finally { $child.Dispose() }
        }
        if ($user) {
            $profile = Get-CimInstance -ClassName Win32_UserProfile -Filter "SID='$($user.SID.Value)'"
            if ($profile -and -not $profile.Special -and -not $profile.Loaded) {
                Remove-CimInstance -InputObject $profile
            }
        }
    } catch { $cleanupProblem = $true }

    try {
        if ($user) { Remove-LocalUser -SID $user.SID }
    } catch { $cleanupProblem = $true }

    try {
        if ($password) { $password.Dispose() }
        # Do not recurse into user-writable trees as the elevated account. The hosted VM is discarded.
        if ($madeRoot -and (Test-Path -LiteralPath $source)) {
            Remove-Item -LiteralPath $source -Force -Recurse
        }
    } catch { $cleanupProblem = $true }
}

if ($cleanupProblem) { Write-Output 'Windows standard-user probe: disposable-cleanup-failed' }
if (-not $success -or $cleanupProblem) {
    Write-Output ('Windows standard-user probe failed: ' + $stage)
    exit 1
}
Write-Output ('Windows standard-user probe passed: ' + $stage)
exit 0

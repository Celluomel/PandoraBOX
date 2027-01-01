[CmdletBinding()]
param(
    [switch]$CheckOnly,
    [ValidateRange(30, 600)]
    [int]$StartupTimeoutSeconds = 240
)

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$configPath = Join-Path $repoRoot 'config.json'
$profileBasePath = Join-Path $repoRoot 'logs\runtime_python_execution.json'
$stdoutPath = Join-Path $repoRoot 'logs\lumina_audit_launcher.stdout.log'
$stderrPath = Join-Path $repoRoot 'logs\lumina_audit_launcher.stderr.log'
$controlTokenPath = Join-Path $repoRoot 'logs\lumina_audit_control.token'
$frontendRoot = Join-Path $repoRoot 'frontend'
$frontendDist = Join-Path $frontendRoot 'dist'
$frontendIndex = Join-Path $frontendDist 'index.html'
$script:LastReadinessFailure = 'Readiness has not been checked.'

if (-not (Test-Path -LiteralPath $configPath)) { throw "Missing config: $configPath" }
$config = Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json
$repoCommit = (& git -C $repoRoot rev-parse HEAD 2>$null | Select-Object -First 1)
$repoCommit = if ($repoCommit) { ([string]$repoCommit).Trim().ToLowerInvariant() } else { '' }
if ($repoCommit -notmatch '^[0-9a-f]{40,64}$') { $repoCommit = '' }
$uiPort = [int]$config.NICEGUI_PORT
$apiPort = [int]$config.BRAIN_API_PORT
$apiHost = if ($config.BRAIN_API_HOST -and $config.BRAIN_API_HOST -notin @('0.0.0.0', '::')) {
    [string]$config.BRAIN_API_HOST
} else { '127.0.0.1' }
$portList = @([int]$config.NICEGUI_PORT, [int]$config.BRAIN_API_PORT)
if ($config.BODY_BRIDGE_LISTEN_ENABLED -and $config.BODY_BRIDGE_LISTEN_PORT) {
    $portList += [int]$config.BODY_BRIDGE_LISTEN_PORT
}
$ports = @($portList | Select-Object -Unique)

function Get-LuminaListeners {
    $listeners = @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue |
        Where-Object { $ports -contains [int]$_.LocalPort })
    $owners = @($listeners | Select-Object -ExpandProperty OwningProcess -Unique)
    return [pscustomobject]@{ Listeners = $listeners; OwnerIds = $owners }
}

function Get-WinProcess([int]$ProcessId) {
    Get-CimInstance Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction SilentlyContinue
}

function Get-ShutdownCompleteCount {
    $count = 0
    foreach ($path in @($stdoutPath, $stderrPath)) {
        if (Test-Path -LiteralPath $path) {
            $count += @(
                Get-Content -LiteralPath $path -ErrorAction SilentlyContinue |
                    Where-Object { $_ -match 'Shutdown complete\.' }
            ).Count
        }
    }
    return $count
}

function Get-AuditProfilePath([int]$ProcessId) {
    Join-Path (Split-Path -Parent $profileBasePath) "runtime_python_execution.$ProcessId.json"
}

function Get-VerifiedAuditInstance([switch]$AllowLegacyApp) {
    $network = Get-LuminaListeners
    if ($network.OwnerIds.Count -eq 0) { return $null }
    if ($network.OwnerIds.Count -ne 1) {
        throw "Lumina ports have multiple owners ($($network.OwnerIds -join ', ')); refusing to stop or start anything."
    }

    $serverPid = [int]$network.OwnerIds[0]
    $server = Get-WinProcess $serverPid
    if (-not $server) {
        throw "PID $serverPid owns a configured Lumina port but its process metadata is unavailable; refusing to stop it."
    }
    $expectedVenv = (Join-Path $repoRoot 'venv\Scripts\python.exe')

    if ($server.CommandLine -match 'scripts[\\/]audit_llm_calls\.py\s+app\.py') {
        $profilePath = Get-AuditProfilePath $serverPid
        if (-not (Test-Path -LiteralPath $profilePath)) {
            throw "Audit profile is missing; refusing to infer that PID $serverPid belongs to this project."
        }
        $profile = Get-Content -LiteralPath $profilePath -Raw | ConvertFrom-Json
        if ([int]$profile.pid -ne $serverPid -or -not $profile.profiling_enabled) {
            throw "Audit profile PID does not match listener PID $serverPid; refusing to stop it."
        }

        $wrapperPid = [int]$server.ParentProcessId
        $wrapper = Get-WinProcess $wrapperPid
        if (-not $wrapper -or
            $wrapper.ExecutablePath -ine $expectedVenv -or
            $wrapper.CommandLine -notmatch 'scripts[\\/]audit_llm_calls\.py\s+app\.py') {
            throw "PID $serverPid is verified, but its audit wrapper PID $wrapperPid is not this repository's venv launcher; refusing to signal an unverified console group."
        }

        return [pscustomobject]@{
            ServerPid = $serverPid
            WrapperPid = $wrapperPid
            LauncherPid = [int]$wrapper.ParentProcessId
            Network = $network
            Server = $server
            Wrapper = $wrapper
            LegacyDirectApp = $false
        }
    }

    # Older/manual start.bat runs can expose app.py as the listener instead of
    # audit_llm_calls.py. Permit a graceful migration only when all three
    # observations agree: configured ports, an app.py parent from this
    # repository's exact venv, and an audit-enabled ready HTTP status.
    if (-not $AllowLegacyApp -or $server.CommandLine -notmatch 'app\.py(?:\s|$)') {
        throw "PID $serverPid owns a configured Lumina port but is not positively identified as this repository's Lumina process; refusing to stop it."
    }
    $wrapperPid = [int]$server.ParentProcessId
    $wrapper = Get-WinProcess $wrapperPid
    if (-not $wrapper -or
        $wrapper.ExecutablePath -ine $expectedVenv -or
        $wrapper.CommandLine -notmatch 'app\.py(?:\s|$)') {
        throw "PID $serverPid is not a verified child of this repository's venv app.py launch; refusing to stop it."
    }
    try { $legacyStatus = Invoke-RestMethod -Uri "http://${apiHost}:${apiPort}/status" -TimeoutSec 4 }
    catch { throw "PID $serverPid passed the venv check, but /status could not verify it; refusing to stop it." }
    if (-not $legacyStatus.ready -or -not $legacyStatus.audit_runtime.enabled) {
        throw "PID $serverPid is not ready in audit mode; refusing to stop it through the audit control path."
    }
    [pscustomobject]@{
        ServerPid = $serverPid
        WrapperPid = $wrapperPid
        LauncherPid = [int]$wrapper.ParentProcessId
        Network = $network
        Server = $server
        Wrapper = $wrapper
        LegacyDirectApp = $true
    }
}

function Test-PortsFree {
    if ((Get-LuminaListeners).OwnerIds.Count -gt 0) { return $false }

    # Listener enumeration can be incomplete in restricted Windows sessions.
    # A successful local bind is the final preflight; if an owner is invisible
    # to Get-NetTCPConnection, do not start a second Lumina on the same port.
    foreach ($port in $ports) {
        $probe = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, [int]$port)
        try {
            $probe.Start()
            $probe.Stop()
        } catch {
            try { $probe.Stop() } catch { }
            return $false
        }
    }
    return $true
}

function Wait-ForPortsFree(
    [int[]]$ProcessIds,
    [int]$TimeoutSeconds = 45,
    [int]$ShutdownCompleteBaseline = 0
) {
    $deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
    do {
        $alive = @($ProcessIds | Where-Object { Get-WinProcess $_ })
        if (Test-PortsFree) {
            if ($alive.Count -eq 0) { return }
            if ((Get-ShutdownCompleteCount) -gt $ShutdownCompleteBaseline) {
                # This app can log a completed persistence flush and close its
                # listeners while an internal-loop thread keeps the Python
                # process alive. Only the exact PIDs already verified as this
                # repository's server/wrapper/start.bat tree are eligible here.
                $verified = @()
                foreach ($id in $alive) {
                    $process = Get-WinProcess ([int]$id)
                    if (-not $process) { continue }
                    $isAuditPython = (
                        $process.Name -ieq 'python.exe' -and
                        $process.CommandLine -match 'scripts[\\/]audit_llm_calls\.py\s+app\.py' -and
                        (
                            $process.ExecutablePath -ieq (Join-Path $repoRoot 'venv\Scripts\python.exe') -or
                            $process.ExecutablePath -match '\\Python311\\python\.exe$'
                        )
                    )
                    $isStartBatch = (
                        $process.Name -ieq 'cmd.exe' -and
                        $process.CommandLine -match 'call start\.bat'
                    )
                    if (-not ($isAuditPython -or $isStartBatch)) {
                        throw "PID $id remains after Shutdown complete but no longer matches the verified Lumina audit process tree; refusing to terminate it."
                    }
                    $verified += [int]$id
                }
                if ($verified.Count -gt 0) {
                    Stop-Process -Id $verified -Force -ErrorAction Stop
                    $stopDeadline = [DateTime]::UtcNow.AddSeconds(10)
                    do {
                        $stillAlive = @($verified | Where-Object { Get-WinProcess $_ })
                        if ($stillAlive.Count -eq 0 -and (Test-PortsFree)) {
                            Write-Output 'Graceful persistence flush completed; terminated only verified residual Lumina launcher processes.'
                            return
                        }
                        Start-Sleep -Milliseconds 250
                    } while ([DateTime]::UtcNow -lt $stopDeadline)
                    throw "Verified Lumina shutdown completed, but residual process IDs remain after cleanup: $($stillAlive -join ', ')."
                }
            }
        }
        Start-Sleep -Milliseconds 300
    } while ([DateTime]::UtcNow -lt $deadline)
    $network = Get-LuminaListeners
    throw "Graceful shutdown did not prove completion and release the audit process/ports in ${TimeoutSeconds}s. Listener PIDs: $($network.OwnerIds -join ', '). No unverified process was terminated."
}

function New-AuditControlToken {
    $bytes = New-Object byte[] 32
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    $token = [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
    [IO.File]::WriteAllText($controlTokenPath, $token, [Text.UTF8Encoding]::new($false))
    $currentUser = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    & icacls.exe $controlTokenPath /inheritance:r /grant:r "${currentUser}:(R,W)" *> $null
    if ($LASTEXITCODE -ne 0) { throw 'Could not restrict the audit control token file ACL.' }
    return $token
}

function Test-FrontendDistribution {
    if (-not (Test-Path -LiteralPath $frontendIndex -PathType Leaf)) { return $false }
    try { $html = Get-Content -LiteralPath $frontendIndex -Raw -ErrorAction Stop }
    catch { return $false }
    if ($html -notmatch '<div\s+id=["'']root["'']\s*>\s*</div>' -or
        $html -notmatch 'src=["'']/next/assets/[^"'']+\.js["'']' -or
        $html -notmatch 'href=["'']/next/assets/[^"'']+\.css["'']') { return $false }

    $assetRefs = [regex]::Matches($html, '(?:src|href)=["''](/next/assets/[^"'']+)["'']')
    if ($assetRefs.Count -lt 2) { return $false }
    foreach ($assetRef in $assetRefs) {
        $relative = $assetRef.Groups[1].Value.Substring('/next/'.Length).Replace('/', '\')
        $assetPath = Join-Path $frontendDist $relative
        if (-not (Test-Path -LiteralPath $assetPath -PathType Leaf)) { return $false }
    }
    return $true
}

function Ensure-FrontendDistribution {
    if (Test-FrontendDistribution) {
        Write-Output 'React /next/ build is present and its referenced assets exist.'
        return
    }

    $npmCommand = Get-Command npm.cmd -ErrorAction SilentlyContinue
    if (-not $npmCommand) {
        throw "The /next/ frontend build is absent or incomplete, and npm.cmd is unavailable. Install Node.js/npm or build $frontendRoot before starting Lumina."
    }

    Write-Output 'The /next/ frontend build is absent or incomplete. Building it before starting Lumina.'
    Push-Location $frontendRoot
    try {
        if (-not (Test-Path -LiteralPath (Join-Path $frontendRoot 'node_modules') -PathType Container)) {
            & $npmCommand.Source install --no-audit --no-fund
            if ($LASTEXITCODE -ne 0) { throw "npm install failed with exit code $LASTEXITCODE; Lumina was not started." }
        }
        & $npmCommand.Source run build
        if ($LASTEXITCODE -ne 0) { throw "The /next/ frontend build failed with exit code $LASTEXITCODE; Lumina was not started." }
    } finally {
        Pop-Location
    }

    if (-not (Test-FrontendDistribution)) {
        throw "The frontend build command completed, but $frontendIndex or one of its referenced assets is still missing. Lumina was not started."
    }
    Write-Output 'React /next/ build verified after compilation.'
}

function Compare-AuditRuntimeRevision([string]$LoadedCommit) {
    $loaded = ([string]$LoadedCommit).Trim().ToLowerInvariant()
    $exactMatch = [bool]($loaded -and $repoCommit -and $loaded -eq $repoCommit)
    if ($exactMatch) {
        return [pscustomobject]@{
            ExactMatch = $true
            RuntimeMatch = $true
            ChangedPaths = @()
        }
    }
    if ($loaded -notmatch '^[0-9a-f]{40,64}$' -or -not $repoCommit) {
        return [pscustomobject]@{
            ExactMatch = $false
            RuntimeMatch = $false
            ChangedPaths = @()
        }
    }

    $changedPaths = @(& git -C $repoRoot diff --name-only --no-renames $loaded $repoCommit 2>$null)
    if ($LASTEXITCODE -ne 0 -or $changedPaths.Count -eq 0) {
        return [pscustomobject]@{
            ExactMatch = $false
            RuntimeMatch = $false
            ChangedPaths = @($changedPaths)
        }
    }

    # These files affect audit operation and evidence only. They are read by
    # the next launcher/test run and do not alter the already loaded Brain.
    $runtimeRelevantPaths = @($changedPaths | Where-Object {
        $normalized = ([string]$_).Replace('\\', '/')
        $normalized -notmatch '^(AGENTS\.md|docs/COGNITIVE_HARNESS_AUDIT_METHOD\.md|docs/COGNITIVE_HARNESS_AUDIT_STATUS_[^/]+\.md|docs/COGNITIVE_HARNESS_SCENARIO_MATRIX\.md|scripts/restart_lumina_audit\.ps1|tests/test_brain_api_lifecycle\.py)$'
    })
    return [pscustomobject]@{
        ExactMatch = $false
        RuntimeMatch = ($runtimeRelevantPaths.Count -eq 0)
        ChangedPaths = @($changedPaths)
    }
}

function Test-LuminaReady {
    try {
        $status = Invoke-RestMethod -Uri "http://${apiHost}:${apiPort}/status" -TimeoutSec 4
        $next = Invoke-WebRequest -Uri "http://127.0.0.1:${uiPort}/next/" -TimeoutSec 4 -UseBasicParsing
        if ($next.Content -notmatch '<div\s+id=["'']root["'']\s*>\s*</div>' -or
            $next.Content -notmatch 'src=["'']/next/assets/[^"'']+\.js["'']' -or
            $next.Content -notmatch 'href=["'']/next/assets/[^"'']+\.css["'']') {
            $script:LastReadinessFailure = 'The /next/ document is not the expected React shell.'
            return $null
        }
        $network = Get-LuminaListeners
        if ($network.OwnerIds.Count -ne 1) {
            $script:LastReadinessFailure = "Configured ports have $($network.OwnerIds.Count) distinct owners."
            return $null
        }
        $serverPid = [int]$network.OwnerIds[0]
        $profilePath = Get-AuditProfilePath $serverPid
        if (-not (Test-Path -LiteralPath $profilePath)) {
            $script:LastReadinessFailure = "PID $serverPid has no process-specific module audit profile at $profilePath."
            return $null
        }
        $profile = Get-Content -LiteralPath $profilePath -Raw | ConvertFrom-Json
        if ([int]$profile.pid -ne $serverPid) {
            $script:LastReadinessFailure = "Profile PID $($profile.pid) does not match listener PID $serverPid."
            return $null
        }
        if ([int]$status.audit_runtime.process_id -ne $serverPid) {
            $script:LastReadinessFailure = "Status PID $($status.audit_runtime.process_id) does not match listener PID $serverPid."
            return $null
        }
        if (-not $status.ready -or $next.StatusCode -ne 200) {
            $script:LastReadinessFailure = "Readiness flags disagree: ready=$($status.ready), /next/=$($next.StatusCode)."
            return $null
        }
        $profileCommit = [string]$profile.git_commit
        $revision = Compare-AuditRuntimeRevision $profileCommit
        if (-not $profile.profiling_enabled -or -not $revision.RuntimeMatch) {
            $changed = if ($revision.ChangedPaths.Count) {
                ($revision.ChangedPaths -join ', ')
            } else { 'unknown or untracked revision difference' }
            $script:LastReadinessFailure = "PID $serverPid profile is disabled or runtime-relevant files changed since loaded revision '$profileCommit' (HEAD $repoCommit): $changed."
            return $null
        }
        if ($status.audit_runtime.brain_source_dirty_at_launch -ne $false) {
            $script:LastReadinessFailure = "Brain source dirty state is not verified clean: $($status.audit_runtime.brain_source_dirty_at_launch)."
            return $null
        }
        $script:LastReadinessFailure = 'Ready.'
        return [pscustomobject]@{
            ProcessId = $serverPid
            ProfilePath = $profilePath
            Status = $status
            NextHttpStatus = $next.StatusCode
            Ports = @($network.Listeners | Select-Object -ExpandProperty LocalPort -Unique)
            LoadedGitCommit = $profile.git_commit
            RepositoryGitCommit = $repoCommit
            GitCommitMatchesRepository = [bool]$revision.ExactMatch
            RuntimeCodeMatchesRepository = [bool]$revision.RuntimeMatch
            RevisionChangedPaths = @($revision.ChangedPaths)
        }
    } catch {
        $script:LastReadinessFailure = "$($_.Exception.GetType().Name): $($_.Exception.Message)"
        return $null
    }
}

if ($CheckOnly) {
    $instance = Get-VerifiedAuditInstance
    if (-not $instance) {
        if (-not (Test-PortsFree)) {
            throw 'A configured Lumina port is occupied, but its owner is not visible in this session. Cannot report that Lumina is stopped.'
        }
        Write-Output 'No Lumina audit instance is listening on the configured ports.'
        exit 0
    }
    $ready = Test-LuminaReady
    if (-not $ready) {
        $reason = if ($script:LastReadinessFailure) {
            $script:LastReadinessFailure
        } else {
            'No readiness reason was recorded.'
        }
        throw "Verified audit PID $($instance.ServerPid) failed readiness verification: $reason"
    }
    $ready | ConvertTo-Json -Depth 4
    exit 0
}

# app.py mounts /next only during import. The distribution must therefore be
# complete before the server process starts. A 200 from NiceGUI's fallback is
# not sufficient evidence that the React interface is being served.
Ensure-FrontendDistribution

# Inspect first. Unknown processes on any configured port are never stopped.
$instance = Get-VerifiedAuditInstance -AllowLegacyApp
if ($instance) {
    Write-Output "Gracefully stopping verified Lumina audit PID $($instance.ServerPid)."
    $shutdownCompleteBaseline = Get-ShutdownCompleteCount
    $shutdownProcessIds = @([int]$instance.ServerPid, [int]$instance.WrapperPid)
    if ([int]$instance.LauncherPid -gt 0) { $shutdownProcessIds += [int]$instance.LauncherPid }
    $controlToken = if (Test-Path -LiteralPath $controlTokenPath) {
        (Get-Content -LiteralPath $controlTokenPath -Raw).Trim()
    } else { '' }
    $shutdownScheduled = $false
    if ($controlToken) {
        try {
            $shutdown = Invoke-RestMethod `
                -Uri "http://127.0.0.1:${uiPort}/api/interface/audit/shutdown" `
                -Method Post -Headers @{ 'X-Lumina-Audit-Token' = $controlToken } `
                -TimeoutSec 5
            $shutdownScheduled = [bool]$shutdown.ok
            if (-not $shutdownScheduled) { throw 'Graceful shutdown endpoint returned no confirmation.' }
            Write-Output 'Graceful shutdown scheduled through the loopback audit control endpoint.'
        } catch {
            Write-Warning "Loopback shutdown endpoint unavailable: $($_.Exception.Message)"
        }
    }
    if ($shutdownScheduled) {
        Wait-ForPortsFree -ProcessIds $shutdownProcessIds -ShutdownCompleteBaseline $shutdownCompleteBaseline
    } else {
        Write-Output 'Trying the legacy console control path for an older audit process.'
        if (-not ('LuminaAuditConsoleControl' -as [type])) {
            Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class LuminaAuditConsoleControl {
  [DllImport("kernel32.dll", SetLastError=true)] public static extern bool FreeConsole();
  [DllImport("kernel32.dll", SetLastError=true)] public static extern bool AttachConsole(uint processId);
  [DllImport("kernel32.dll", SetLastError=true)] public static extern bool SetConsoleCtrlHandler(IntPtr handler, bool add);
  [DllImport("kernel32.dll", SetLastError=true)] public static extern bool GenerateConsoleCtrlEvent(uint ctrlEvent, uint processGroupId);
}
'@
        }
        [LuminaAuditConsoleControl]::FreeConsole() | Out-Null
        if (-not [LuminaAuditConsoleControl]::AttachConsole([uint32]$instance.WrapperPid)) {
            throw "Cannot attach to verified console wrapper $($instance.WrapperPid) (Win32 error $([Runtime.InteropServices.Marshal]::GetLastWin32Error())). No process was stopped."
        }
        [LuminaAuditConsoleControl]::SetConsoleCtrlHandler([IntPtr]::Zero, $true) | Out-Null
        $sent = [LuminaAuditConsoleControl]::GenerateConsoleCtrlEvent(1, [uint32]$instance.WrapperPid)
        [LuminaAuditConsoleControl]::FreeConsole() | Out-Null
        if (-not $sent) {
            throw "Ctrl+Break failed for verified wrapper $($instance.WrapperPid) (Win32 error $([Runtime.InteropServices.Marshal]::GetLastWin32Error())). No force-kill was attempted."
        }
        Wait-ForPortsFree -ProcessIds $shutdownProcessIds -ShutdownCompleteBaseline $shutdownCompleteBaseline
    }
} elseif (-not (Test-PortsFree)) {
    throw 'A configured Lumina port remains occupied by an unidentified process; refusing to start a second instance.'
}

New-Item -ItemType Directory -Force -Path (Join-Path $repoRoot 'logs') | Out-Null
$env:LUMINA_MODULE_EXECUTION_AUDIT = '1'
$env:LUMINA_MODULE_AUDIT_OUTPUT = $profileBasePath
$env:LUMINA_AUDIT_GIT_COMMIT = $repoCommit
$env:LUMINA_SKIP_FRONTEND_BUILD = '1'
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$env:LUMINA_AUDIT_SHUTDOWN_TOKEN = New-AuditControlToken

Write-Output 'Starting exactly one audit instance through start.bat.'
$launcher = Start-Process -FilePath $env:ComSpec `
    -ArgumentList @('/d', '/c', 'call start.bat < nul') `
    -WorkingDirectory $repoRoot -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput $stdoutPath -RedirectStandardError $stderrPath
Write-Output "Launcher PID: $($launcher.Id). Waiting up to ${StartupTimeoutSeconds}s for ready=true and /next/ HTTP 200."

$deadline = [DateTime]::UtcNow.AddSeconds($StartupTimeoutSeconds)
do {
    $ready = Test-LuminaReady
    if ($ready) {
        $ready | ConvertTo-Json -Depth 4
        exit 0
    }
    $launcher.Refresh()
    if ($launcher.HasExited) {
        $errorLines = @()
        foreach ($logPath in @($stderrPath, $stdoutPath)) {
            if (Test-Path -LiteralPath $logPath) {
                $errorLines += Get-Content -LiteralPath $logPath -Tail 30 -ErrorAction SilentlyContinue |
                    Where-Object { $_ -match 'ERROR|Error|Traceback|only one usage|Press any key' }
            }
        }
        $tail = if ($errorLines.Count) { $errorLines -join [Environment]::NewLine } else { 'No startup error line was captured.' }
        throw "Audit launcher exited with code $($launcher.ExitCode) before Lumina became ready. No retry or force-kill was attempted.`n$tail"
    }
    Start-Sleep -Seconds 2
} while ([DateTime]::UtcNow -lt $deadline)

$network = Get-LuminaListeners
throw "Lumina did not become HTTP-ready within ${StartupTimeoutSeconds}s. Listener PIDs: $($network.OwnerIds -join ', '). Last readiness check: $script:LastReadinessFailure. No second launch or force-kill was attempted. Inspect $stdoutPath and $stderrPath."

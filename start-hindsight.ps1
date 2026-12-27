# Starts Hindsight API (with embedded background worker + embedded pg0 PostgreSQL) detached via WMI
# so it survives the launching shell exiting.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

$logDir = Join-Path $root 'logs'
$runDir = Join-Path $root 'run'
New-Item -ItemType Directory -Path $logDir, $runDir -Force | Out-Null

$probePy = Join-Path $root '.venv\Scripts\python.exe'
& $probePy -m hindsight_api.http_probe http://127.0.0.1:8888/health 2 2>$null
if ($LASTEXITCODE -eq 0) {
    Write-Host "Hindsight API is already running and healthy on http://127.0.0.1:8888"
} else {

$pythonw = Join-Path $root '.venv\Scripts\pythonw.exe'
$runner = Join-Path $root 'run_server.py'
$cmd = "`"$pythonw`" `"$runner`""

$startup = New-CimInstance -ClassName Win32_ProcessStartup -Property @{ ShowWindow = [uint16]0 } -ClientOnly
$result = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
    CommandLine      = $cmd
    CurrentDirectory = $root
    ProcessStartupInformation = $startup
}
if ($result.ReturnValue -ne 0) {
    throw "Win32_Process.Create failed with ReturnValue $($result.ReturnValue)"
}
$wrapperPid = $result.ProcessId
$wrapperPid | Set-Content (Join-Path $runDir 'api-wrapper.pid') -Encoding ascii
Write-Host "Launched detached wrapper PID $wrapperPid, waiting for /health ..."

$deadline = (Get-Date).AddSeconds(240)
while ((Get-Date) -lt $deadline) {
    Start-Sleep -Seconds 3
    $alive = Get-Process -Id $wrapperPid -ErrorAction SilentlyContinue
    if (-not $alive) {
        Write-Host "Wrapper exited early. Last 60 lines of api-err.log:"
        Get-Content (Join-Path $logDir 'api-err.log') -Tail 60 -ErrorAction SilentlyContinue
        Write-Host "Last 40 lines of api-out.log:"
        Get-Content (Join-Path $logDir 'api-out.log') -Tail 40 -ErrorAction SilentlyContinue
        exit 1
    }
    & $probePy -m hindsight_api.http_probe http://127.0.0.1:8888/health 3 2>$null
    if ($LASTEXITCODE -eq 0) {
        Write-Host "Hindsight API is healthy at http://127.0.0.1:8888 (wrapper PID $wrapperPid)"
        break
    }
}
if ((Get-Date) -ge $deadline) {
    Write-Host "Timed out waiting for /health. Last 60 lines of api-err.log:"
    Get-Content (Join-Path $logDir 'api-err.log') -Tail 60 -ErrorAction SilentlyContinue
    exit 1
}
}

# Start Control Plane UI on 9999 if not already listening
$uiListen = Get-NetTCPConnection -LocalPort 9999 -State Listen -ErrorAction SilentlyContinue
if (-not $uiListen) {
    $pythonw = Join-Path $root '.venv\Scripts\pythonw.exe'
    $uiRunner = Join-Path $root 'run_ui.py'
    $uiCmd = "`"$pythonw`" `"$uiRunner`""
    $startup = New-CimInstance -ClassName Win32_ProcessStartup -Property @{ ShowWindow = [uint16]0 } -ClientOnly
    $uiRes = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
        CommandLine = $uiCmd
        CurrentDirectory = $root
        ProcessStartupInformation = $startup
    }
    if ($uiRes.ReturnValue -eq 0) {
        $uiRes.ProcessId | Set-Content (Join-Path $runDir 'ui-wrapper.pid') -Encoding ascii
        Write-Host "Launched Control Plane UI wrapper PID $($uiRes.ProcessId) on port 9999 (first run downloads npm package)."
    }
}
exit 0

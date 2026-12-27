# Gracefully stops Hindsight UI, API tree and embedded pg0 PostgreSQL.
$root = Split-Path -Parent $MyInvocation.MyCommand.Path

# Stop UI by PID files and by port 9999 listener
foreach ($name in @('ui-child.pid', 'ui-wrapper.pid')) {
    $pidFile = Join-Path $root ("run\" + $name)
    if (Test-Path $pidFile) {
        $procId = [int](Get-Content $pidFile -Raw).Trim()
        if (Get-Process -Id $procId -ErrorAction SilentlyContinue) {
            & taskkill /PID $procId /T /F 2>&1 | Out-Null
        }
        Remove-Item $pidFile -Force -ErrorAction SilentlyContinue
    }
}
$uiConns = Get-NetTCPConnection -LocalPort 9999 -State Listen -ErrorAction SilentlyContinue
foreach ($c in $uiConns) {
    if ($c.OwningProcess -gt 0) { Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue }
}

# Stop API tree
foreach ($name in @('api-child.pid', 'api-wrapper.pid')) {
    $pidFile = Join-Path $root ("run\" + $name)
    if (Test-Path $pidFile) {
        $procId = [int](Get-Content $pidFile -Raw).Trim()
        $proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
        if ($proc) {
            & taskkill /PID $procId /T 2>&1 | Out-Null
            Start-Sleep -Seconds 3
            & taskkill /PID $procId /T /F 2>&1 | Out-Null
        }
        Remove-Item $pidFile -Force -ErrorAction SilentlyContinue
    }
}

# Clean shutdown of embedded PostgreSQL (checkpoint + WAL flush)
$env:PG0_HOME = Join-Path $root 'pg0-home'
$env:PG0_INSTALLATION_DIR = Join-Path $root 'pg0-home\installation'
$py = Join-Path $root '.venv\Scripts\python.exe'
& $py -c "import pg0; pg0.Pg0(name='hindsight').stop()" 2>&1 | Out-Null
Write-Host "Hindsight API, UI and embedded pg0 stop signals sent."

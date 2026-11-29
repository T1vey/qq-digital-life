# Starts the SSH tunnel to the cloud gateway and the local worker; restarts either if it dies.
#   pwsh -NoProfile -File worker\run-worker.ps1
# Started at logon by the scheduled task "qq-digital-life-worker" (see install-worker-task.ps1).
# Logs: %USERPROFILE%\.qq-digital-life\logs\
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$state = Join-Path $env:USERPROFILE '.qq-digital-life'
$logs = Join-Path $state 'logs'
New-Item -ItemType Directory -Force $logs | Out-Null

$ssh = if ($env:QDL_SSH) { $env:QDL_SSH } else { 'C:\Program Files\Git\usr\bin\ssh.exe' }   # Git's ssh: Windows OpenSSH rejects the ACLs on ~/.ssh here
$uv = (Get-Command uv -ErrorAction SilentlyContinue).Source
if (-not $uv) { throw 'uv not found on PATH' }

# Optional: keep the worker's Python environment somewhere else (set QDL_WORKER_VENV).
if ($env:QDL_WORKER_VENV) { $env:UV_PROJECT_ENVIRONMENT = $env:QDL_WORKER_VENV }
$env:GATEWAY_WORKER_TOKEN = (Get-Content (Join-Path $state 'worker-token') -Raw).Trim()
$env:PYTHONUTF8 = '1'

# Host qqtunnel (in ~/.ssh/config) forwards 127.0.0.1:18787 -> gateway; the account can do nothing else.
$tunnelArgs = @('-N', '-o', 'BatchMode=yes', 'qqtunnel')
$workerArgs = @('run', '--project', $root, 'python', '-m', 'worker.worker', '--config', (Join-Path $root 'worker\worker.toml'))

function Start-Logged($file, $arguments, $name) {
    # Start-Process can only overwrite, so keep each run's logs under its own timestamp; prune old ones.
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $out = Join-Path $logs "$name-$stamp.log"
    $err = Join-Path $logs "$name-$stamp.err.log"
    # A log still held open by another process cannot be deleted; that must not stop the script ($ErrorActionPreference
    # is Stop). the old tunnel's log was in use, the script exited and took the worker with it.
    Get-ChildItem $logs -Filter "$name-*.log" | Sort-Object LastWriteTime -Descending | Select-Object -Skip 20 |
        ForEach-Object { Remove-Item $_.FullName -Force -ErrorAction SilentlyContinue }
    Start-Process -FilePath $file -ArgumentList $arguments -WorkingDirectory $root -WindowStyle Hidden `
        -RedirectStandardOutput $out -RedirectStandardError $err -PassThru
}

function Stop-StaleTunnel {
    # Stopping the scheduled task kills this script without running `finally`, so its ssh can outlive it and keep
    # 127.0.0.1:18787. A new tunnel then fails with "Address already in use" over and over.
    # Only an ssh.exe listening on our port is touched.
    $owners = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort 18787 -State Listen -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty OwningProcess -Unique
    foreach ($id in $owners) {
        $p = Get-Process -Id $id -ErrorAction SilentlyContinue
        if ($p -and $p.ProcessName -eq 'ssh' -and (-not $tunnel -or $tunnel.Id -ne $id)) {
            Stop-Process -Id $id -Force -ErrorAction SilentlyContinue
            Start-Sleep 1
        }
    }
}

function Stop-StaleWorker {
    # Same for a worker left over from a killed run: two workers would both poll the gateway.
    Get-CimInstance Win32_Process -Filter "Name = 'uv.exe' OR Name = 'python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like '*-m worker.worker*' -and $_.CommandLine -like "*$root*" } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}

$tunnel = $null
$worker = $null
Stop-StaleWorker
try {
    while ($true) {
        if (-not $tunnel -or $tunnel.HasExited) { Stop-StaleTunnel; $tunnel = Start-Logged $ssh $tunnelArgs 'tunnel'; Start-Sleep 3 }
        if (-not $worker -or $worker.HasExited) { $worker = Start-Logged $uv $workerArgs 'worker' }
        Start-Sleep 10
    }
} finally {
    foreach ($p in @($worker, $tunnel)) { if ($p -and -not $p.HasExited) { taskkill /T /F /PID $p.Id | Out-Null } }
}

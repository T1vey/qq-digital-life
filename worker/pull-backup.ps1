# Pulls the newest MaiBot data backup from the VPS into $env:QDL_BACKUP_DIR (default %USERPROFILE%\.qq-digital-life\backups) (keeps 30).
#   pwsh -NoProfile -File worker\pull-backup.ps1
# The VPS builds the archive at 04:10 every day (/etc/cron.d/qq-digital-life-backup). The ssh account
# "qqbackup" can do one thing only: its key is forced to `cat /opt/qq-digital-life/runtime/backups/latest.tar.gz`.
# Run daily by the scheduled task "qq-digital-life-backup" (see install-backup-task.ps1).
$ErrorActionPreference = 'Stop'
$ssh = if ($env:QDL_SSH) { $env:QDL_SSH } else { 'C:\Program Files\Git\usr\bin\ssh.exe' }   # Git's ssh: Windows OpenSSH rejects the ACLs on ~/.ssh here
$dir = if ($env:QDL_BACKUP_DIR) { $env:QDL_BACKUP_DIR } else { Join-Path $env:USERPROFILE '.qq-digital-life\backups' }
$log = Join-Path $dir 'pull.log'
New-Item -ItemType Directory -Force $dir | Out-Null

$stamp = Get-Date -Format 'yyyyMMdd-HHmm'
$partial = Join-Path $dir "maibot-data-$stamp.partial"
$final = Join-Path $dir "maibot-data-$stamp.tar.gz"
try {
    # Start-Process keeps the bytes binary-clean (PowerShell's > would re-encode them).
    $p = Start-Process -FilePath $ssh -ArgumentList @('-o', 'BatchMode=yes', '-o', 'ConnectTimeout=20', 'qqbackup') `
        -RedirectStandardOutput $partial -RedirectStandardError (Join-Path $dir 'pull.err') -NoNewWindow -Wait -PassThru
    if ($p.ExitCode -ne 0) { throw "ssh exited $($p.ExitCode): $(Get-Content (Join-Path $dir 'pull.err') -Raw)" }
    $bytes = [System.IO.File]::ReadAllBytes($partial)
    if ($bytes.Length -lt 1024 -or $bytes[0] -ne 0x1f -or $bytes[1] -ne 0x8b) { throw "not a gzip archive ($($bytes.Length) bytes)" }
    Move-Item $partial $final -Force
    Get-ChildItem $dir -Filter 'maibot-data-*.tar.gz' | Sort-Object Name -Descending | Select-Object -Skip 30 | Remove-Item -Force
    Add-Content $log "$(Get-Date -Format s) ok $final $($bytes.Length) bytes"
} catch {
    Remove-Item $partial -ErrorAction SilentlyContinue
    Add-Content $log "$(Get-Date -Format s) FAILED $($_.Exception.Message)"
    throw
}

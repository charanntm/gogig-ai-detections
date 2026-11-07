<#
.SYNOPSIS
  Asks the worker to stop cleanly, by writing the stop file.

.DESCRIPTION
  The clean way to stop a scheduled worker. It finishes the analysis it is in
  the middle of, posts that result, and exits -- so no model run is thrown away.
  Compare Stop-ScheduledTask, which calls TerminateProcess and loses whatever
  call was in flight (Windows has no SIGTERM for Python to catch).

  Takes effect within a few seconds when idle, or after the current analysis
  when busy -- which can be minutes with a large model. Nothing is lost either
  way: tasks that were not reached stay awaiting_ai and come back round.

  The worker also refuses to START while the file is there, so this survives a
  reboot: use it before a Windows update, and resume-worker.ps1 afterwards.

.EXAMPLE
  .\stop-worker.ps1
  .\stop-worker.ps1 -Reason "freeing the GPU for a demo"
  .\stop-worker.ps1 -Wait
#>
[CmdletBinding()]
param(
    [string]$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path,
    [string]$Reason = "stopped by $env:USERNAME at $(Get-Date -Format 'yyyy-MM-dd HH:mm')",
    # Block until the worker has actually exited.
    [switch]$Wait,
    [int]$WaitSeconds = 1800,
    [string]$TaskName = "GogigAiWorker"
)

$ErrorActionPreference = "Stop"

# Must match WORKER_STOP_FILE in .env (default logs/STOP).
$stopFile = Join-Path $RepoRoot "logs\STOP"
New-Item -ItemType Directory -Force -Path (Split-Path $stopFile) | Out-Null
Set-Content -Path $stopFile -Value $Reason -Encoding utf8

Write-Host "Wrote $stopFile" -ForegroundColor Yellow
Write-Host "  reason: $Reason"
Write-Host "The worker will finish the analysis in hand and exit, and will not"
Write-Host "start again -- including after a reboot -- until this file is gone."
Write-Host "Resume with: .\deploy\windows\resume-worker.ps1"

if (-not $Wait) { return }

Write-Host ""
Write-Host "Waiting for it to exit (up to $WaitSeconds s)..."
$deadline = (Get-Date).AddSeconds($WaitSeconds)
while ((Get-Date) -lt $deadline) {
    $info = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if (-not $info -or $info.State -ne "Running") {
        Write-Host "Stopped." -ForegroundColor Green
        return
    }
    Start-Sleep -Seconds 5
}
Write-Host "Still running after $WaitSeconds s. It is probably mid-analysis with a" -ForegroundColor Yellow
Write-Host "large model. Check: Get-Content '$RepoRoot\logs\worker.log' -Tail 20"

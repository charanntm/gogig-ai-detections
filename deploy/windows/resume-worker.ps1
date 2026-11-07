<#
.SYNOPSIS
  Removes the stop file so the worker can run again, and starts it now.

.DESCRIPTION
  Undoes stop-worker.ps1. Also re-enables and starts the scheduled task, since
  the usual reason the worker is not running is that it exited on the stop file
  and has been waiting for this.
#>
[CmdletBinding()]
param(
    [string]$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path,
    [string]$TaskName = "GogigAiWorker",
    # Leave the task alone; just clear the stop file.
    [switch]$NoStart
)

$ErrorActionPreference = "Stop"

$stopFile = Join-Path $RepoRoot "logs\STOP"
if (Test-Path $stopFile) {
    Remove-Item $stopFile -Force -Recurse
    Write-Host "Removed $stopFile" -ForegroundColor Green
} else {
    Write-Host "No stop file at $stopFile - nothing to clear."
}

if ($NoStart) { return }

$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if (-not $task) {
    Write-Host "No task named '$TaskName'. Register it with install-startup.ps1," -ForegroundColor Yellow
    Write-Host "or run the worker directly: .venv\Scripts\python -m app.worker"
    return
}

if ($task.State -eq "Disabled") {
    Enable-ScheduledTask -TaskName $TaskName | Out-Null
    Write-Host "Re-enabled '$TaskName'."
}
if ((Get-ScheduledTask -TaskName $TaskName).State -ne "Running") {
    Start-ScheduledTask -TaskName $TaskName
    Write-Host "Started '$TaskName'." -ForegroundColor Green
} else {
    Write-Host "'$TaskName' is already running."
}
Write-Host "Watch it: Get-Content '$RepoRoot\logs\worker.log' -Wait -Tail 20"

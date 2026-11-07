<#
.SYNOPSIS
  Removes the scheduled task created by install-startup.ps1.
.DESCRIPTION
  Stops the task first, so a running worker is shut down rather than orphaned.
  Ollama is left alone -- it has its own autostart from its installer, and this
  script never registered it.
#>
[CmdletBinding()]
param([string]$TaskName = "GogigAiWorker")

$ErrorActionPreference = "Stop"

$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if (-not $task) {
    Write-Host "No task named '$TaskName' - nothing to remove."
    exit 0
}

# SIGTERM-equivalent: the worker finishes the task in hand before exiting (see
# app/worker/loop.request_stop), so this does not abandon an analysis mid-run.
Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
Write-Host "Removed '$TaskName'." -ForegroundColor Green
Write-Host "Ollama's own autostart is untouched; turn it off in its tray icon if you want."

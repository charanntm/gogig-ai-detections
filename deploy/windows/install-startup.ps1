<#
.SYNOPSIS
  Registers the AI worker to start when you log in.

.DESCRIPTION
  Creates one Scheduled Task, "GogigAiWorker", that runs start-worker.ps1 at
  logon. That script waits for Ollama (or starts it) before launching the
  worker, so there is no second task to keep in step.

  AT LOGON, NOT AT BOOT, deliberately. Ollama needs a user session to get at
  the GPU: a task running as SYSTEM before anyone logs in may find no GPU and
  fall back to CPU, or fail outright. If the laptop has to survive an unattended
  reboot, turn on Windows auto-login (netplwiz) so a session exists -- do not
  switch this task to "run whether user is logged on or not".

  Must be run from an ELEVATED PowerShell (Run as administrator).

.EXAMPLE
  .\install-startup.ps1
  .\install-startup.ps1 -TaskName GogigAiWorker -RestartDelayMinutes 5
#>
[CmdletBinding()]
param(
    [string]$TaskName = "GogigAiWorker",
    [string]$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path,
    # Give the desktop, the network and Ollama time to settle before polling.
    [int]$StartupDelayMinutes = 1,
    # The worker loops forever, so an exit is a crash: restart it.
    [int]$RestartDelayMinutes = 2,
    [int]$RestartCount = 999
)

$ErrorActionPreference = "Stop"

if (-not ([Security.Principal.WindowsPrincipal] `
        [Security.Principal.WindowsIdentity]::GetCurrent()
    ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Run this from an elevated PowerShell (Run as administrator)."
}

$script = Join-Path $PSScriptRoot "start-worker.ps1"
if (-not (Test-Path $script)) { throw "start-worker.ps1 not found next to this script." }
if (-not (Test-Path (Join-Path $RepoRoot ".venv\Scripts\python.exe"))) {
    throw "No venv at $RepoRoot\.venv - run 'uv sync' in the repo first."
}
if (-not (Test-Path (Join-Path $RepoRoot ".env"))) {
    throw "No .env at $RepoRoot - copy .env.example and fill in DETECTIONS_BASE_URL/_API_KEY."
}

Write-Host "Repo:  $RepoRoot"
Write-Host "Task:  $TaskName (at logon for $env:USERNAME)"

# -WindowStyle Hidden so nothing flashes up at logon; -NoProfile so a slow or
# broken PowerShell profile cannot stop the worker starting.
$action = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument ("-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden " +
               "-File `"$script`" -RepoRoot `"$RepoRoot`"") `
    -WorkingDirectory $RepoRoot

$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$trigger.Delay = "PT$($StartupDelayMinutes)M"

# Interactive: the task runs inside the logged-in session, which is what gives
# Ollama the GPU. Highest is not needed -- nothing here writes outside the repo.
$principal = New-ScheduledTaskPrincipal `
    -UserId "$env:USERDOMAIN\$env:USERNAME" `
    -LogonType Interactive `
    -RunLevel Limited

$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -RestartInterval (New-TimeSpan -Minutes $RestartDelayMinutes) `
    -RestartCount $RestartCount `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Seconds 0)   # 0 = never kill it
# The worker is meant to run all day; letting Windows stop it when the machine
# looks idle would quietly stop the queue draining.
$settings.IdleSettings.StopOnIdleEnd = $false
$settings.DisallowStartIfOnBatteries = $false

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Principal $principal -Settings $settings `
    -Description "Polls gogig-detections for ai_analysis work and runs it past the local Ollama model." `
    -Force | Out-Null

Write-Host ""
Write-Host "Registered. It will start at your next logon." -ForegroundColor Green
Write-Host "Start it now without rebooting:  Start-ScheduledTask -TaskName $TaskName"
Write-Host "Watch it:                        Get-Content '$RepoRoot\logs\worker.log' -Wait -Tail 20"
Write-Host "If it never starts, read:        $RepoRoot\logs\startup.log"
Write-Host "Remove it:                       .\uninstall-startup.ps1"

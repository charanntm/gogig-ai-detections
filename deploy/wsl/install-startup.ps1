<#
.SYNOPSIS
  Registers a Windows scheduled task that boots the WSL distro at logon.

.DESCRIPTION
  That is the only Windows-side piece needed: once the distro is up, systemd
  inside it starts Ollama and the worker. All the supervision -- restart on
  crash, graceful SIGTERM stop, logging -- is systemd's job, not Task
  Scheduler's.

  AT LOGON, not at boot. The GPU reaches WSL through the Windows driver, and a
  pre-logon session is the case where that can silently fall back to CPU. For
  an unattended reboot, turn on auto-login (netplwiz) so a session exists.

  Run from an ELEVATED PowerShell.
#>
[CmdletBinding()]
param(
    [string]$TaskName = "GogigWslWorker",
    [string]$Distro = "",
    [int]$StartupDelayMinutes = 1
)

$ErrorActionPreference = "Stop"

if (-not ([Security.Principal.WindowsPrincipal] `
        [Security.Principal.WindowsIdentity]::GetCurrent()
    ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Run this from an elevated PowerShell (Run as administrator)."
}

$script = Join-Path $PSScriptRoot "boot-wsl.ps1"
if (-not (Test-Path $script)) { throw "boot-wsl.ps1 not found next to this script." }

if (-not $Distro) {
    $Distro = (wsl.exe -l -q | Where-Object { $_.Trim() } | Select-Object -First 1).Trim()
}
if (-not $Distro) { throw "No WSL distro found. Run: wsl --install" }

# WSL1 has no GPU passthrough at all, so catch it here rather than in a week.
$versions = wsl.exe -l -v
Write-Host "WSL distros:"
Write-Host $versions
if ($versions -match [regex]::Escape($Distro) -and $versions -notmatch "2\s*$") {
    Write-Warning "Check that '$Distro' is WSL version 2 -- version 1 cannot reach the GPU."
}

Write-Host ""
Write-Host "Distro: $Distro"
Write-Host "Task:   $TaskName (at logon for $env:USERNAME)"

$action = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument ("-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden " +
               "-File `"$script`" -Distro `"$Distro`"")

$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$trigger.Delay = "PT$($StartupDelayMinutes)M"

$principal = New-ScheduledTaskPrincipal `
    -UserId "$env:USERDOMAIN\$env:USERNAME" `
    -LogonType Interactive `
    -RunLevel Limited

# No restart settings: this task boots the distro and exits in seconds. It is
# systemd's job to keep the worker alive, not Task Scheduler's -- which is the
# main reason this setup is simpler than the Windows-native one.
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
$settings.DisallowStartIfOnBatteries = $false

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Principal $principal -Settings $settings `
    -Description "Boots the WSL distro at logon so its systemd services (Ollama + the gOGig AI worker) start." `
    -Force | Out-Null

Write-Host ""
Write-Host "Registered." -ForegroundColor Green
Write-Host "Run it now:  Start-ScheduledTask -TaskName $TaskName"
Write-Host "Did it work: Get-Content `"$env:LOCALAPPDATA\gogig-ai-worker\boot.log`" -Tail 10"
Write-Host "Remove it:   Unregister-ScheduledTask -TaskName $TaskName -Confirm:`$false"

<#
.SYNOPSIS
  Boots the WSL distro so its systemd services (Ollama, the worker) come up.

.DESCRIPTION
  WSL does not start on its own when Windows boots -- something has to touch it.
  This runs one trivial command in the distro, which is enough: systemd becomes
  PID 1 and brings up everything that is `enable`d, and the distro then stays
  running because systemd keeps running.

  Registered at logon by install-startup.ps1. Safe to run by hand.
#>
[CmdletBinding()]
param(
    [string]$Distro = "",
    [string]$LogFile = (Join-Path $env:LOCALAPPDATA "gogig-ai-worker\boot.log")
)

$ErrorActionPreference = "Continue"
New-Item -ItemType Directory -Force -Path (Split-Path $LogFile) | Out-Null

function Write-Boot([string]$Message) {
    $line = "{0} {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Message
    Write-Host $line
    Add-Content -Path $LogFile -Value $line -Encoding utf8
}

if (-not $Distro) {
    # -l -q lists installed distros; the first is the default one.
    $Distro = (wsl.exe -l -q | Where-Object { $_.Trim() } | Select-Object -First 1).Trim()
}
if (-not $Distro) {
    Write-Boot "ERROR: no WSL distro found. Run: wsl --install"
    exit 1
}

Write-Boot "booting WSL distro '$Distro'"
# -- true just needs the distro up; systemd does the rest.
wsl.exe -d $Distro -- /bin/true 2>&1 | ForEach-Object { Write-Boot $_ }

# Report what actually came up, so boot.log answers "did it start?" on its own
# rather than needing someone to go into WSL and check.
$worker = (wsl.exe -d $Distro -- systemctl is-active gogig-ai-worker.service 2>&1) -join ""
$ollama = (wsl.exe -d $Distro -- systemctl is-active ollama.service 2>&1) -join ""
Write-Boot "ollama.service=$ollama gogig-ai-worker.service=$worker"

if ($worker -notmatch "^active") {
    Write-Boot "the worker is not active. Check inside WSL:"
    Write-Boot "  journalctl -u gogig-ai-worker -n 50 --no-pager"
    Write-Boot "  ls -l <repo>/logs/STOP   # a stop file keeps it deliberately down"
}

<#
.SYNOPSIS
  Launches the AI worker, after making sure Ollama is answering.

.DESCRIPTION
  Registered by install-startup.ps1 as a Scheduled Task that runs at logon.
  Run it by hand first to check the setup before trusting it to the scheduler.

  Why it waits for Ollama rather than starting it: the Ollama Windows installer
  already adds itself to startup, and a second `ollama serve` would just fail
  on port 11434 being taken. So this polls for the API first and only starts a
  server itself if nothing answers within the timeout -- which also covers the
  case where someone turned Ollama's own autostart off.

  Ollama needs a logged-in user session to see the GPU, which is why the task
  triggers at logon rather than at boot. See README.md.
#>
[CmdletBinding()]
param(
    # Repo root. Defaults to two levels up from this script.
    [string]$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path,
    [string]$OllamaUrl = "http://127.0.0.1:11434",
    # How long to wait for Ollama at startup. Generous: on a cold boot the
    # service, the GPU driver and the disk are all contending at once.
    [int]$OllamaWaitSeconds = 180,
    # Passed through to the worker, e.g. -WorkerArgs '--once','-v'
    [string[]]$WorkerArgs = @()
)

$ErrorActionPreference = "Stop"
Set-Location $RepoRoot

# Its own log, separate from the worker's: if Python never starts (a missing
# venv, a bad path) the worker's own log is never created and there would be
# nothing at all to read.
$bootLog = Join-Path $RepoRoot "logs\startup.log"
New-Item -ItemType Directory -Force -Path (Split-Path $bootLog) | Out-Null

function Write-Boot([string]$Message) {
    $line = "{0} {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Message
    Write-Host $line
    Add-Content -Path $bootLog -Value $line -Encoding utf8
}

function Test-Ollama {
    try {
        Invoke-RestMethod -Uri "$OllamaUrl/api/tags" -TimeoutSec 5 | Out-Null
        return $true
    } catch {
        return $false
    }
}

Write-Boot "--- start-worker.ps1 in $RepoRoot ---"

$python = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Boot "ERROR: no venv at $python. Run: uv sync  (or python -m venv .venv)"
    exit 1
}
if (-not (Test-Path (Join-Path $RepoRoot ".env"))) {
    Write-Boot "ERROR: no .env in $RepoRoot. Copy .env.example and fill in DETECTIONS_*."
    exit 1
}

if (Test-Ollama) {
    Write-Boot "ollama is already answering on $OllamaUrl"
} else {
    $ollama = Get-Command ollama -ErrorAction SilentlyContinue
    if (-not $ollama) {
        $guess = Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe"
        if (Test-Path $guess) { $ollama = @{ Source = $guess } }
    }
    if (-not $ollama) {
        Write-Boot "ERROR: ollama is not answering and the binary was not found."
        Write-Boot "Install it from https://ollama.com/download, then re-run this."
        exit 1
    }

    Write-Boot "ollama not answering; starting '$($ollama.Source) serve'"
    # Hidden so a logon-triggered task does not flash a console window.
    Start-Process -FilePath $ollama.Source -ArgumentList "serve" -WindowStyle Hidden

    $deadline = (Get-Date).AddSeconds($OllamaWaitSeconds)
    while (-not (Test-Ollama)) {
        if ((Get-Date) -gt $deadline) {
            Write-Boot "ERROR: ollama did not answer within $OllamaWaitSeconds s"
            exit 1
        }
        Start-Sleep -Seconds 3
    }
    Write-Boot "ollama came up"
}

Write-Boot "starting the worker: $python -m app.worker $($WorkerArgs -join ' ')"
# & so the task's exit code is the worker's, which is what Scheduled Tasks
# restarts on.
& $python -m app.worker @WorkerArgs
$code = $LASTEXITCODE
Write-Boot "worker exited with $code"
exit $code

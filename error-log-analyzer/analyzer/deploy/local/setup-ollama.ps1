<#
.SYNOPSIS
  Install Ollama for the current user (no admin), download a model and load it into memory.

.DESCRIPTION
  The analyzer uses Ollama as its last-resort model, with minimal privilege: it only writes root-cause
  explanations from evidence that was already masked, and never gets tools or live log access.
  Ollama listens on 127.0.0.1 only. Safe to run again: each step is skipped when already done.

.EXAMPLE
  .\deploy\local\setup-ollama.ps1                       # llama3.1:8b (needs about 8 GB free RAM)
  .\deploy\local\setup-ollama.ps1 -Model llama3.2:3b    # smaller model for 8 GB laptops
#>
param(
  [string] $Model = "llama3.1:8b",
  [string] $KeepAlive = "60m"
)
$ErrorActionPreference = "Stop"
$Api = "http://127.0.0.1:11434"

function Find-Ollama {
  $cmd = Get-Command ollama -ErrorAction SilentlyContinue
  if ($cmd) { return $cmd.Source }
  $exe = Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe"
  if (Test-Path $exe) { return $exe }
  return $null
}
function Test-Api { try { Invoke-RestMethod "$Api/api/version" -TimeoutSec 3 | Out-Null; $true } catch { $false } }

# 1. Install (per user, no admin rights)
$ollama = Find-Ollama
if (-not $ollama) {
  Write-Host "Installing Ollama for this user..."
  if (Get-Command winget -ErrorAction SilentlyContinue) {
    winget install --id Ollama.Ollama -e --silent --accept-package-agreements --accept-source-agreements | Out-Host
  }
  $ollama = Find-Ollama
  if (-not $ollama) {
    $setup = Join-Path $env:TEMP "OllamaSetup.exe"
    Write-Host "Downloading the Ollama installer..."
    Invoke-WebRequest "https://ollama.com/download/OllamaSetup.exe" -OutFile $setup -UseBasicParsing
    Start-Process $setup -ArgumentList "/VERYSILENT", "/NORESTART", "/SUPPRESSMSGBOXES" -Wait
    $ollama = Find-Ollama
  }
  if (-not $ollama) { throw "Ollama did not install. Install it from https://ollama.com/download and run this again." }
}
Write-Host "[ok] Ollama: $ollama"

# 2. Keep it local and keep the model loaded between calls
if ($env:OLLAMA_HOST -and $env:OLLAMA_HOST -match "0\.0\.0\.0") {
  Write-Warning "OLLAMA_HOST=$($env:OLLAMA_HOST) exposes Ollama to your network. Remove it to keep it on 127.0.0.1."
}
if ([Environment]::GetEnvironmentVariable("OLLAMA_KEEP_ALIVE", "User") -ne $KeepAlive) {
  [Environment]::SetEnvironmentVariable("OLLAMA_KEEP_ALIVE", $KeepAlive, "User")
  $env:OLLAMA_KEEP_ALIVE = $KeepAlive
}

# 3. Make sure the server is running
if (-not (Test-Api)) {
  Write-Host "Starting the Ollama server..."
  Start-Process $ollama -ArgumentList "serve" -WindowStyle Hidden
  $deadline = (Get-Date).AddSeconds(30)
  while (-not (Test-Api) -and (Get-Date) -lt $deadline) { Start-Sleep -Seconds 1 }
  if (-not (Test-Api)) { throw "Ollama server did not start on $Api. Open the Ollama app once, then run this again." }
}
Write-Host "[ok] Ollama server on $Api"

# 4. Download the model (skipped if already there)
$freeGb = [math]::Round((Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory / 1MB, 1)
if ($Model -like "llama3.1:8b*" -and $freeGb -lt 7) {
  Write-Warning "Only $freeGb GB RAM free. If loading is slow, rerun with -Model llama3.2:3b."
}
$have = (Invoke-RestMethod "$Api/api/tags").models | ForEach-Object { $_.name }
if ($have -notcontains $Model -and $have -notcontains "${Model}:latest") {
  Write-Host "Downloading $Model (several GB the first time)..."
  & $ollama pull $Model
  if ($LASTEXITCODE -ne 0) { throw "ollama pull $Model failed." }
}
Write-Host "[ok] Model $Model downloaded"

# 5. Load it into memory now, so the first analysis does not wait
Write-Host "Loading $Model into memory..."
$body = @{ model = $Model; prompt = "Reply with OK."; stream = $false; keep_alive = $KeepAlive } | ConvertTo-Json
$reply = Invoke-RestMethod "$Api/api/generate" -Method Post -Body $body -ContentType "application/json" -TimeoutSec 600
Write-Host "[ok] $Model answered: $($reply.response.Trim())"
(Invoke-RestMethod "$Api/api/ps").models | Select-Object name, size_vram, expires_at | Format-Table | Out-Host
Write-Host "Next: python -m error_log_analyzer configure-llm --ollama-model $Model"

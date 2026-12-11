<#
.SYNOPSIS
  Start the TCS AI-Driven Application Error Log Analyzer on a Windows laptop.

.EXAMPLE
  .\deploy\local\start-demo.ps1 -Mode sample    # sample-data demo, no Docker, no network
  .\deploy\local\start-demo.ps1 -Mode live      # live demo: generator writes log files, analyzer tails them
  .\deploy\local\start-demo.ps1 -Mode docker    # live demo through Splunk, Elasticsearch and Loki in Docker
#>
param(
  [ValidateSet("sample", "live", "docker")] [string] $Mode = "sample",
  [switch] $NoBrowser,
  [switch] $SkipInstall
)
$ErrorActionPreference = "Stop"
$Root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
Set-Location $Root

# 1. Python 3.11+ in a local virtual environment
if (-not (Test-Path ".venv\Scripts\python.exe")) {
  $py = Get-Command py -ErrorAction SilentlyContinue
  if ($py) { & py -3.12 -m venv .venv 2>$null; if ($LASTEXITCODE -ne 0) { & py -3 -m venv .venv } }
  else { & python -m venv .venv }
}
$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not $SkipInstall) {
  & $Python -m pip install --upgrade pip --quiet
  & $Python -m pip install -r requirements.txt --quiet
  if ($LASTEXITCODE -ne 0) { throw "pip install failed. Behind a proxy? Set HTTPS_PROXY first." }
}

# 2. Optional: log platforms in Docker
$cmdArgs = @()
if ($Mode -eq "docker") {
  if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { throw "Docker Desktop is not installed or not on PATH." }
  docker compose -f deploy\local\docker-compose.yml up -d
  Write-Host "Waiting for Elasticsearch, Splunk and Loki (Splunk takes 1-2 minutes the first time)..."
  $deadline = (Get-Date).AddMinutes(5)
  $ready = @{ es = $false; splunk = $false; loki = $false }
  while ((Get-Date) -lt $deadline -and ($ready.Values -contains $false)) {
    try { Invoke-WebRequest -UseBasicParsing http://127.0.0.1:9200 -TimeoutSec 2 -ErrorAction Stop | Out-Null; $ready.es = $true }
    catch { if ($_.Exception.Response -and [int]$_.Exception.Response.StatusCode -eq 401) { $ready.es = $true } }
    try { Invoke-WebRequest -UseBasicParsing http://127.0.0.1:3100/ready -TimeoutSec 2 -ErrorAction Stop | Out-Null; $ready.loki = $true } catch {}
    # HEC uses HTTPS with Splunk's self-signed certificate; curl.exe ships with Windows 10 and 11
    try { $code = & curl.exe -sk -o NUL -w "%{http_code}" --max-time 2 https://127.0.0.1:8088/services/collector/health; if ($code -eq "200") { $ready.splunk = $true } } catch {}
    Start-Sleep -Seconds 3
  }
  if ($ready.Values -contains $false) { Write-Warning "Not all platforms are ready: $($ready | Out-String). Continuing anyway." }
  $cmdArgs = @("demo", "--docker")
} elseif ($Mode -eq "live") {
  $cmdArgs = @("demo")
} else {
  $cmdArgs = @("sample")
}
if ($NoBrowser) { $cmdArgs += "--no-browser" }

# 3. Run generator (live modes), API and UI. Ctrl+C stops everything.
& $Python -m error_log_analyzer @cmdArgs

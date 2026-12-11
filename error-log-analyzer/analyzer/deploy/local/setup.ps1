<#
.SYNOPSIS
  One-shot setup on a Windows laptop: Python packages, API keys, Ollama + model, model chain, connection check.

.EXAMPLE
  .\deploy\local\setup.ps1                              # everything
  .\deploy\local\setup.ps1 -SkipOllama                  # gateway + Claude only
  .\deploy\local\setup.ps1 -OllamaModel llama3.2:3b     # smaller local model
#>
param(
  [string] $OllamaModel = "llama3.1:8b",
  [switch] $SkipOllama,
  [switch] $SkipKeys
)
$ErrorActionPreference = "Stop"
$Root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
Set-Location $Root

Write-Host "== 1/5 Python environment"
if (-not (Test-Path ".venv\Scripts\python.exe")) {
  if (Get-Command py -ErrorAction SilentlyContinue) { & py -3 -m venv .venv } else { & python -m venv .venv }
}
$Python = Join-Path $Root ".venv\Scripts\python.exe"
& $Python -m pip install --upgrade pip --quiet
& $Python -m pip install -r requirements.txt --quiet
if ($LASTEXITCODE -ne 0) { throw "pip install failed. Behind a proxy? Set HTTPS_PROXY first." }

Write-Host "== 2/5 API keys"
if (-not $SkipKeys) { & (Join-Path $PSScriptRoot "setup-keys.ps1") }

$order = "genailab,claude,ollama"
Write-Host "== 3/5 Local model (Ollama)"
if ($SkipOllama) { $order = "genailab,claude" } else { & (Join-Path $PSScriptRoot "setup-ollama.ps1") -Model $OllamaModel }

Write-Host "== 4/5 Model chain"
& $Python -m error_log_analyzer configure-llm --order $order --ollama-model $OllamaModel

Write-Host "== 5/5 Connection check"
& $Python -m error_log_analyzer check
Write-Host "Done. Start the demo with: .\deploy\local\start-demo.ps1 -Mode sample"

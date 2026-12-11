<#
.SYNOPSIS
  Save the model API keys as your Windows user environment variables. Keys are typed hidden and never
  written to a file, printed or logged; config files only reference them as ${VAR}.

.EXAMPLE
  .\deploy\local\setup-keys.ps1             # asks for each key; press Enter to keep the current one
#>
$ErrorActionPreference = "Stop"
$keys = [ordered]@{
  "ELA_GENAILAB_API_KEY" = "GenAI Lab gateway key (first model)"
  "ANTHROPIC_API_KEY"    = "Claude API key (fallback model)"
}
foreach ($name in $keys.Keys) {
  $current = [Environment]::GetEnvironmentVariable($name, "User")
  $state = if ($current) { "set" } else { "not set" }
  $secure = Read-Host "$($keys[$name]) - $name is $state. Paste a new key, or press Enter to keep it" -AsSecureString
  $plain = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure))
  $plain = $plain.Trim()   # a stray space at the end of a pasted key makes the gateway refuse it
  if ($plain) {
    [Environment]::SetEnvironmentVariable($name, $plain, "User")
    Set-Item "env:$name" $plain
    Write-Host "[ok] $name saved for your user"
  } else {
    Write-Host "[--] $name unchanged ($state)"
  }
  $plain = $null
}
Write-Host "Open a new terminal (or restart VS Code) so other programs see the keys."

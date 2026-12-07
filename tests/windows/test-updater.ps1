$ErrorActionPreference='Stop'
foreach ($script in @('install-agent.ps1','upgrade-agent.ps1','uninstall-agent.ps1','enable-auto-update.ps1','auto-update-agent.ps1','updater-common.ps1')) {
  $tokens=$null; $errors=$null
  [System.Management.Automation.Language.Parser]::ParseFile((Join-Path $PSScriptRoot ('../../windows/'+$script)),[ref]$tokens,[ref]$errors) | Out-Null
  if ($errors.Count -ne 0) { throw ($errors | Out-String) }
}
. (Join-Path $PSScriptRoot '../../windows/updater-common.ps1')
function Assert-Throws([scriptblock]$Action) { $threw=$false; try { & $Action | Out-Null } catch { $threw=$true }; if (!$threw) { throw 'Expected rejection.' } }
if ((ConvertTo-StableVersion 'v1.10.0') -le (ConvertTo-StableVersion 'v1.9.9')) { throw 'Version ordering failed.' }
foreach ($bad in @('v1.2.0-rc1','v01.2.0','1.2.0','v1.2.0/../x','v1.2.0.1')) { Assert-Throws { ConvertTo-StableVersion $bad } }
$root=Join-Path ([IO.Path]::GetTempPath()) ('gateway-updater-test-'+[guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $root | Out-Null
try {
  Add-Type -AssemblyName System.IO.Compression.FileSystem
  $source=Join-Path $root 'source'; $agent=Join-Path $source 'agent'
  New-Item -ItemType Directory -Path $agent -Force | Out-Null
  Set-Content -LiteralPath (Join-Path $agent 'release-version.txt') -Value 'v1.2.0' -Encoding ascii
  Set-Content -LiteralPath (Join-Path $agent 'LocalFirstAiGateway.Agent.exe') -Value 'test fixture, not executable'
  $archive=Join-Path $root 'valid.zip'; [IO.Compression.ZipFile]::CreateFromDirectory($source,$archive)
  $sum=Join-Path $root 'valid.sha256'; $hash=(Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash
  Set-Content -LiteralPath $sum -Value "$hash  local-first-ai-gateway-windows-x64.zip" -Encoding ascii
  Test-ReleaseHash $archive $sum
  $out=Expand-VerifiedAgent $archive (Join-Path $root 'out') 'v1.2.0'
  if ((Read-AgentVersion $out) -ne 'v1.2.0') { throw 'Marker validation failed.' }
  Assert-Throws { Expand-VerifiedAgent $archive (Join-Path $root 'wrong-tag') 'v1.2.1' }
  Set-Content -LiteralPath $sum -Value (('0'*64)+'  local-first-ai-gateway-windows-x64.zip') -Encoding ascii
  Assert-Throws { Test-ReleaseHash $archive $sum }
  $unsafe=Join-Path $root 'unsafe.zip'
  $zip=[IO.Compression.ZipFile]::Open($unsafe,[IO.Compression.ZipArchiveMode]::Create)
  try { $null=$zip.CreateEntry('../escape.exe') } finally { $zip.Dispose() }
  Assert-Throws { Expand-VerifiedAgent $unsafe (Join-Path $root 'unsafe') 'v1.2.0' }
  Write-Host 'Windows stable-version, checksum, release marker and ZIP traversal tests passed.'
} finally { Remove-Item -LiteralPath $root -Recurse -Force }

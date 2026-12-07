$ErrorActionPreference='Stop'
foreach ($script in @('install-agent.ps1','upgrade-agent.ps1','uninstall-agent.ps1','enable-auto-update.ps1','auto-update-agent.ps1','updater-common.ps1','updater-task.ps1','update-worker.ps1','release-signature.ps1')) {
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
  $runtimeSource=Join-Path $root 'runtime-source'; New-Item -ItemType Directory -Path $runtimeSource | Out-Null
  foreach ($name in @('update-worker.ps1','upgrade-agent.ps1','updater-common.ps1')) { Set-Content -LiteralPath (Join-Path $runtimeSource $name) -Value '# fixture' -Encoding ascii }
  $a=Stage-UpdaterRuntime $runtimeSource $root 'v1.3.1'; Select-UpdaterRuntime $root $a
  if ((Get-Content -LiteralPath (Join-Path $root 'runtime-current.txt') -Raw) -cne $a) { throw 'Initial runtime pointer failed.' }
  $b=Stage-UpdaterRuntime $runtimeSource $root 'v1.3.2'; Select-UpdaterRuntime $root $b
  if ((Get-Content -LiteralPath (Join-Path $root 'runtime-current.txt') -Raw) -cne $b -or !(Test-Path -LiteralPath (Join-Path $root $a))) { throw 'Runtime pointer promotion/backup failed.' }
  Assert-Throws { Select-UpdaterRuntime $root '../outside' }
  . (Join-Path $PSScriptRoot '../../windows/updater-task.ps1')
  $taskName='GatewayUpdaterTest-'+[guid]::NewGuid().ToString('N')
  $marker=Join-Path $root 'system.txt'
  $fixture=Join-Path $root 'task-fixture.ps1'
  Set-Content -LiteralPath $fixture -Encoding ascii -Value ('[Security.Principal.WindowsIdentity]::GetCurrent().IsSystem | Set-Content -LiteralPath "'+$marker+'"')
  $xml=New-UpdaterTaskXml $root ('-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "'+$fixture+'"')
  try {
    Register-ScheduledTask -TaskName $taskName -Xml $xml -User "SYSTEM" -Force | Out-Null
    Start-ScheduledTask -TaskName $taskName
    for ($i=0; $i -lt 30 -and !(Test-Path -LiteralPath $marker); $i++) { Start-Sleep -Seconds 1 }
    if (!(Test-Path -LiteralPath $marker) -or (Get-Content -LiteralPath $marker -Raw).Trim() -ne 'True') { throw 'Scheduled task did not run as SYSTEM.' }
  } finally { Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue }
  Write-Host 'Windows stable-version, checksum, ZIP traversal, runtime promotion and actual task registration tests passed.' 
} finally { Remove-Item -LiteralPath $root -Recurse -Force }

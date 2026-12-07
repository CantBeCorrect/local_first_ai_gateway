# One-time elevated bootstrap from a verified release; the scheduled task runs only protected copies.
[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$PublicCertificate,[Parameter(Mandatory=$true)][string]$ExpectedSha256)
$ErrorActionPreference='Stop'
$principal=[Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if (!$principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Run elevated PowerShell.' }
. (Join-Path $PSScriptRoot 'updater-common.ps1')
$base=Join-Path $env:ProgramData 'LocalFirstAiGatewayAgent'
$dest=Join-Path $base 'updater'
$bin=Join-Path $env:ProgramFiles 'LocalFirstAiGateway\agent'
$version=Read-AgentVersion $bin
$sourceVersion=Read-AgentVersion (Join-Path $PSScriptRoot 'agent')
if ($sourceVersion -cne $version) { throw 'Bootstrap release must match installed agent version.' }
$PublicCertificate=(Resolve-Path -LiteralPath $PublicCertificate).Path
if ($ExpectedSha256 -notmatch '^[a-fA-F0-9]{64}$' -or (Get-FileHash -LiteralPath $PublicCertificate -Algorithm SHA256).Hash -ine $ExpectedSha256) { throw 'Public certificate fingerprint mismatch.' }
$cert=[Security.Cryptography.X509Certificates.X509Certificate2]::new([IO.File]::ReadAllBytes($PublicCertificate))
$rsa=[Security.Cryptography.X509Certificates.RSACertificateExtensions]::GetRSAPublicKey($cert)
try { if (!$rsa -or $rsa.KeySize -lt 2048 -or $cert.HasPrivateKey) { throw 'Expected public RSA certificate.' } } finally { if ($rsa) { $rsa.Dispose() }; $cert.Dispose() }
if ((Get-Item -LiteralPath $base -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Unsafe agent data directory.' }
$taskName='LocalFirstAiGatewayUpdater'
$task=Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($task -and $task.State -ne 'Disabled') { throw 'Disable the existing updater task and wait for its current run to finish before refreshing the bootstrap.' }
if (Test-Path -LiteralPath $dest) {
  if ((Get-Item -LiteralPath $dest -Force).Attributes -band [IO.FileAttributes]::ReparsePoint -or (Get-ChildItem -LiteralPath $dest -Recurse -Force -Attributes ReparsePoint | Select-Object -First 1)) { throw 'Unsafe updater directory.' }
  if (Test-Path -LiteralPath (Join-Path $dest 'pending.json')) { throw 'An update reservation requires recovery first.' }
} else { New-Item -ItemType Directory -Path $dest | Out-Null }
# The agent data directory was created by the original installer with SYSTEM/admin-only ACLs.
& icacls.exe $dest /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Unable to protect updater directory.' }
# Refuse unexpected allow ACEs rather than leaving a standard-user-writable SYSTEM script.
foreach ($path in @($base,$dest)) {
  foreach ($ace in (Get-Acl -LiteralPath $path).GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])) {
    if ($ace.AccessControlType -eq 'Allow' -and $ace.IdentityReference.Value -notin @('S-1-5-18','S-1-5-32-544')) { throw "Unexpected ACL on $path; inspect before enabling." }
  }
}
$updateLock=[IO.File]::Open((Join-Path $dest 'update.lock'),[IO.FileMode]::OpenOrCreate,[IO.FileAccess]::ReadWrite,[IO.FileShare]::None)
try {
if (Test-Path -LiteralPath (Join-Path $dest 'pending.json')) { throw 'An update reservation requires recovery first.' }
$existingPin=Join-Path $dest 'release-public.cer'
if ((Test-Path -LiteralPath $existingPin) -and (Get-FileHash -LiteralPath $existingPin -Algorithm SHA256).Hash -ine $ExpectedSha256) { throw 'Existing trust anchor differs. Perform independent manual rotation.' }
foreach ($script in @('auto-update-agent.ps1','release-signature.ps1')) {
  $file=Join-Path $dest $script
  # Re-create inherited ACLs on the protected destination; never preserve source ACLs.
  if (Test-Path -LiteralPath $file) { Remove-Item -LiteralPath $file -Force }
  Copy-Item -LiteralPath (Join-Path $PSScriptRoot $script) -Destination $file
}
$pin=Join-Path $dest 'release-public.cer'
if (Test-Path -LiteralPath $pin) {
  if ((Get-FileHash -LiteralPath $pin -Algorithm SHA256).Hash -ine $ExpectedSha256) { throw 'Existing trust anchor differs. Perform independent manual rotation.' }
} else { Copy-Item -LiteralPath $PublicCertificate -Destination $pin }
$runtime=Stage-UpdaterRuntime $PSScriptRoot $dest $version
Select-UpdaterRuntime $dest $runtime
if ((Get-FileHash -LiteralPath $pin -Algorithm SHA256).Hash -ine $ExpectedSha256) { throw 'Copied certificate fingerprint mismatch.' }
 . (Join-Path $PSScriptRoot 'updater-task.ps1')
$xml=New-UpdaterTaskXml $dest ('-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "'+(Join-Path $dest 'auto-update-agent.ps1')+'"')
Register-ScheduledTask -TaskName $taskName -Xml $xml -User "SYSTEM" -Force | Out-Null
} finally { $updateLock.Dispose() }
Start-ScheduledTask -TaskName $taskName
Write-Host "Windows updater enabled: on boot, resume, and every 15 minutes while awake. Log: $dest\updater.log"

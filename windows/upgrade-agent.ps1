# Run from a verified, extracted Windows release as Administrator. Existing installation only.
[CmdletBinding()]
param(
  [Parameter(Mandatory=$true)][string]$LocalModel,
  [Parameter(Mandatory=$true)][switch]$ConfirmIdle,
  [string]$SourceDirectory,
  [switch]$ValidateOnly,
  [switch]$ValidateNative,
  [switch]$Standalone,
  [switch]$AutomaticReservation,
  [scriptblock]$PostStartValidation
)
$ErrorActionPreference = 'Stop'
$principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if (!$principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Run elevated PowerShell.' }
if (!$ConfirmIdle) { throw 'Disable restoration, drain all inference and confirm the gateway and desktop are idle first.' }
$agentName='LocalFirstAiGatewayAgent'; $ollamaName='LocalFirstAiGatewayOllama'; $virtual="NT SERVICE\$ollamaName"
$base=Join-Path $env:ProgramFiles 'LocalFirstAiGateway'
$bin=Join-Path $base 'agent'; $source=if ($SourceDirectory) { $SourceDirectory } else { Join-Path $PSScriptRoot 'agent' }
$task=Get-ScheduledTask -TaskName 'LocalFirstAiGatewayUpdater' -ErrorAction SilentlyContinue
if (!$AutomaticReservation -and !$ValidateOnly -and $task -and $task.State -ne 'Disabled') { throw 'Disable the Windows updater task and wait for it to finish before a manual upgrade.' }
$updateLock=$null
if (!$AutomaticReservation -and !$ValidateOnly -and $task) {
  $updaterDir=Join-Path $env:ProgramData 'LocalFirstAiGatewayAgent\updater'
  if (Test-Path -LiteralPath (Join-Path $updaterDir 'pending.json')) { throw 'Recover the existing updater reservation before manual upgrade.' }
  $updateLock=[IO.File]::Open((Join-Path $updaterDir 'update.lock'),[IO.FileMode]::OpenOrCreate,[IO.FileAccess]::ReadWrite,[IO.FileShare]::None)
}
try {
if ($updateLock -and (Test-Path -LiteralPath (Join-Path $updaterDir 'pending.json'))) { throw 'Recover the existing updater reservation before manual upgrade.' }
$exe=Join-Path $bin 'LocalFirstAiGateway.Agent.exe' 
$configPath=Join-Path $env:ProgramData 'LocalFirstAiGatewayOllama\ollama.json'
$config=Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json
$convertToNative=$Standalone -and !!$config.ollamaExecutable
if ($convertToNative -and ($ValidateOnly -or $AutomaticReservation)) { throw 'Standalone conversion requires a manual upgrade.' }
if ((!$config.ollamaExecutable -or $Standalone) -and !$ValidateOnly -and !(Test-Path -LiteralPath (Join-Path $source 'native\lfag-native.exe') -PathType Leaf)) { throw 'Native worker missing from release.' }
$nativeHeaders=@{}
function Initialize-NativeAuth {
  $cfg=Get-Content -LiteralPath (Join-Path $env:ProgramData 'LocalFirstAiGatewayAgent\agent.json') -Raw | ConvertFrom-Json
  if ($cfg.token.Length -lt 32) { throw 'Invalid pairing token.' }
  $sha=[Security.Cryptography.SHA256]::Create()
  try {
    $key=$sha.ComputeHash([Text.Encoding]::UTF8.GetBytes('lfag-native-v1|'+$cfg.token))
    $nativeHeaders.Authorization='Bearer '+[Convert]::ToBase64String($key)
    if ($convertToNative) {
      $verifierPath=Join-Path $env:ProgramData 'LocalFirstAiGatewayOllama\native.key'
      if (!(Test-Path -LiteralPath $verifierPath)) { [IO.File]::WriteAllBytes($verifierPath,$sha.ComputeHash($key)) }
    }
  } finally { $sha.Dispose() }
}
if ((!$ValidateOnly -and !(Test-Path -LiteralPath (Join-Path $source 'LocalFirstAiGateway.Agent.exe') -PathType Leaf)) -or !(Test-Path -LiteralPath $exe -PathType Leaf)) { throw 'Expected existing installation and extracted release agent directory.' }
$checkPaths=@($base,$bin)
if (!$ValidateOnly) { $checkPaths+=@($source) }
foreach ($path in $checkPaths) {
  if ((Get-Item -LiteralPath $path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Refusing reparse point: $path" }
}
if (!$ValidateOnly -and (Get-ChildItem -LiteralPath $source -Force -Recurse -Attributes ReparsePoint | Select-Object -First 1)) { throw 'Refusing reparse points in release binaries.' }
$agent=Get-CimInstance Win32_Service -Filter "Name='$agentName'"
$ollama=Get-CimInstance Win32_Service -Filter "Name='$ollamaName'"
if ($agent.StartName -ne 'LocalSystem' -or $ollama.StartName -ne $virtual -or $agent.PathName -ne ('"'+$exe+'"') -or $ollama.PathName -ne ('"'+$exe+'" --ollama-service')) { throw 'Unexpected service configuration; do not overwrite it.' }
if ($agent.State -ne 'Running' -or $ollama.State -ne 'Running') { throw 'Both existing services must be running and healthy before this upgrade.' }
$listen=[Net.IPAddress]::Parse($config.listenAddress)
if ($listen.AddressFamily -ne [Net.Sockets.AddressFamily]::InterNetwork -or $listen.Equals([Net.IPAddress]::Any)) { throw 'Unexpected Ollama listen address.' }
$url='http://'+$listen.IPAddressToString+':11434'
if (!$LocalModel.Contains(':')) { $LocalModel += ':latest' }
function Test-NativeModel {
    if (!$nativeHeaders.Authorization) { Initialize-NativeAuth }
    $listeners=@(Get-NetTCPConnection -LocalPort 11437 -State Listen -ErrorAction Stop | Where-Object { $_.LocalAddress -eq $listen.IPAddressToString })
    $svc=Get-CimInstance Win32_Service -Filter "Name='$ollamaName'"
    if ($listeners.Count -ne 1 -or $listeners[0].OwningProcess -ne $svc.ProcessId -or $svc.StartName -ne $virtual) { throw 'Unexpected native listener owner.' }
    $nativeUrl='http://'+$listen.IPAddressToString+':11437'
    $tags=Invoke-RestMethod -Uri ($nativeUrl+'/api/tags') -Headers $nativeHeaders -MaximumRedirection 0 -TimeoutSec 5
    if (@($tags.models | Where-Object { $_.name -eq $LocalModel }).Count -lt 1) { throw "Native model $LocalModel is not visible." }
    Invoke-RestMethod -Uri ($nativeUrl+'/api/show') -Headers $nativeHeaders -MaximumRedirection 0 -Method Post -ContentType 'application/json' -Body (@{model=$LocalModel} | ConvertTo-Json -Compress) -TimeoutSec 30 | Out-Null
}
function Test-Desktop {
  if ($ValidateNative -or !$config.ollamaExecutable) { Test-NativeModel; return }
  $listeners=@(Get-NetTCPConnection -LocalPort 11434 -State Listen -ErrorAction Stop | Where-Object { $_.LocalAddress -eq $listen.IPAddressToString })
  if ($listeners.Count -ne 1) { throw 'Expected exactly one managed Ollama listener.' }
  $proc=Get-CimInstance Win32_Process -Filter "ProcessId=$($listeners[0].OwningProcess)"
  $owner=Invoke-CimMethod -InputObject $proc -MethodName GetOwner
  if ($proc.ExecutablePath -ne $config.ollamaExecutable -or $owner.ReturnValue -ne 0 -or ($owner.Domain+'\'+$owner.User) -ne $virtual) { throw 'Unexpected Ollama listener; do not stop or replace unrelated processes.' }
  $tags=Invoke-RestMethod -Uri ($url+'/api/tags') -TimeoutSec 5
  if (@($tags.models | Where-Object { $_.name -eq $LocalModel -or $_.model -eq $LocalModel }).Count -lt 1) {
    if ($AutomaticReservation) { throw "Ollama model $LocalModel is not visible." }
    Test-NativeModel; return
  }
  Invoke-RestMethod -Uri ($url+'/api/show') -Method Post -ContentType 'application/json' -Body (@{model=$LocalModel} | ConvertTo-Json -Compress) -TimeoutSec 30 | Out-Null
}
function Stop-Both {
  foreach ($name in @($agentName,$ollamaName)) {
    Stop-Service -Name $name -ErrorAction Stop
    (Get-Service -Name $name).WaitForStatus([System.ServiceProcess.ServiceControllerStatus]::Stopped,[TimeSpan]::FromSeconds(30))
  }
  $port=if ($config.ollamaExecutable) { 11434 } else { 11437 }
  if (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) { throw "Port $port still occupied. No unrelated process will be stopped." }
}
function Ensure-AudioTseFirewallRule {
  if (Get-NetFirewallRule -Name 'LocalFirstAiGatewayAudioTse' -ErrorAction SilentlyContinue) { return }
  $gatewayIp = $null
  $ollamaRule = Get-NetFirewallRule -Name 'LocalFirstAiGatewayOllama' -ErrorAction SilentlyContinue
  if ($ollamaRule) {
    $addrFilter = Get-NetFirewallAddressFilter -AssociatedNetFirewallRule $ollamaRule -ErrorAction SilentlyContinue
    if ($addrFilter -and $addrFilter.RemoteAddress) {
      $candidate = @($addrFilter.RemoteAddress)[0]
      $parsed = $null
      if ($candidate -and [Net.IPAddress]::TryParse($candidate, [ref]$parsed) -and $parsed.AddressFamily -eq [Net.Sockets.AddressFamily]::InterNetwork) {
        $gatewayIp = $parsed.IPAddressToString
      }
    }
  }
  if (!$gatewayIp) {
    $agentCfgPath = Join-Path $env:ProgramData 'LocalFirstAiGatewayAgent\agent.json'
    if (Test-Path -LiteralPath $agentCfgPath -PathType Leaf) {
      $agentCfg = Get-Content -LiteralPath $agentCfgPath -Raw | ConvertFrom-Json
      $gwUri = [Uri]$agentCfg.gatewayUrl
      $parsed = $null
      if ([Net.IPAddress]::TryParse($gwUri.Host, [ref]$parsed) -and $parsed.AddressFamily -eq [Net.Sockets.AddressFamily]::InterNetwork) {
        $gatewayIp = $parsed.IPAddressToString
      }
    }
  }
  if ($gatewayIp) {
    New-NetFirewallRule -Name 'LocalFirstAiGatewayAudioTse' -DisplayName 'Local First AI Gateway - Audio TSE' -Direction Inbound -Action Allow -Protocol TCP -LocalAddress $listen.IPAddressToString -LocalPort 11435 -RemoteAddress $gatewayIp -Program $exe -Profile Any | Out-Null
  } else {
    Write-Warning 'Could not determine gateway IPv4 address for LocalFirstAiGatewayAudioTse firewall rule (TCP 11435). Add it manually if using Stage 4 VoxLock on the Windows CPU.'
  }
}
function Start-And-Verify {
  Start-Service -Name $ollamaName
  $verified=$false; $lastError=$null
  for ($i=0; $i -lt 30; $i++) {
    try { Test-Desktop; $verified=$true; break } catch { $lastError=$_; Start-Sleep -Seconds 1 }
  }
  if (!$verified) { throw "Desktop validation failed: $lastError" }
  Ensure-AudioTseFirewallRule
  Start-Service -Name $agentName
  (Get-Service -Name $agentName).WaitForStatus([System.ServiceProcess.ServiceControllerStatus]::Running,[TimeSpan]::FromSeconds(30))
  if ($PostStartValidation) { & $PostStartValidation }
}
Test-Desktop
if ($ValidateOnly) { return }
$stamp=Get-Date -Format 'yyyyMMdd-HHmmssfff'
$stage=Join-Path $base "agent.stage-$stamp"; $backup=Join-Path $base "agent.pre-upgrade-$stamp"; $failed=Join-Path $base "agent.failed-$stamp"
foreach ($p in @($stage,$backup,$failed)) { if (Test-Path -LiteralPath $p) { throw "Unexpected existing path: $p" } }
New-Item -ItemType Directory -Path $stage | Out-Null
# Preserve administrator-owned executable storage. Do not copy ACLs from a user-writable extraction directory.
& icacls.exe $stage /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' "${virtual}:(OI)(CI)RX" | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Unable to protect staged binaries.' }
Get-ChildItem -LiteralPath $source -Force | Copy-Item -Destination $stage -Recurse -Force -ErrorAction Stop
$oldMoved=$false; $newMoved=$false; $originalConfig=$null
try {
  Stop-Both
  Move-Item -LiteralPath $bin -Destination $backup; $oldMoved=$true
  Move-Item -LiteralPath $stage -Destination $bin; $newMoved=$true
  if ($convertToNative) {
    Initialize-NativeAuth
    $originalConfig=[IO.File]::ReadAllBytes($configPath)
    $config.ollamaExecutable=''
    [IO.File]::WriteAllText($configPath,($config | ConvertTo-Json -Depth 10),[Text.UTF8Encoding]::new($false))
  }
  Start-And-Verify
} catch {
  $originalError=$_
  Write-Warning "Upgrade failed: $originalError"
  try {
    if ($oldMoved) {
      Stop-Both
      if ($newMoved) { Move-Item -LiteralPath $bin -Destination $failed }
      Move-Item -LiteralPath $backup -Destination $bin
      if ($originalConfig) {
        [IO.File]::WriteAllBytes($configPath,$originalConfig)
        $config=Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json
      }
    }
    # If stopping failed before the directory swap, only restart the original services.
    if ((Get-Service -Name $ollamaName).Status -ne 'Running') { Start-And-Verify }
    else { Test-Desktop; if ((Get-Service -Name $agentName).Status -ne 'Running') { Start-Service -Name $agentName } }
    Write-Warning 'Original service binaries restored or left in place.'
  } catch { throw "Rollback failed: $_. Inspect protected directories $bin, $backup and $failed. No configuration or model files were deleted." }
  throw $originalError
}
Get-Service -Name $ollamaName,$agentName
# Retain at most the two newest pre-upgrade backups and failed snapshots so repeated
# automatic updates do not accumulate ~100 MB self-contained runtime copies indefinitely.
foreach ($prefix in @('agent.pre-upgrade-','agent.failed-')) {
  $old = @(Get-ChildItem -LiteralPath $base -Directory -ErrorAction SilentlyContinue |
    Where-Object { $_.Name.StartsWith($prefix,[StringComparison]::OrdinalIgnoreCase) -and -not ($_.Attributes -band [IO.FileAttributes]::ReparsePoint) } |
    Sort-Object Name -Descending |
    Select-Object -Skip 2)
  foreach ($dir in $old) {
    Remove-Item -LiteralPath $dir.FullName -Recurse -Force -ErrorAction SilentlyContinue
  }
}
Write-Host "Upgrade validated. Previous binaries retained at $backup. Existing weights and pairing credentials retained."
Write-Host 'Verify gateway heartbeat and locked GPU inference before re-enabling automatic restoration.'

} finally { if ($updateLock) { $updateLock.Dispose() } }

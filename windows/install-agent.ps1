# Run from the extracted Windows release in an elevated PowerShell.
[CmdletBinding()]
param(
  [Parameter(Mandatory=$true)][string]$GatewayUrl,
  [Parameter(Mandatory=$true)][string]$GatewayIp,
  [Parameter(Mandatory=$true)][string]$ListenAddress,
  [string]$OllamaDirectory,
  [string]$ModelsDirectory,
  [switch]$CopyModelsToServiceStorage
)
$ErrorActionPreference = 'Stop'
$principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if (!$principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Run PowerShell as Administrator.' }
$uri = [Uri]$GatewayUrl
if (!$uri.IsAbsoluteUri -or $uri.Scheme -notin @('http','https') -or $uri.AbsolutePath -ne '/' -or $uri.UserInfo -or $uri.Query -or $uri.Fragment) { throw 'Supply the base gateway URL only.' }
foreach ($address in @($GatewayIp,$ListenAddress)) { $ip=[Net.IPAddress]::Parse($address); if ($ip.AddressFamily -ne 'InterNetwork' -or $ip.Equals([Net.IPAddress]::Any)) { throw 'Explicit IPv4 addresses required.' } }
if (!(Get-NetIPAddress -AddressFamily IPv4 -IPAddress $ListenAddress -ErrorAction SilentlyContinue)) { throw 'ListenAddress must be assigned to this computer.' }
$standalone = [string]::IsNullOrWhiteSpace($OllamaDirectory)
if (!$standalone) { $OllamaDirectory = (Resolve-Path -LiteralPath $OllamaDirectory).Path }
$emptyLibrary = [string]::IsNullOrWhiteSpace($ModelsDirectory)
if ($emptyLibrary -and $CopyModelsToServiceStorage) { throw 'Specify a source ModelsDirectory to copy.' }
if (!$emptyLibrary) { $ModelsDirectory = (Resolve-Path -LiteralPath $ModelsDirectory).Path }
# Avoid ACL changes on a personal profile. Copy is explicit and leaves the original intact.
$profilePath = [IO.Path]::GetFullPath($env:USERPROFILE).TrimEnd('\') + '\'
$usersPath = [IO.Path]::GetFullPath((Join-Path $env:SystemDrive 'Users')).TrimEnd('\') + '\'
if (!$emptyLibrary -and !$CopyModelsToServiceStorage -and (($ModelsDirectory + '\').StartsWith($profilePath,[StringComparison]::OrdinalIgnoreCase) -or ($ModelsDirectory + '\').StartsWith($usersPath,[StringComparison]::OrdinalIgnoreCase))) { throw 'Model storage under a user profile is not supported. Use -CopyModelsToServiceStorage or provide a dedicated accessible model directory.' }
$source = Join-Path $PSScriptRoot 'agent'
if (!(Test-Path -LiteralPath (Join-Path $source 'LocalFirstAiGateway.Agent.exe')) -or (!$standalone -and !(Test-Path -LiteralPath (Join-Path $OllamaDirectory 'ollama.exe')))) { throw 'Agent executable or trusted Ollama executable not found.' }
if (!(Test-Path -LiteralPath (Join-Path $source 'native\lfag-native.exe') -PathType Leaf)) { throw 'Native worker missing from release.' }
foreach ($dir in @($source,$OllamaDirectory,$ModelsDirectory)) {
  if (!$dir) { continue }
  if ((Get-Item -LiteralPath $dir -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Reparse point not supported: $dir" }
  if (Get-ChildItem -LiteralPath $dir -Force -Recurse -Attributes ReparsePoint | Select-Object -First 1) { throw "Reparse points in $dir must be handled manually." }
}
$agentName='LocalFirstAiGatewayAgent'; $ollamaName='LocalFirstAiGatewayOllama'
$virtual="NT SERVICE\$ollamaName"
$base=Join-Path $env:ProgramFiles 'LocalFirstAiGateway'
$agentData=Join-Path $env:ProgramData 'LocalFirstAiGatewayAgent'
$ollamaData=Join-Path $env:ProgramData 'LocalFirstAiGatewayOllama'
foreach ($name in @($agentName,$ollamaName)) { if (Get-Service -Name $name -ErrorAction SilentlyContinue) { throw "Service $name already exists. Use the documented upgrade/uninstall procedure." } }
foreach ($dir in @($base,$agentData,$ollamaData)) { if (Test-Path -LiteralPath $dir) { throw "Existing directory $dir; review before reinstalling." } }
if ($emptyLibrary) { $ModelsDirectory=Join-Path $ollamaData 'models' }
# Ollama can keep both layouts during migration. Count each named tag once.
$manifestTags = @{}
foreach ($layout in @('manifests','manifests-v2')) {
  $manifestRoot = Join-Path $ModelsDirectory $layout
  if (Test-Path -LiteralPath $manifestRoot) {
    foreach ($entry in Get-ChildItem -LiteralPath $manifestRoot -Recurse -File -Force) {
      $relative=$entry.FullName.Substring($manifestRoot.Length+1) -replace '^registry[.]ollama[.]ai\\','ollama.com\'
      $manifestTags[$relative]=$true
    }
  }
}
$expectedCount = $manifestTags.Count
if ($CopyModelsToServiceStorage) {
  $needed = (Get-ChildItem -LiteralPath $ModelsDirectory -Recurse -File -Force | Measure-Object -Property Length -Sum).Sum
  $driveName = (Split-Path -Qualifier $ollamaData).TrimEnd(':')
  $free = (Get-PSDrive -Name $driveName).Free
  if ($null -eq $free -or $free -lt ($needed + 1GB)) { throw 'Insufficient space to copy the models plus 1 GiB headroom. Move the model directory separately or choose an accessible dedicated disk.' }
}
if (Get-NetTCPConnection -State Listen -LocalPort 11437 -ErrorAction SilentlyContinue) { throw 'Native desktop port 11437 is occupied.' }
if (!$standalone -and (Get-NetTCPConnection -State Listen -LocalPort 11434 -ErrorAction SilentlyContinue)) { throw 'Port 11434 is occupied. Exit the Ollama tray app, stop the old server, and disable its autostart first.' }
$secret=Read-Host 'Power agent token (not the management token)' -AsSecureString
$ptr=[Runtime.InteropServices.Marshal]::SecureStringToBSTR($secret)
try { $token=[Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
if ($token.Length -lt 32) { throw 'Token must be at least 32 characters.' }
function Run-Native([string]$exe,[string[]]$arguments) {
  & $exe @arguments
  if ($LASTEXITCODE -ne 0) { throw "$exe failed (exit $LASTEXITCODE)." }
}
function New-ProtectedDirectory([string]$path) {
  New-Item -ItemType Directory -Path $path | Out-Null
  # Locale-independent SIDs. Remove inherited standard-user access before writing secrets/executables.
  Run-Native 'icacls.exe' @($path,'/inheritance:r','/grant:r','*S-1-5-18:(OI)(CI)F','*S-1-5-32-544:(OI)(CI)F')
}
function Write-Json([string]$path,$object) {
  [IO.File]::WriteAllText($path,($object | ConvertTo-Json -Depth 10),[Text.UTF8Encoding]::new($false))
}
New-ProtectedDirectory $base
New-ProtectedDirectory $agentData
New-ProtectedDirectory $ollamaData
$bin=Join-Path $base 'agent'; $ollama=Join-Path $base 'ollama'
New-Item -ItemType Directory -Path $bin,(Join-Path $ollamaData 'logs') | Out-Null
if (!$standalone) { New-Item -ItemType Directory -Path $ollama | Out-Null }
if ($emptyLibrary) { New-Item -ItemType Directory -Path $ModelsDirectory | Out-Null }
if ($CopyModelsToServiceStorage) {
  $destination = Join-Path $ollamaData 'models'
  New-Item -ItemType Directory -Path $destination | Out-Null
  Get-ChildItem -LiteralPath $ModelsDirectory -Force | Copy-Item -Destination $destination -Recurse -Force -ErrorAction Stop
  $ModelsDirectory = $destination
}
# Copy only file data, never source ACLs; neither service runs code from a user-writable directory.
Copy-Item -Path (Join-Path $source '*') -Destination $bin -Recurse -Force
if (!$standalone) { Copy-Item -Path (Join-Path $OllamaDirectory '*') -Destination $ollama -Recurse -Force }
$agentExe=Join-Path $bin 'LocalFirstAiGateway.Agent.exe'
$ollamaExe=if ($standalone) { '' } else { Join-Path $ollama 'ollama.exe' }
Write-Json (Join-Path $agentData 'agent.json') @{gatewayUrl=$GatewayUrl;token=$token;listenAddress=$ListenAddress}
$sha=[Security.Cryptography.SHA256]::Create()
try {
  $key=$sha.ComputeHash([Text.Encoding]::UTF8.GetBytes('lfag-native-v1|'+$token))
  [IO.File]::WriteAllBytes((Join-Path $ollamaData 'native.key'),$sha.ComputeHash($key))
  $nativeAuth=@{Authorization='Bearer '+[Convert]::ToBase64String($key)}
} finally { $sha.Dispose(); Remove-Variable token,key }
Write-Json (Join-Path $ollamaData 'ollama.json') @{ollamaExecutable=$ollamaExe;modelsDirectory=$ModelsDirectory;listenAddress=$ListenAddress}
# Create but do not start Ollama until its account has been changed from LocalSystem.
New-Service -Name $ollamaName -DisplayName 'Local First AI Gateway - Desktop inference' -BinaryPathName ('"'+$agentExe+'" --ollama-service') -StartupType Disabled | Out-Null
Run-Native 'sc.exe' @('config',$ollamaName,'obj=',$virtual)
Run-Native 'sc.exe' @('sidtype',$ollamaName,'unrestricted')
$service=Get-CimInstance Win32_Service -Filter "Name='$ollamaName'"
if ($service.StartName -ne $virtual) { throw 'Ollama virtual service account was not configured; service not started.' }
# Service may read binaries/config, write only its own logs and the explicitly selected model directory.
Run-Native 'icacls.exe' @($base,'/grant',"${virtual}:(OI)(CI)RX")
Run-Native 'icacls.exe' @($ollamaData,'/grant',"${virtual}:(OI)(CI)RX")
Run-Native 'icacls.exe' @((Join-Path $ollamaData 'logs'),'/grant',"${virtual}:(OI)(CI)M")
Run-Native 'icacls.exe' @($ModelsDirectory,'/grant',"${virtual}:(OI)(CI)M")
New-Service -Name $agentName -DisplayName 'Local First AI Gateway - Power Agent' -BinaryPathName ('"'+$agentExe+'"') -StartupType Manual | Out-Null
# Add narrow inbound allow rules. Review pre-existing broad port rules separately.
New-NetFirewallRule -Name 'LocalFirstAiGatewayNative' -DisplayName 'Local First AI Gateway - native llama.cpp' -Direction Inbound -Action Allow -Protocol TCP -LocalAddress $ListenAddress -LocalPort 11437 -RemoteAddress $GatewayIp -Program $agentExe -Profile Any | Out-Null
if (!$standalone) { New-NetFirewallRule -Name 'LocalFirstAiGatewayOllama' -DisplayName 'Local First AI Gateway - Ollama' -Direction Inbound -Action Allow -Protocol TCP -LocalAddress $ListenAddress -LocalPort 11434 -RemoteAddress $GatewayIp -Program $ollamaExe -Profile Any | Out-Null }
New-NetFirewallRule -Name 'LocalFirstAiGatewayAudioTse' -DisplayName 'Local First AI Gateway - Audio TSE' -Direction Inbound -Action Allow -Protocol TCP -LocalAddress $ListenAddress -LocalPort 11435 -RemoteAddress $GatewayIp -Program $agentExe -Profile Any | Out-Null
foreach ($name in @($ollamaName,$agentName)) {
  Run-Native 'sc.exe' @('failure',$name,'reset=','86400','actions=','restart/5000/restart/15000/restart/60000')
  Set-Service -Name $name -StartupType Manual
}
try {
  Start-Service -Name $ollamaName
  $nativeUrl='http://'+$ListenAddress+':11437'
  $nativeInventory=$null
  for ($i=0; $i -lt 30; $i++) {
    try { $nativeInventory=Invoke-RestMethod -Uri ($nativeUrl+'/api/tags') -Headers $nativeAuth -MaximumRedirection 0 -TimeoutSec 5 -ErrorAction Stop; break } catch { Start-Sleep -Seconds 1 }
  }
  Remove-Variable nativeAuth
  if ($null -eq $nativeInventory.models) { throw 'Native model inventory unavailable. Inspect the restricted service log.' }
  if ($standalone) {
    Write-Host "Set Gateway:Upstream to $nativeUrl/ and pair PowerAgent:Token. Use Models in Home Assistant to select a GGUF."
  } else {
    $inventory = $null
    for ($i=0; $i -lt 30; $i++) {
      try { $inventory = Invoke-RestMethod -Uri ('http://'+$ListenAddress+':11434/api/tags') -TimeoutSec 2 -ErrorAction Stop; break } catch { Start-Sleep -Seconds 1 }
    }
    if ($null -eq $inventory -or $null -eq $inventory.models) { throw 'Ollama model inventory unavailable. Inspect the restricted service logs.' }
    if (@($inventory.models).Count -lt $expectedCount) { throw "Ollama returned fewer models than the selected directory contains ($expectedCount manifests). Inspect permissions and service logs before continuing." }
    foreach ($model in $inventory.models) {
      $name = if ($model.model) { $model.model } else { $model.name }
      if (!$name) { throw 'Ollama model inventory returned an unnamed model.' }
      Invoke-RestMethod -Uri ('http://'+$ListenAddress+':11434/api/show') -Method Post -ContentType 'application/json' -Body (@{model=$name} | ConvertTo-Json -Compress) -TimeoutSec 30 -ErrorAction Stop | Out-Null
    }
    if ($expectedCount -eq 0) { Write-Warning 'Selected model directory contains no manifests. Local inference needs an installed model.' }
  }
  Start-Service -Name $agentName
  foreach ($name in @($ollamaName,$agentName)) { Set-Service -Name $name -StartupType Automatic }
} catch {
  foreach ($name in @($agentName,$ollamaName)) { Stop-Service -Name $name -ErrorAction SilentlyContinue; Set-Service -Name $name -StartupType Disabled -ErrorAction SilentlyContinue }
  throw
}
Get-Service -Name $ollamaName,$agentName
Write-Host 'Verify inference before enabling automatic power restoration in Home Assistant. Review existing inbound firewall rules for desktop inference.'

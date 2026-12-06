# Run from the extracted Windows release in an elevated PowerShell.
[CmdletBinding()]
param(
  [Parameter(Mandatory=$true)][string]$GatewayUrl,
  [Parameter(Mandatory=$true)][string]$GatewayIp,
  [Parameter(Mandatory=$true)][string]$ListenAddress,
  [Parameter(Mandatory=$true)][string]$OllamaDirectory,
  [Parameter(Mandatory=$true)][string]$ModelsDirectory
)
$ErrorActionPreference = 'Stop'
$principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if (!$principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Run PowerShell as Administrator.' }
$uri = [Uri]$GatewayUrl
if (!$uri.IsAbsoluteUri -or $uri.Scheme -notin @('http','https') -or $uri.AbsolutePath -ne '/' -or $uri.UserInfo -or $uri.Query -or $uri.Fragment) { throw 'Supply the base gateway URL only.' }
foreach ($address in @($GatewayIp,$ListenAddress)) { $ip=[Net.IPAddress]::Parse($address); if ($ip.AddressFamily -ne 'InterNetwork' -or $ip.Equals([Net.IPAddress]::Any)) { throw 'Explicit IPv4 addresses required.' } }
if (!(Get-NetIPAddress -AddressFamily IPv4 -IPAddress $ListenAddress -ErrorAction SilentlyContinue)) { throw 'ListenAddress must be assigned to this computer.' }
$OllamaDirectory = (Resolve-Path -LiteralPath $OllamaDirectory).Path
$ModelsDirectory = (Resolve-Path -LiteralPath $ModelsDirectory).Path
$source = Join-Path $PSScriptRoot 'agent'
if (!(Test-Path -LiteralPath (Join-Path $source 'LocalFirstAiGateway.Agent.exe')) -or !(Test-Path -LiteralPath (Join-Path $OllamaDirectory 'ollama.exe'))) { throw 'Agent executable or trusted Ollama executable not found.' }
foreach ($dir in @($source,$OllamaDirectory,$ModelsDirectory)) {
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
if (Get-NetTCPConnection -State Listen -LocalPort 11434 -ErrorAction SilentlyContinue) { throw 'Port 11434 is occupied. Exit the Ollama tray app, stop the old server, and disable its autostart first.' }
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
New-Item -ItemType Directory -Path $bin,$ollama,(Join-Path $ollamaData 'logs') | Out-Null
# Copy only file data, never source ACLs; neither service runs code from a user-writable directory.
Copy-Item -Path (Join-Path $source '*') -Destination $bin -Recurse -Force
Copy-Item -Path (Join-Path $OllamaDirectory '*') -Destination $ollama -Recurse -Force
$agentExe=Join-Path $bin 'LocalFirstAiGateway.Agent.exe'
$ollamaExe=Join-Path $ollama 'ollama.exe'
Write-Json (Join-Path $agentData 'agent.json') @{gatewayUrl=$GatewayUrl;token=$token;listenAddress=$ListenAddress}
Remove-Variable token
Write-Json (Join-Path $ollamaData 'ollama.json') @{ollamaExecutable=$ollamaExe;modelsDirectory=$ModelsDirectory;listenAddress=$ListenAddress}
# Create but do not start Ollama until its account has been changed from LocalSystem.
New-Service -Name $ollamaName -DisplayName 'Local First AI Gateway - Ollama' -BinaryPathName ('"'+$agentExe+'" --ollama-service') -StartupType Disabled | Out-Null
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
# Add a narrow inbound allow rule. Review pre-existing broad port rules separately.
New-NetFirewallRule -Name 'LocalFirstAiGatewayOllama' -DisplayName 'Local First AI Gateway - Ollama' -Direction Inbound -Action Allow -Protocol TCP -LocalAddress $ListenAddress -LocalPort 11434 -RemoteAddress $GatewayIp -Program $ollamaExe -Profile Any | Out-Null
foreach ($name in @($ollamaName,$agentName)) {
  Run-Native 'sc.exe' @('failure',$name,'reset=','86400','actions=','restart/5000/restart/15000/restart/60000')
  Set-Service -Name $name -StartupType Automatic
}
Start-Service -Name $ollamaName
Start-Service -Name $agentName
Get-Service -Name $ollamaName,$agentName
Write-Host 'Verify inference before enabling automatic power restoration in Home Assistant. Review existing inbound firewall rules for port 11434.'

# Runs as LocalSystem from the protected ProgramData updater directory. Never run from Downloads.
[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$UpdaterRoot,[Parameter(Mandatory=$true)][string]$RuntimeVersion)
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
if (-not ([Security.Principal.WindowsIdentity]::GetCurrent().IsSystem)) { throw 'Updater requires LocalSystem.' }
. (Join-Path $PSScriptRoot 'updater-common.ps1')
. (Join-Path $UpdaterRoot 'release-signature.ps1')
$trustedCertificate=Join-Path $UpdaterRoot 'release-public.cer'
if (!(Test-Path -LiteralPath $trustedCertificate -PathType Leaf)) { throw 'Pinned release certificate missing; refusing automatic updates.' }
$agentData=Join-Path $env:ProgramData 'LocalFirstAiGatewayAgent'
$bin=Join-Path $env:ProgramFiles 'LocalFirstAiGateway\agent'
$pending=Join-Path $UpdaterRoot 'pending.json'
$failed=Join-Path $UpdaterRoot 'failed-target.txt'
$logFile=Join-Path $UpdaterRoot 'updater.log'
$helper=Join-Path $PSScriptRoot 'upgrade-agent.ps1'
$repo='CantBeCorrect/local_first_ai_gateway'
$asset='local-first-ai-gateway-windows-x64.zip'
$work=$null; $target=$null; $installed=$null; $held=$false; $updateLock=$null; $runtime=$null; $runtimeSelected=$false
$verifiedFile=Join-Path $UpdaterRoot 'last-verified-version.txt'
$lastVerified=$null; $failureState='failed'; $failureStage='check'
$cert=[Security.Cryptography.X509Certificates.X509Certificate2]::new([IO.File]::ReadAllBytes($trustedCertificate))
try { $certExpiry=$cert.NotAfter.ToUniversalTime().ToString('o') } finally { $cert.Dispose() }
$certFingerprint=(Get-FileHash -LiteralPath $trustedCertificate -Algorithm SHA256).Hash
function Log([string]$Message) {
  if ((Test-Path -LiteralPath $logFile) -and (Get-Item -LiteralPath $logFile).Length -gt 262144) { Move-Item -LiteralPath $logFile -Destination ($logFile+'.1') -Force }
  Add-Content -LiteralPath $logFile -Value (([DateTimeOffset]::UtcNow.ToString('O'))+' '+$Message)
}
$cfg=Get-Content -LiteralPath (Join-Path $agentData 'agent.json') -Raw | ConvertFrom-Json
$uri=[uri]$cfg.gatewayUrl
if (!$uri.IsAbsoluteUri -or $uri.Scheme -notin @('http','https') -or $uri.AbsolutePath -ne '/' -or $uri.UserInfo -or $uri.Query -or $uri.Fragment -or $cfg.token.Length -lt 32) { throw 'Invalid protected agent configuration.' }
$gateway=$uri.AbsoluteUri.TrimEnd('/')
function Broker([string]$Path,$Body=@{}) {
  Invoke-RestMethod -Uri ($gateway+'/gateway/agent/update/'+$Path) -Method Post -Headers @{Authorization=('Bearer '+$cfg.token)} -ContentType 'application/json' -Body ($Body | ConvertTo-Json -Compress) -UseBasicParsing -MaximumRedirection 0 -TimeoutSec 10
}
function Report([string]$State) {
  Broker 'check' @{installedVersion=$installed;targetVersion=$target;state=$State;verifiedVersion=$lastVerified;certificateFingerprint=$certFingerprint;certificateExpiry=$certExpiry;runtimeVersion=$RuntimeVersion;failureStage=$(if ($State -in @('failed','signature_failed','recovery_required','updater_refresh_failed')) {$failureStage} else {$null})}
}
function Wait-AgentHeartbeat([string]$Previous='') {
  for ($j=0; $j -lt 15; $j++) {
    try {
      $state=Invoke-RestMethod -Uri ($gateway+'/gateway/status') -UseBasicParsing -MaximumRedirection 0 -TimeoutSec 5
      if ($state.power.agentOnline -eq $true -and $state.power.agentOllamaReachable -eq $true -and $state.power.transitionId -and $state.power.transitionId -ne $Previous) { return }
    } catch {}
    Start-Sleep -Seconds 2
  }
  throw 'Gateway has not observed a healthy Windows heartbeat.'
}
function Validate-Current([string]$Model,[bool]$Native) {
  & $helper -LocalModel $Model -ValidateNative:$Native -ConfirmIdle -ValidateOnly -AutomaticReservation | Out-Null
  $script:installed=Read-AgentVersion $bin
  Wait-AgentHeartbeat
}
function Release-Reservation($Record) {
  $reply=Broker ('release/'+([guid]$Record.id).ToString('D'))
  if ($reply.released -ne $true -and $reply.reservationActive -ne $false) { throw 'Another reservation is active; recovery required.' }
  Remove-Item -LiteralPath $pending -Force
}
function Recover-Pending {
  $record=Get-Content -LiteralPath $pending -Raw | ConvertFrom-Json
  $script:target=[string]$record.target
  $null=ConvertTo-StableVersion $target
  # Only release after the current services and model are validated. If the machine
  # crashed mid-swap, leave the durable reservation in place for administrator recovery.
  Validate-Current ([string]$record.model) ([bool]$record.nativeLlamaEnabled)
  if ($installed -cne $target) { Set-Content -LiteralPath $failed -Value $target -Encoding ascii; $state='failed' } else { $state='installed' }
  Release-Reservation $record
  $null=Report $state
  Log "Recovered pending update; installed=$installed target=$target state=$state"
}
try {
  try { $updateLock=[IO.File]::Open((Join-Path $UpdaterRoot 'update.lock'),[IO.FileMode]::OpenOrCreate,[IO.FileAccess]::ReadWrite,[IO.FileShare]::None) } catch [IO.IOException] { return }
  # The OS scheduler itself never wakes a sleeping machine. Inhibit ordinary idle
  # sleep during an active check; a gateway-authorized sleep can still suspend a download.
  Add-Type -TypeDefinition 'using System.Runtime.InteropServices; public static class GatewayUpdatePower { [DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint flags); }'
  $held=[GatewayUpdatePower]::SetThreadExecutionState(2147483649) -ne 0
  if (!$held) { throw 'Could not inhibit idle sleep.' }
  if (Test-Path -LiteralPath $verifiedFile) { try { $lastVerified=(Get-Content -LiteralPath $verifiedFile -Raw).Trim(); $null=ConvertTo-StableVersion $lastVerified } catch { $lastVerified=$null; Log 'Last verified version marker unreadable; will verify future release normally.' } }
  Log 'Scheduled update check started.'
  if (Test-Path -LiteralPath $pending) { $failureStage='recovery'; Recover-Pending; return }
  $installed=Read-AgentVersion $bin
  $check=Report 'checking'
  if ($check.enabled -ne $true) { $null=Report 'disabled'; Log 'Automatic installations disabled by gateway.'; return }
  $target=[string]$check.gatewayVersion
  if (!$target) { Log 'Gateway has no stable installed release marker; deferred.'; return }
  if ((ConvertTo-StableVersion $target) -lt (ConvertTo-StableVersion $installed)) { $null=Report 'up_to_date'; Log "Refusing downgrade; installed=$installed target=$target"; return }
  $refreshOnly=$target -ceq $installed -and $RuntimeVersion -cne $installed
  if ($target -ceq $installed -and !$refreshOnly) { $null=Report 'up_to_date'; Log "No newer eligible gateway release; installed=$installed target=$target"; return }
  if (!$check.localModel) { $null=Report 'deferred'; return }
  if (!$refreshOnly -and (Test-Path -LiteralPath $failed) -and (Get-Content -LiteralPath $failed -Raw).Trim() -ceq $target) { $null=Report 'failed'; return }
  $failureStage='download'
  $null=Report 'downloading'
  Log "Checking verified release $target (installed $installed)."
  [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12
  $release=Invoke-RestMethod -Uri "https://api.github.com/repos/$repo/releases/tags/$target" -Headers @{'User-Agent'='LocalFirstAiGateway-WindowsUpdater';Accept='application/vnd.github+json'} -UseBasicParsing -TimeoutSec 30
  if ($release.tag_name -cne $target -or $release.draft -ne $false -or $release.prerelease -ne $false) { throw 'Not an eligible stable release.' }
  $archives=@($release.assets | Where-Object { $_.name -ceq $asset }); $checksums=@($release.assets | Where-Object { $_.name -ceq ($asset+'.sha256') })
  if ($archives.Count -ne 1 -or $checksums.Count -ne 1 -or $archives[0].size -le 0 -or $archives[0].size -gt 512MB -or $checksums[0].size -gt 4096) { throw 'Invalid release assets.' }
  $work=Join-Path $UpdaterRoot ('download-'+[guid]::NewGuid().ToString('N'))
  New-Item -ItemType Directory -Path $work | Out-Null
  $url="https://github.com/$repo/releases/download/$target/$asset"
  $archive=Join-Path $work $asset; $sum=$archive+'.sha256'
  foreach ($meta in @(@{name='release-manifest.txt';max=8192},@{name='release-manifest.sig';max=1024})) {
    $entries=@($release.assets | Where-Object { $_.name -ceq $meta.name })
    if ($entries.Count -ne 1 -or $entries[0].size -le 0 -or $entries[0].size -gt $meta.max) { $failureState='signature_failed'; throw 'Missing or invalid signed release metadata.' }
    Invoke-WebRequest -Uri "https://github.com/$repo/releases/download/$target/$($meta.name)" -OutFile (Join-Path $work $meta.name) -UseBasicParsing -TimeoutSec 30
  }
  Invoke-WebRequest -Uri ($url+'.sha256') -OutFile $sum -UseBasicParsing -TimeoutSec 30
  Invoke-WebRequest -Uri $url -OutFile $archive -UseBasicParsing -TimeoutSec 180
  if ((Get-Item -LiteralPath $archive).Length -ne $archives[0].size -or (Get-Item -LiteralPath $sum).Length -ne $checksums[0].size) { throw 'Release asset size mismatch.' }
  $failureStage='verify'; $failureState='signature_failed'
  Test-SignedRelease $work $trustedCertificate $repo $target $asset
  Test-SignedRelease $work $trustedCertificate $repo $target ($asset+'.sha256')
  Test-ReleaseHash $archive $sum
  $failureState='failed'
  $lastVerified=$target
  Set-Content -LiteralPath $verifiedFile -Value $target -Encoding ascii
  $failureStage='stage'
  $source=Expand-VerifiedAgent $archive (Join-Path $work 'extracted') $target
  # Stage only the signed runtime files. The protected verifier, certificate, task,
  # and stable launcher are outside this update boundary.
  $runtime=Stage-UpdaterRuntime (Split-Path -Parent $source) $UpdaterRoot $target
  if ($refreshOnly) {
    $failureStage='runtime_switch'; $failureState='updater_refresh_failed'
    Select-UpdaterRuntime $UpdaterRoot $runtime
    $runtimeSelected=$true
    $RuntimeVersion=$target
    $null=Report 'installed'; Log "Updater runtime synchronized to $target."; return
  }
  # Persist our reservation ID before asking the gateway. A lost HTTP response or
  # crash cannot leave an unrecoverable reservation without a local matching ID.
  $failureStage='reserve'
  $record=@{id=[guid]::NewGuid().ToString('D');target=$target;model=[string]$check.localModel;nativeLlamaEnabled=[bool]$check.nativeLlamaEnabled}
  $pendingTemp=$pending+'.tmp'
  $f=[IO.File]::Open($pendingTemp,[IO.FileMode]::Create,[IO.FileAccess]::Write,[IO.FileShare]::None)
  try { $bytes=[Text.Encoding]::UTF8.GetBytes(($record | ConvertTo-Json -Compress)); $f.Write($bytes,0,$bytes.Length); $f.Flush($true) } finally { $f.Dispose() }
  [IO.File]::Move($pendingTemp,$pending)
  $reserved=$false
  for ($i=0; $i -lt 30; $i++) {
    try { $reply=Broker 'prepare' @{id=$record.id;targetVersion=$target}; if ($reply.reserved -eq $true) { $reserved=$true; break } }
    catch { if ($_.Exception.Response -and [int]$_.Exception.Response.StatusCode -eq 409) { Start-Sleep -Seconds 5; continue }; throw }
  }
  if (!$reserved) { Release-Reservation $record; $null=Report 'deferred'; Log 'Gateway busy or disabled; update deferred.'; return }
  # Reconfirm model configuration under the acquired exclusive reservation. If the
  # setting changed while downloading, do not install against stale configuration.
  if ($reply.localModel -cne $record.model -or [bool]$reply.nativeLlamaEnabled -ne $record.nativeLlamaEnabled) { Release-Reservation $record; $null=Report 'deferred'; return }
  $failureStage='install'
  $null=Report 'installing'
  Log "Installing $target under gateway reservation."
  try {
    $before=Invoke-RestMethod -Uri ($gateway+'/gateway/status') -UseBasicParsing -MaximumRedirection 0 -TimeoutSec 5
    $previousTransition=[string]$before.power.transitionId
    if (!$previousTransition -and $before.power.agentProtocolCompatibility -eq 'incompatible') { $previousTransition=[string]$before.power.agentIncompatibleTransitionId }
    if (!$previousTransition -or ($before.power.agentOnline -ne $true -and $before.power.agentProtocolCompatibility -ne 'incompatible')) { throw 'No fresh pre-upgrade heartbeat/contact.' }
    $validateHeartbeat={ Wait-AgentHeartbeat $previousTransition }
    & $helper -LocalModel $record.model -ValidateNative:([bool]$record.nativeLlamaEnabled) -ConfirmIdle -SourceDirectory $source -AutomaticReservation -PostStartValidation $validateHeartbeat | Out-Null
    $failureStage='validate'
    Validate-Current $record.model ([bool]$record.nativeLlamaEnabled)
    if ($installed -cne $target) { throw 'Installed version mismatch.' }
  } catch {
    Log ('Upgrade failed: '+$_.Exception.GetType().Name)
    # The existing helper attempts rollback. Only release if it really is healthy.
    Validate-Current $record.model ([bool]$record.nativeLlamaEnabled)
    Set-Content -LiteralPath $failed -Value $target -Encoding ascii
    Release-Reservation $record
    $null=Report 'failed'; return
  }
  Release-Reservation $record
  $failureStage='runtime_switch'; $failureState='updater_refresh_failed'
  Select-UpdaterRuntime $UpdaterRoot $runtime
    $runtimeSelected=$true
  $RuntimeVersion=$target
  $null=Report 'installed'
  Log "Installed and validated $installed; updater runtime synchronized."
} catch {
  Log ('Update check/install failed: '+$_.Exception.GetType().Name)
  if (!$installed) { try { $installed=Read-AgentVersion $bin } catch {} }
  if ($installed) { try { $null=Report $(if (Test-Path -LiteralPath $pending) {'recovery_required'} else {$failureState}) } catch {} }
  # Never clear a possibly acquired reservation on an unverified failure.
  exit 1
} finally {
  if ($runtime -and !$runtimeSelected) { Remove-Item -LiteralPath (Join-Path $UpdaterRoot $runtime) -Recurse -Force -ErrorAction SilentlyContinue }
  if ($work -and (Test-Path -LiteralPath $work)) { Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue }
  if ($held) { $null=[GatewayUpdatePower]::SetThreadExecutionState(2147483648) }
  if ($updateLock) { $updateLock.Dispose() }
}

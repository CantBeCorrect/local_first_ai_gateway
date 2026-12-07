# One-time elevated bootstrap from a verified release; the scheduled task runs only protected copies.
[CmdletBinding()]
param()
$ErrorActionPreference='Stop'
$principal=[Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if (!$principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Run elevated PowerShell.' }
. (Join-Path $PSScriptRoot 'updater-common.ps1')
$base=Join-Path $env:ProgramData 'LocalFirstAiGatewayAgent'
$dest=Join-Path $base 'updater'
$bin=Join-Path $env:ProgramFiles 'LocalFirstAiGateway\agent'
$null=Read-AgentVersion $bin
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
foreach ($script in @('auto-update-agent.ps1','upgrade-agent.ps1','updater-common.ps1')) {
  $file=Join-Path $dest $script
  # Re-create inherited ACLs on the protected destination; never preserve source ACLs.
  if (Test-Path -LiteralPath $file) { Remove-Item -LiteralPath $file -Force }
  Copy-Item -LiteralPath (Join-Path $PSScriptRoot $script) -Destination $file
}
$ps=Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$command=[Security.SecurityElement]::Escape($ps)
$argsXml=[Security.SecurityElement]::Escape('-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "'+(Join-Path $dest 'auto-update-agent.ps1')+'"')
$working=[Security.SecurityElement]::Escape($dest)
$start=(Get-Date).AddMinutes(1).ToString('yyyy-MM-ddTHH:mm:ss')
$subscription=[Security.SecurityElement]::Escape("<QueryList><Query Id='0' Path='System'><Select Path='System'>*[System[Provider[@Name='Microsoft-Windows-Power-Troubleshooter'] and EventID=1]]</Select></Query></QueryList>")
$xml=@"
<Task version="1.3" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers>
    <BootTrigger><Enabled>true</Enabled><Delay>PT15S</Delay></BootTrigger>
    <EventTrigger><Enabled>true</Enabled><Subscription>$subscription</Subscription><Delay>PT5S</Delay></EventTrigger>
    <TimeTrigger><Repetition><Interval>PT15M</Interval></Repetition><StartBoundary>$start</StartBoundary><Enabled>true</Enabled></TimeTrigger>
  </Triggers>
  <Principals><Principal id="System"><UserId>S-1-5-18</UserId><LogonType>ServiceAccount</LogonType><RunLevel>HighestAvailable</RunLevel></Principal></Principals>
  <Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy><DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries><StartWhenAvailable>true</StartWhenAvailable><WakeToRun>false</WakeToRun><ExecutionTimeLimit>PT0S</ExecutionTimeLimit><Enabled>true</Enabled></Settings>
  <Actions Context="System"><Exec><Command>$command</Command><Arguments>$argsXml</Arguments><WorkingDirectory>$working</WorkingDirectory></Exec></Actions>
</Task>
"@
Register-ScheduledTask -TaskName $taskName -Xml $xml -Force | Out-Null
} finally { $updateLock.Dispose() }
Start-ScheduledTask -TaskName $taskName
Write-Host "Windows updater enabled: on boot, resume, and every 15 minutes while awake. Log: $dest\updater.log"

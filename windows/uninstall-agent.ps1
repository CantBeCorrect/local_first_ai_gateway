[CmdletBinding(SupportsShouldProcess=$true)]
param()
$ErrorActionPreference='Stop'
$task=Get-ScheduledTask -TaskName 'LocalFirstAiGatewayUpdater' -ErrorAction SilentlyContinue
if ($task) {
  if ($task.State -ne 'Disabled' -or (Test-Path -LiteralPath (Join-Path $env:ProgramData 'LocalFirstAiGatewayAgent\updater\pending.json'))) { throw 'Disable the updater task, let it finish and recover any pending reservation before uninstall.' }
  if ($PSCmdlet.ShouldProcess('LocalFirstAiGatewayUpdater','Remove scheduled task')) { Unregister-ScheduledTask -TaskName 'LocalFirstAiGatewayUpdater' -Confirm:$false }
}
foreach($name in @('LocalFirstAiGatewayAgent','LocalFirstAiGatewayOllama')) {
  if((Get-Service -Name $name -ErrorAction SilentlyContinue) -and $PSCmdlet.ShouldProcess($name,'Stop and remove service')) {
    Stop-Service -Name $name
    & sc.exe delete $name
    if($LASTEXITCODE -ne 0){throw "Service deletion failed: $name"}
  }
}
foreach($rule in @('LocalFirstAiGatewayOllama','LocalFirstAiGatewayAudioTse','LocalFirstAiGatewayNative')) {
  if((Get-NetFirewallRule -Name $rule -ErrorAction SilentlyContinue) -and $PSCmdlet.ShouldProcess($rule,'Remove firewall rule')) { Remove-NetFirewallRule -Name $rule }
}
Write-Host 'Files, secrets, models and model-directory ACLs retained intentionally. Review and remove service-specific model permissions and installation directories separately. Never delete the model directory as part of uninstall.'

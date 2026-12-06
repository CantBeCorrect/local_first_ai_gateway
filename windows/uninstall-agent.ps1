[CmdletBinding(SupportsShouldProcess=$true)]
param()
$ErrorActionPreference='Stop'
foreach($name in @('LocalFirstAiGatewayAgent','LocalFirstAiGatewayOllama')) {
  if((Get-Service -Name $name -ErrorAction SilentlyContinue) -and $PSCmdlet.ShouldProcess($name,'Stop and remove service')) {
    Stop-Service -Name $name
    & sc.exe delete $name
    if($LASTEXITCODE -ne 0){throw "Service deletion failed: $name"}
  }
}
if((Get-NetFirewallRule -Name 'LocalFirstAiGatewayOllama' -ErrorAction SilentlyContinue) -and $PSCmdlet.ShouldProcess('LocalFirstAiGatewayOllama','Remove firewall rule')) { Remove-NetFirewallRule -Name 'LocalFirstAiGatewayOllama' }
Write-Host 'Files, secrets, models and model-directory ACLs retained intentionally. Review and remove service-specific model permissions and installation directories separately. Never delete the model directory as part of uninstall.'

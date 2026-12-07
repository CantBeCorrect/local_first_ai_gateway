# Run interactively under your own Windows account, NOT as SYSTEM or in CI.
[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$PublicCertificate)
$ErrorActionPreference='Stop'
if (Test-Path -LiteralPath $PublicCertificate) { throw 'Refusing to overwrite an existing trust anchor.' }
$cert=New-SelfSignedCertificate -Type Custom -Subject 'CN=Local First AI Gateway Release Signing' -KeyAlgorithm RSA -KeyLength 3072 -HashAlgorithm SHA256 -KeyUsage DigitalSignature -KeyExportPolicy NonExportable -Provider 'Microsoft Software Key Storage Provider' -CertStoreLocation 'Cert:\CurrentUser\My' -NotAfter (Get-Date).AddYears(10)
Export-Certificate -Cert $cert -FilePath $PublicCertificate -Type CERT | Out-Null
Write-Host ('Signing certificate thumbprint: '+$cert.Thumbprint)
Write-Host ('Public certificate SHA256: '+(Get-FileHash -LiteralPath $PublicCertificate -Algorithm SHA256).Hash)
Write-Host 'Keep the private key in your user certificate store; never export or upload it. Non-exportable key loss requires manual trust-anchor rotation on both machines.'

# Run under the signing Windows user, using the independently reviewed local copy.
[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$Version)
$ErrorActionPreference='Stop'
if ($Version -cnotmatch '^v(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\z') { throw 'Invalid version.' }
$record=Get-Content -LiteralPath (Join-Path $PSScriptRoot ('prepared-'+$Version+'.json')) -Raw | ConvertFrom-Json
$pin=Get-Content -LiteralPath (Join-Path $PSScriptRoot 'signing-pin.json') -Raw | ConvertFrom-Json
if ($record.version -cne $Version -or $record.repository -cne 'CantBeCorrect/local_first_ai_gateway' -or $record.commit -cnotmatch '^[a-f0-9]{40}$') { throw 'Invalid prepared release.' }
$public=Join-Path $PSScriptRoot 'release-public.cer'
if ((Get-FileHash -LiteralPath $public -Algorithm SHA256).Hash -ine $pin.sha256) { throw 'Public signing certificate changed.' }
& (Join-Path $PSScriptRoot 'sign-and-publish-release.ps1') -Version $Version -ExpectedCommit $record.commit -CertificateThumbprint $pin.thumbprint -ExpectedPublicSha256 $pin.sha256

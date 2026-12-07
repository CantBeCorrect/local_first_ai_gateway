# Run a locally reviewed copy of this script, outside the mutable repository checkout.
# GitHub CLI (recent version with attestation verify) and git must be installed.
[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$Version,[Parameter(Mandatory=$true)][string]$ExpectedCommit,[Parameter(Mandatory=$true)][string]$CertificateThumbprint,[Parameter(Mandatory=$true)][string]$ExpectedPublicSha256)
$ErrorActionPreference='Stop'
$repo='CantBeCorrect/local_first_ai_gateway'
if ($Version -cnotmatch '^v(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\z' -or $ExpectedCommit -cnotmatch '^[a-f0-9]{40}\z' -or $CertificateThumbprint -notmatch '^[a-fA-F0-9]{40}$' -or $ExpectedPublicSha256 -notmatch '^[a-fA-F0-9]{64}$') { throw 'Invalid version, commit or certificate identity.' }
function Gh { & gh.exe @args; if ($LASTEXITCODE -ne 0) { throw 'GitHub CLI command failed.' } }
$names=@('local-first-ai-gateway-linux-x64.tar.gz','local-first-ai-gateway-linux-x64.tar.gz.sha256','local-first-ai-gateway-windows-x64.zip','local-first-ai-gateway-windows-x64.zip.sha256','local-first-ai-gateway-home-assistant.zip')
$cert=Get-Item -LiteralPath ('Cert:\CurrentUser\My\'+$CertificateThumbprint)
$hasher=[Security.Cryptography.SHA256]::Create()
try { $certHash=([BitConverter]::ToString($hasher.ComputeHash($cert.RawData))).Replace('-','') } finally { $hasher.Dispose() }
if (!$cert.HasPrivateKey -or $certHash -ine $ExpectedPublicSha256 -or $cert.NotAfter -le (Get-Date) -or $cert.NotBefore -gt (Get-Date)) { throw 'Signing certificate does not match pinned public certificate.' }
function Get-Draft {
  $r=Gh release view $Version --repo $repo --json "isDraft,isPrerelease,tagName,assets" | ConvertFrom-Json
  if ($r.isDraft -ne $true -or $r.isPrerelease -ne $false -or $r.tagName -cne $Version) { throw 'Expected an unpublished stable draft release.' }
  $r
}
function Check-Tag {
  # Resolve annotated or lightweight tags without trusting target_commitish from a release.
  $ref=Gh api "repos/$repo/git/ref/tags/$Version" | ConvertFrom-Json
  $obj=$ref.object
  for ($i=0; $obj.type -eq 'tag' -and $i -lt 5; $i++) { $t=Gh api "repos/$repo/git/tags/$($obj.sha)" | ConvertFrom-Json; $obj=$t.object }
  if ($obj.type -ne 'commit' -or $obj.sha -cne $ExpectedCommit) { throw 'Remote tag is not the explicitly approved commit.' }
}
function Assert-Assets($Release,$ExpectedNames) {
  if (@($Release.assets).Count -ne @($ExpectedNames).Count) { throw 'Unexpected draft assets.' }
  foreach ($name in $ExpectedNames) { if (@($Release.assets | Where-Object { $_.name -ceq $name }).Count -ne 1) { throw "Missing or duplicate asset: $name" } }
}
Check-Tag
$release=Get-Draft
Assert-Assets $release $names
$work=Join-Path ([IO.Path]::GetTempPath()) ('gateway-sign-'+[guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $work | Out-Null
try {
  $lines=@('local-first-ai-gateway-release-v1',"repository=$repo","version=$Version","commit=$ExpectedCommit")
  $hashes=@{}
  foreach ($name in $names) {
    Gh release download $Version --repo $repo --pattern $name --dir $work
    $file=Join-Path $work $name
    # Verify exact repository, workflow, main branch and approved commit, not merely a GitHub signature.
    Gh attestation verify $file --repo $repo --signer-workflow "$repo/.github/workflows/release.yml" --source-ref "refs/heads/main" --source-digest $ExpectedCommit --deny-self-hosted-runners
    $digest=(Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash.ToLowerInvariant()
    $hashes[$name]=$digest
    $lines+="$digest  $name"
  }
  foreach ($asset in @('local-first-ai-gateway-linux-x64.tar.gz','local-first-ai-gateway-windows-x64.zip')) {
    $checksum=(Get-Content -LiteralPath (Join-Path $work ($asset+'.sha256')) -Raw).Trim()
    if ($checksum -cnotmatch ('^([a-fA-F0-9]{64})[ \t]+\*?'+[regex]::Escape($asset)+'\z') -or $Matches[1] -ine $hashes[$asset]) { throw "Release checksum does not match artifact: $asset" }
  }
  Write-Host ($lines -join "`n")
  if ((Read-Host "Type $Version to authorize these exact build hashes and publish") -cne $Version) { throw 'Release authorization cancelled.' }
  $manifest=Join-Path $work 'release-manifest.txt'; $signature=Join-Path $work 'release-manifest.sig'
  $bytes=[Text.Encoding]::ASCII.GetBytes(($lines -join "`n")+"`n")
  [IO.File]::WriteAllBytes($manifest,$bytes)
  $rsa=[Security.Cryptography.X509Certificates.RSACertificateExtensions]::GetRSAPrivateKey($cert)
  try { if (!$rsa -or $rsa.KeySize -lt 2048) { throw 'Invalid RSA private key.' }; [IO.File]::WriteAllBytes($signature,$rsa.SignData($bytes,[Security.Cryptography.HashAlgorithmName]::SHA256,[Security.Cryptography.RSASignaturePadding]::Pkcs1)) } finally { if ($rsa) { $rsa.Dispose() } }
  Check-Tag
  Assert-Assets (Get-Draft) $names
  Gh release upload $Version --repo $repo $manifest $signature
  # Download all assets again from the draft and check exact bytes just before publication.
  $check=Join-Path $work 'recheck'; New-Item -ItemType Directory -Path $check | Out-Null
  $all=@($names)+@('release-manifest.txt','release-manifest.sig')
  Assert-Assets (Get-Draft) $all
  foreach ($name in $all) {
    Gh release download $Version --repo $repo --pattern $name --dir $check
    if ((Get-FileHash -LiteralPath (Join-Path $work $name) -Algorithm SHA256).Hash -cne (Get-FileHash -LiteralPath (Join-Path $check $name) -Algorithm SHA256).Hash) { throw 'Draft asset changed before publication.' }
  }
  Check-Tag
  Gh release edit $Version --repo $repo --draft=false --latest
  Write-Host "Signed release $Version published. Binary updaters can now install it."
} finally { Remove-Item -LiteralPath $work -Recurse -Force }

# No live GitHub writes. Exercise the real signer using a disposable certificate and mock CLI.
$ErrorActionPreference='Stop'
$root=Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
foreach ($name in @('prepare-release.ps1','publish-release.ps1','sign-and-publish-release.ps1')) {
  $tokens=$null; $errors=$null
  [Management.Automation.Language.Parser]::ParseFile((Join-Path $root ('tools/release/'+$name)),[ref]$tokens,[ref]$errors) | Out-Null
  if ($errors.Count) { throw ($errors | Out-String) }
}
. (Join-Path $root 'windows/release-signature.ps1')
$work=Join-Path ([IO.Path]::GetTempPath()) ('signing-flow-'+[guid]::NewGuid().ToString('N'))
$global:FixtureDraft=Join-Path $work 'draft'; New-Item -ItemType Directory -Path $global:FixtureDraft -Force | Out-Null
$global:FixtureCommit='a'*40; $global:FixtureTag='v1.3.1'; $global:FixturePublished=$false
$global:FixtureAttestations=0; $cert=$null
function global:gh.exe {
  $global:LASTEXITCODE=0
  $a=@($args)
  if ($a[0] -eq 'api') {
    if ($a.Count -ne 2 -or $a[1] -ne "repos/CantBeCorrect/local_first_ai_gateway/git/ref/tags/$global:FixtureTag") { throw 'Unexpected API arguments.' }
    @{object=@{type='commit';sha=$global:FixtureCommit}} | ConvertTo-Json -Compress; return
  }
  if ($a[0] -eq 'attestation' -and $a[1] -eq 'verify') {
    if ($a[[array]::IndexOf($a,'--source-digest')+1] -cne $global:FixtureCommit -or $a[[array]::IndexOf($a,'--source-ref')+1] -cne 'refs/heads/main' -or '--deny-self-hosted-runners' -notin $a) { throw 'Unexpected attestation scope.' }
    $global:FixtureAttestations++; return
  }
  if ($a[0] -ne 'release' -or $a[2] -cne $global:FixtureTag) { throw 'Unexpected mock CLI call.' }
  switch ($a[1]) {
    'view' {
      if ($a.Count -ne 7 -or $a[5] -cne '--json' -or $a[6] -cne 'isDraft,isPrerelease,tagName,assets') { throw 'JSON fields must be passed as a single native argument.' }
      @{isDraft=(!$global:FixturePublished);isPrerelease=$false;tagName=$global:FixtureTag;assets=@(Get-ChildItem -LiteralPath $global:FixtureDraft -File | ForEach-Object { @{name=$_.Name} })} | ConvertTo-Json -Depth 4 -Compress
    }
    'download' {
      $pattern=$a[[array]::IndexOf($a,'--pattern')+1]; $dest=$a[[array]::IndexOf($a,'--dir')+1]
      Copy-Item -LiteralPath (Join-Path $global:FixtureDraft $pattern) -Destination $dest
    }
    'upload' { Copy-Item -LiteralPath @($a[-2],$a[-1]) -Destination $global:FixtureDraft }
    'edit' { if ('--draft=false' -notin $a) { throw 'Unexpected publication command.' }; $global:FixturePublished=$true }
    default { throw 'Unexpected release command.' }
  }
}
function global:Read-Host { return $global:FixtureTag }
try {
  foreach ($name in @(Get-ReleaseAssetNames)) {
    if (!$name.EndsWith('.sha256')) { [IO.File]::WriteAllText((Join-Path $global:FixtureDraft $name),$name) }
  }
  foreach ($asset in @('local-first-ai-gateway-linux-x64.tar.gz','local-first-ai-gateway-windows-x64.zip')) {
    $digest=(Get-FileHash -LiteralPath (Join-Path $global:FixtureDraft $asset) -Algorithm SHA256).Hash.ToLowerInvariant()
    Set-Content -LiteralPath (Join-Path $global:FixtureDraft ($asset+'.sha256')) -Value "$digest  $asset" -Encoding ascii
  }
  $cert=New-SelfSignedCertificate -Type Custom -Subject 'CN=Disposable signing flow CI fixture' -KeyAlgorithm RSA -KeyLength 2048 -KeyUsage DigitalSignature -CertStoreLocation 'Cert:\CurrentUser\My'
  $public=Join-Path $work 'public.cer'; Export-Certificate -Cert $cert -FilePath $public | Out-Null
  & (Join-Path $root 'tools/release/sign-and-publish-release.ps1') -Version $global:FixtureTag -ExpectedCommit $global:FixtureCommit -CertificateThumbprint $cert.Thumbprint -ExpectedPublicSha256 (Get-FileHash -LiteralPath $public -Algorithm SHA256).Hash
  if (!$global:FixturePublished -or $global:FixtureAttestations -ne 5) { throw 'Draft not published after complete verification.' }
  foreach ($asset in @(Get-ReleaseAssetNames)) { Test-SignedRelease $global:FixtureDraft $public 'CantBeCorrect/local_first_ai_gateway' $global:FixtureTag $asset }
  Write-Host 'Mocked full signing flow, CLI argument shape, manifest and publication verified.'
} finally {
  Remove-Item Function:\gh.exe,Function:\Read-Host -ErrorAction SilentlyContinue
  if ($cert) { Remove-Item -LiteralPath ('Cert:\CurrentUser\My\'+$cert.Thumbprint) -DeleteKey -ErrorAction SilentlyContinue }
  Remove-Item -LiteralPath $work -Recurse -Force
}

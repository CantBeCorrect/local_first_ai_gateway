# Windows PowerShell 5.1 compatible. Certificate is a pinned public key, not a CA trust anchor.
function Get-ReleaseAssetNames {
  @('local-first-ai-gateway-linux-x64.tar.gz','local-first-ai-gateway-linux-x64.tar.gz.sha256','local-first-ai-gateway-windows-x64.zip','local-first-ai-gateway-windows-x64.zip.sha256','local-first-ai-gateway-home-assistant.zip')
}
function Test-SignedRelease([string]$Directory,[string]$Certificate,[string]$Repository,[string]$Tag,[string]$Asset) {
  $names=@(Get-ReleaseAssetNames)
  if ($Tag -cnotmatch '^v(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\z' -or $Repository -cnotmatch '^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\z' -or $Asset -cnotin $names) { throw 'Unexpected release identity.' }
  $manifest=Join-Path $Directory 'release-manifest.txt'; $signature=Join-Path $Directory 'release-manifest.sig'
  foreach ($entry in @(@{path=$Certificate;max=16384},@{path=$manifest;max=8192},@{path=$signature;max=1024})) {
    $file=Get-Item -LiteralPath $entry.path -ErrorAction Stop
    if ($file.PSIsContainer -or $file.Length -le 0 -or $file.Length -gt $entry.max) { throw 'Invalid release trust material.' }
  }
  $bytes=[IO.File]::ReadAllBytes($manifest)
  $cert=[Security.Cryptography.X509Certificates.X509Certificate2]::new([IO.File]::ReadAllBytes($Certificate))
  $rsa=[Security.Cryptography.X509Certificates.RSACertificateExtensions]::GetRSAPublicKey($cert)
  try {
    if (!$rsa -or $rsa.KeySize -lt 2048 -or !$rsa.VerifyData($bytes,[IO.File]::ReadAllBytes($signature),[Security.Cryptography.HashAlgorithmName]::SHA256,[Security.Cryptography.RSASignaturePadding]::Pkcs1)) { throw 'Release signature invalid.' }
  } finally { if ($rsa) { $rsa.Dispose() }; $cert.Dispose() }
  $lines=[Text.Encoding]::ASCII.GetString($bytes).Split("`n")
  if ($lines.Count -ne (5+$names.Count) -or $lines[0] -cne 'local-first-ai-gateway-release-v1' -or $lines[1] -cne "repository=$Repository" -or $lines[2] -cne "version=$Tag" -or $lines[3] -cnotmatch '^commit=[a-f0-9]{40}\z' -or $lines[-1] -cne '') { throw 'Signed release identity mismatch.' }
  $hashes=@{}
  for ($i=0; $i -lt $names.Count; $i++) {
    if ($lines[4+$i] -cnotmatch ('^([a-f0-9]{64})  '+[regex]::Escape($names[$i])+'\z')) { throw 'Invalid signed asset list.' }
    $hashes[$names[$i]]=$Matches[1]
  }
  if ((Get-FileHash -LiteralPath (Join-Path $Directory $Asset) -Algorithm SHA256).Hash -ine $hashes[$Asset]) { throw 'Signed asset digest mismatch.' }
}

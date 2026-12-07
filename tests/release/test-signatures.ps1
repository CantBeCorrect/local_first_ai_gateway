$ErrorActionPreference='Stop'
$root=Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
foreach ($file in @('windows/release-signature.ps1','tools/release/new-release-key.ps1','tools/release/sign-and-publish-release.ps1','windows/enable-auto-update.ps1','windows/auto-update-agent.ps1')) {
  $tokens=$null; $errors=$null
  [Management.Automation.Language.Parser]::ParseFile((Join-Path $root $file),[ref]$tokens,[ref]$errors) | Out-Null
  if ($errors.Count) { throw ($errors | Out-String) }
}
. (Join-Path $root 'windows/release-signature.ps1')
function Reject([scriptblock]$Action) { $failed=$false; try { & $Action } catch { $failed=$true }; if (!$failed) { throw 'Expected signature rejection.' } }
$work=Join-Path ([IO.Path]::GetTempPath()) ('signature-test-'+[guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $work | Out-Null
$cert=$null; $wrong=$null; $rsa=$null
try {
  $cert=New-SelfSignedCertificate -Type Custom -Subject 'CN=Disposable CI signature test' -KeyAlgorithm RSA -KeyLength 2048 -KeyUsage DigitalSignature -CertStoreLocation 'Cert:\CurrentUser\My'
  $wrong=New-SelfSignedCertificate -Type Custom -Subject 'CN=Disposable wrong key' -KeyAlgorithm RSA -KeyLength 2048 -KeyUsage DigitalSignature -CertStoreLocation 'Cert:\CurrentUser\My'
  $public=Join-Path $work 'public.cer'; $wrongPublic=Join-Path $work 'wrong.cer'
  Export-Certificate -Cert $cert -FilePath $public | Out-Null
  Export-Certificate -Cert $wrong -FilePath $wrongPublic | Out-Null
  $repo='CantBeCorrect/local_first_ai_gateway'; $tag='v1.3.0'; $names=@(Get-ReleaseAssetNames)
  $lines=@('local-first-ai-gateway-release-v1',"repository=$repo","version=$tag",('commit='+('a'*40)))
  foreach ($name in $names) { $path=Join-Path $work $name; [IO.File]::WriteAllText($path,$name); $lines+=((Get-FileHash $path -Algorithm SHA256).Hash.ToLowerInvariant()+'  '+$name) }
  $manifest=Join-Path $work 'release-manifest.txt'; $sig=Join-Path $work 'release-manifest.sig'
  $bytes=[Text.Encoding]::ASCII.GetBytes(($lines -join "`n")+"`n")
  [IO.File]::WriteAllBytes($manifest,$bytes)
  $rsa=[Security.Cryptography.X509Certificates.RSACertificateExtensions]::GetRSAPrivateKey($cert)
  [IO.File]::WriteAllBytes($sig,$rsa.SignData($bytes,[Security.Cryptography.HashAlgorithmName]::SHA256,[Security.Cryptography.RSASignaturePadding]::Pkcs1))
  foreach ($name in $names) { Test-SignedRelease $work $public $repo $tag $name }
  $asset=$names[2]
  Reject { Test-SignedRelease $work $wrongPublic $repo $tag $asset }
  Reject { Test-SignedRelease $work $public $repo 'v1.3.1' $asset }
  Reject { Test-SignedRelease $work $public 'other/repo' $tag $asset }
  [IO.File]::WriteAllText((Join-Path $work $asset),'tampered')
  Reject { Test-SignedRelease $work $public $repo $tag $asset }
  [IO.File]::WriteAllText((Join-Path $work $asset),$asset)
  [IO.File]::AppendAllText($manifest,'tampered')
  Reject { Test-SignedRelease $work $public $repo $tag $asset }
  [IO.File]::WriteAllBytes($manifest,$bytes)
  Remove-Item -LiteralPath $sig
  Reject { Test-SignedRelease $work $public $repo $tag $asset }
  Write-Host 'Windows signed manifest and negative signature tests passed.'
} finally {
  if ($rsa) { $rsa.Dispose() }
  foreach ($c in @($cert,$wrong)) { if ($c) { Remove-Item -LiteralPath ('Cert:\CurrentUser\My\'+$c.Thumbprint) -DeleteKey -ErrorAction SilentlyContinue } }
  Remove-Item -LiteralPath $work -Recurse -Force
}

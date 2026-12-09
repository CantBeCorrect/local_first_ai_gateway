# Copy to a trusted local directory outside the checkout. Run FROM the repository.
[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$Version)
$ErrorActionPreference='Stop'
if ($Version -cnotmatch '^v(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\z') { throw 'Invalid stable version.' }
function GitChecked { & git.exe @args; if ($LASTEXITCODE -ne 0) { throw 'Git command failed.' } }
function GhChecked { & gh.exe @args; if ($LASTEXITCODE -ne 0) { throw 'GitHub CLI command failed.' } }
$root=(GitChecked rev-parse --show-toplevel).Trim()
if ((GitChecked branch --show-current).Trim() -cne 'main' -or @(GitChecked status --porcelain).Count -ne 0) { throw 'Use a clean local main checkout.' }
$remote=(GitChecked remote get-url origin).Trim()
if ($remote -cnotmatch '^(https://github\.com/|git@github\.com:|ssh://git@github\.com/)CantBeCorrect/local_first_ai_gateway(?:\.git)?$') { throw 'Unexpected origin.' }
$manifest=Get-Content -LiteralPath (Join-Path $root 'custom_components/local_first_ai_gateway/manifest.json') -Raw | ConvertFrom-Json
if ('v'+$manifest.version -cne $Version) { throw 'Manifest version mismatch.' }
$sha=(GitChecked rev-parse HEAD).Trim()
if ($sha -cnotmatch '^[a-f0-9]{40}$') { throw 'Invalid commit.' }
$head=(GitChecked ls-remote origin refs/heads/main).Split("`t")[0]
if ($head -cne $sha) { throw 'Push the local main commit first.' }
$repo='CantBeCorrect/local_first_ai_gateway'
# Do not rely on server-side workflow/SHA/status filters for discovery.
# Retain exact workflow and commit validation on every returned run.
$pages=GhChecked api --paginate --slurp "repos/$repo/actions/runs?per_page=100" | ConvertFrom-Json
$approved=$false
foreach ($page in $pages) {
  foreach ($run in $page.workflow_runs) {
    if ($run.path -cne '.github/workflows/release.yml' -or $run.status -cne 'completed' -or $run.head_sha -cne $sha -or $run.head_branch -cne 'main' -or $run.event -cne 'push' -or $run.conclusion -cne 'success' -or $run.head_repository.full_name -cne $repo) { continue }
    if ($run.id -isnot [int] -and $run.id -isnot [long]) { continue }
    if ($run.id -le 0) { continue }
    $jobPages=GhChecked api --paginate --slurp "repos/$repo/actions/runs/$($run.id)/jobs?filter=latest&per_page=100" | ConvertFrom-Json
    $jobs=@(foreach ($jobPage in $jobPages) { $jobPage.jobs })
    $required=@('build','home_assistant','frontend','windows_agent','verified_build')
    if (@($required | Where-Object { $name=$_; $matchesForJob=@($jobs | Where-Object { $_.name -ceq $name }); $matchesForJob.Count -ne 1 -or $matchesForJob[0].status -cne 'completed' -or $matchesForJob[0].conclusion -cne 'success' }).Count -ne 0) { continue }
    $artifactPages=GhChecked api --paginate --slurp "repos/$repo/actions/runs/$($run.id)/artifacts?per_page=100" | ConvertFrom-Json
    $verified=@(foreach ($artifactPage in $artifactPages) { $artifactPage.artifacts | Where-Object { $_.name -ceq 'verified-release' } })
    if ($verified.Count -ne 1 -or $verified[0].expired -isnot [bool] -or $verified[0].expired) { continue }
    $approved=$true; break
  }
  if ($approved) { break }
}
if (!$approved) { throw 'Exact main commit has not passed all required CI jobs.' }
$public=Join-Path $PSScriptRoot 'release-public.cer'
$cert=[Security.Cryptography.X509Certificates.X509Certificate2]::new([IO.File]::ReadAllBytes($public))
try { $thumbprint=$cert.Thumbprint } finally { $cert.Dispose() }
$hash=(Get-FileHash -LiteralPath $public -Algorithm SHA256).Hash
$pin=Join-Path $PSScriptRoot 'signing-pin.json'
if (Test-Path -LiteralPath $pin) {
  $saved=Get-Content -LiteralPath $pin -Raw | ConvertFrom-Json
  if ($saved.thumbprint -ine $thumbprint -or $saved.sha256 -ine $hash) { throw 'Local signing certificate changed; use documented key rotation.' }
} else {
  Write-Host "Existing public certificate SHA256: $hash"
  if ((Read-Host 'Verify against your previously provisioned fingerprint; type TRUST to record it') -cne 'TRUST') { throw 'Trust not confirmed.' }
  @{thumbprint=$thumbprint;sha256=$hash} | ConvertTo-Json | Set-Content -LiteralPath $pin -Encoding ascii
}
if (!(Test-Path -LiteralPath ('Cert:\CurrentUser\My\'+$thumbprint))) { throw 'Signing certificate unavailable in this Windows user account.' }
$record=Join-Path $PSScriptRoot ('prepared-'+$Version+'.json')
if (Test-Path -LiteralPath $record) {
  $prior=Get-Content -LiteralPath $record -Raw | ConvertFrom-Json
  if ($prior.commit -cne $sha -or $prior.version -cne $Version) { throw 'Previously prepared release points at another commit; never move a release tag.' }
} else { @{version=$Version;commit=$sha;repository=$repo} | ConvertTo-Json | Set-Content -LiteralPath $record -Encoding ascii }
$existing=@(GitChecked tag --list $Version)
if ($existing.Count -eq 0) { GitChecked tag $Version $sha } else {
  $localTag=(GitChecked rev-parse --verify "refs/tags/$Version^{commit}").Trim()
  if ($localTag -cne $sha) { throw 'Existing local tag points at another commit.' }
}
GitChecked push origin "refs/tags/$Version"
Write-Host "Prepared $Version at $sha. Once the draft release exists, run publish-release.ps1 -Version $Version."

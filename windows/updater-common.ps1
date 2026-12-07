# Shared by the protected scheduled task and its offline tests.
function ConvertTo-StableVersion([string]$Tag) {
  if ($Tag -cnotmatch '^v(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\z') { throw 'Invalid stable release tag.' }
  return [version]$Tag.Substring(1)
}
function Read-AgentVersion([string]$Bin) {
  $tag=(Get-Content -LiteralPath (Join-Path $Bin 'release-version.txt') -Raw).Trim()
  $null=ConvertTo-StableVersion $tag
  return $tag
}
function Test-ReleaseHash([string]$Archive,[string]$ChecksumFile) {
  $line=(Get-Content -LiteralPath $ChecksumFile -Raw).Trim()
  if ($line -match '^([a-fA-F0-9]{64})[ \t]+\*?local-first-ai-gateway-windows-x64\.zip\z') { $expected=$Matches[1] } else { throw 'Invalid release checksum format.' }
  if ((Get-FileHash -LiteralPath $Archive -Algorithm SHA256).Hash -ne $expected) { throw 'Release SHA-256 mismatch.' }
}
function Expand-VerifiedAgent([string]$Archive,[string]$Destination,[string]$Tag) {
  Add-Type -AssemblyName System.IO.Compression.FileSystem
  $zip=[IO.Compression.ZipFile]::OpenRead($Archive)
  try {
    $names=[Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    [long]$total=0
    if ($zip.Entries.Count -gt 8192) { throw 'Too many ZIP entries.' }
    foreach ($entry in $zip.Entries) {
      $name=$entry.FullName.Replace('\','/')
      $parts=$name.TrimEnd('/').Split('/')
      if (!$name -or $name.StartsWith('/') -or $name.Contains(':') -or $name -match '[\x00-\x1f]' -or @($parts | Where-Object { !$_.Length -or $_ -eq '.' -or $_ -eq '..' -or $_ -match '[. ]$' -or $_ -match '^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\.|$)' }).Count -gt 0) { throw 'Unsafe ZIP path.' }
      if (!$names.Add($name.TrimEnd('/'))) { throw 'Duplicate ZIP path.' }
      # Reject Unix symlinks and Windows reparse point attributes.
      if ((($entry.ExternalAttributes -shr 16) -band 0xF000) -eq 0xA000 -or ($entry.ExternalAttributes -band 0x400) -ne 0) { throw 'Unsafe ZIP entry type.' }
      $total+=$entry.Length
      if ($total -gt 1GB) { throw 'Expanded release exceeds size limit.' }
    }
  } finally { $zip.Dispose() }
  [IO.Compression.ZipFile]::ExtractToDirectory($Archive,$Destination)
  $bin=Join-Path $Destination 'agent'
  if ((Read-AgentVersion $bin) -cne $Tag -or !(Test-Path -LiteralPath (Join-Path $bin 'LocalFirstAiGateway.Agent.exe') -PathType Leaf)) { throw 'Release binary/version marker mismatch.' }
  return $bin
}

# Each runtime is immutable once selected. Called only from the independently
# verified bootstrap or after signed archive verification under the update lock.
function Stage-UpdaterRuntime([string]$Source,[string]$Root,[string]$Version) {
  $null=ConvertTo-StableVersion $Version
  $name='runtime-'+$Version+'-'+[guid]::NewGuid().ToString('N')
  $dir=Join-Path $Root $name
  New-Item -ItemType Directory -Path $dir | Out-Null
  try {
    foreach ($script in @('update-worker.ps1','updater-common.ps1','upgrade-agent.ps1')) {
      $file=Join-Path $Source $script
      $item=Get-Item -LiteralPath $file -ErrorAction Stop
      if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $item.Length -gt 1MB) { throw 'Unsafe runtime file.' }
      $tokens=$null; $errors=$null
      [System.Management.Automation.Language.Parser]::ParseFile($file,[ref]$tokens,[ref]$errors) | Out-Null
      if ($errors.Count -ne 0) { throw 'Invalid updater runtime script.' }
      Copy-Item -LiteralPath $file -Destination $dir
    }
    return $name
  } catch { Remove-Item -LiteralPath $dir -Recurse -Force; throw }
}
function Select-UpdaterRuntime([string]$Root,[string]$Name) {
  if ($Name -cnotmatch '^runtime-v(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})-[a-f0-9]{32}\z' -or !(Test-Path -LiteralPath (Join-Path $Root ($Name+'\update-worker.ps1')) -PathType Leaf)) { throw 'Invalid runtime selection.' }
  $pointer=Join-Path $Root 'runtime-current.txt'
  $temp=Join-Path $Root ('pointer-'+[guid]::NewGuid().ToString('N'))
  $oldName=if (Test-Path -LiteralPath $pointer) { (Get-Content -LiteralPath $pointer -Raw).Trim() } else { '' }
  try {
    $stream=[IO.File]::Open($temp,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
    try { $bytes=[Text.Encoding]::ASCII.GetBytes($Name); $stream.Write($bytes,0,$bytes.Length); $stream.Flush($true) } finally { $stream.Dispose() }
    if (Test-Path -LiteralPath $pointer) { [IO.File]::Replace($temp,$pointer,$pointer+'.previous') } else { [IO.File]::Move($temp,$pointer) }
  } finally { if (Test-Path -LiteralPath $temp) { Remove-Item -LiteralPath $temp -Force } }
  try { foreach ($dir in @(Get-ChildItem -LiteralPath $Root -Directory -Force)) {
    if ($dir.Name -cnotin @($Name,$oldName) -and $dir.Name -cmatch '^runtime-v(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})-[a-f0-9]{32}\z' -and !($dir.Attributes -band [IO.FileAttributes]::ReparsePoint) -and !(Get-ChildItem -LiteralPath $dir.FullName -Recurse -Force -Attributes ReparsePoint | Select-Object -First 1)) {
      Remove-Item -LiteralPath $dir.FullName -Recurse -Force -ErrorAction SilentlyContinue
    }
  } } catch { Write-Warning "Inactive updater runtime cleanup deferred." }
}

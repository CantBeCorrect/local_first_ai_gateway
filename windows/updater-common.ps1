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

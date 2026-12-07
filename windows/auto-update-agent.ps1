# Stable, locally provisioned launcher. No network downloads or trust-anchor replacement here.
[CmdletBinding()]
param()
$ErrorActionPreference='Stop'
if (-not ([Security.Principal.WindowsIdentity]::GetCurrent().IsSystem)) { throw 'Updater requires LocalSystem.' }
$root=$PSScriptRoot
$expected=Join-Path $env:ProgramData 'LocalFirstAiGatewayAgent\updater'
if ($root -ine $expected) { throw 'Run only from the protected updater directory.' }
$pointer=Join-Path $root 'runtime-current.txt'
$name=(Get-Content -LiteralPath $pointer -Raw).Trim()
if ($name -cnotmatch '^runtime-(v(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8}))-[a-f0-9]{32}\z') { throw 'Invalid protected runtime pointer.' }
$version=$Matches[1]
$dir=Join-Path $root $name
$worker=Join-Path $dir 'update-worker.ps1'
if ((Get-Item -LiteralPath $dir -Force).Attributes -band [IO.FileAttributes]::ReparsePoint -or (Get-ChildItem -LiteralPath $dir -Force -Recurse -Attributes ReparsePoint | Select-Object -First 1)) { throw 'Unsafe updater runtime.' }
& $worker -UpdaterRoot $root -RuntimeVersion $version

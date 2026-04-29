param(
  [string]$GameDir = "D:\Steam\steamapps\common\Dishonored"
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ReleaseDir = Join-Path $ScriptDir "release"

if (!(Test-Path $ReleaseDir)) {
  throw "Release directory not found: $ReleaseDir"
}

if (!(Test-Path $GameDir)) {
  throw "Game directory not found: $GameDir"
}

$ReleaseRoot = (Resolve-Path -LiteralPath $ReleaseDir).Path.TrimEnd('\', '/')
$Stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$BackupDir = Join-Path $ScriptDir "backup_$Stamp"
New-Item -ItemType Directory -Path $BackupDir | Out-Null

Get-ChildItem -Path $ReleaseDir -Recurse -File | ForEach-Object {
  $Rel = $_.FullName.Substring($ReleaseRoot.Length).TrimStart('\', '/')
  $Target = Join-Path $GameDir $Rel
  $Backup = Join-Path $BackupDir $Rel
  if (Test-Path $Target) {
    New-Item -ItemType Directory -Path (Split-Path -Parent $Backup) -Force | Out-Null
    Copy-Item -LiteralPath $Target -Destination $Backup -Force
  }
  New-Item -ItemType Directory -Path (Split-Path -Parent $Target) -Force | Out-Null
  Copy-Item -LiteralPath $_.FullName -Destination $Target -Force
}

Write-Host "Installed Dishonored Thai localization files."
Write-Host "Backup created at: $BackupDir"

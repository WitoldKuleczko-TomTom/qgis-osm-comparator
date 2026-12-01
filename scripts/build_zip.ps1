# Builds an installable plugin ZIP: build\osm_feature_comparator-<version>.zip
# The archive contains the top-level folder "osm_feature_comparator/" (required by QGIS).
# Usage:  powershell -ExecutionPolicy Bypass -File scripts\build_zip.ps1
$ErrorActionPreference = "Stop"

$root    = Split-Path -Parent $PSScriptRoot
$plugin  = "osm_feature_comparator"
$src     = Join-Path $root $plugin
$meta    = Get-Content (Join-Path $src "metadata.txt") -Encoding UTF8
$version = ($meta | Where-Object { $_ -match '^version=' }) -replace '^version=', ''
if (-not $version) { throw "version= not found in metadata.txt" }

$build   = Join-Path $root "build"
$stage   = Join-Path $build "stage"
$zip     = Join-Path $build "$plugin-$version.zip"

if (Test-Path $stage) { Remove-Item -Recurse -Force $stage }
New-Item -ItemType Directory -Force (Join-Path $stage $plugin) | Out-Null

Get-ChildItem $src -Recurse -File |
    Where-Object { $_.FullName -notmatch '\\__pycache__\\' -and $_.Extension -notin '.pyc', '.pyo' } |
    ForEach-Object {
        $rel  = $_.FullName.Substring($src.Length + 1)
        $dest = Join-Path (Join-Path $stage $plugin) $rel
        New-Item -ItemType Directory -Force (Split-Path $dest) | Out-Null
        Copy-Item $_.FullName $dest
    }

if (Test-Path $zip) { Remove-Item -Force $zip }
Compress-Archive -Path (Join-Path $stage $plugin) -DestinationPath $zip
Remove-Item -Recurse -Force $stage
Write-Host "Built $zip"

# Builds an installable plugin ZIP: build\osm_feature_comparator-<version>.zip
# The archive contains the top-level folder "osm_feature_comparator/" (required by QGIS).
# Entries are written with forward slashes: Compress-Archive in Windows PowerShell 5.1 uses
# backslashes, which macOS/Linux QGIS reads as flat file names ("Root folder not found").
# Usage:  powershell -ExecutionPolicy Bypass -File scripts\build_zip.ps1
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem

$root    = Split-Path -Parent $PSScriptRoot
$plugin  = "osm_feature_comparator"
$src     = Join-Path $root $plugin
$meta    = Get-Content (Join-Path $src "metadata.txt") -Encoding UTF8
$version = ($meta | Where-Object { $_ -match '^version=' }) -replace '^version=', ''
if (-not $version) { throw "version= not found in metadata.txt" }

$build   = Join-Path $root "build"
$zip     = Join-Path $build "$plugin-$version.zip"
New-Item -ItemType Directory -Force $build | Out-Null
if (Test-Path $zip) { Remove-Item -Force $zip }

$files = Get-ChildItem $src -Recurse -File |
    Where-Object { $_.FullName -notmatch '\\__pycache__\\' -and $_.Extension -notin '.pyc', '.pyo' } |
    Sort-Object FullName

$archive = [System.IO.Compression.ZipFile]::Open($zip, [System.IO.Compression.ZipArchiveMode]::Create)
try {
    # explicit directory entries, then files, all with "/" separators
    $dirs = @("$plugin/")
    foreach ($f in $files) {
        $rel = $f.DirectoryName.Substring($src.Length).TrimStart('\').Replace('\', '/')
        if ($rel) { $dirs += "$plugin/$rel/" }
    }
    foreach ($d in ($dirs | Select-Object -Unique)) { [void]$archive.CreateEntry($d) }
    foreach ($f in $files) {
        $name = "$plugin/" + $f.FullName.Substring($src.Length + 1).Replace('\', '/')
        [void][System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
            $archive, $f.FullName, $name, [System.IO.Compression.CompressionLevel]::Optimal)
    }
    $license = Join-Path $root "LICENSE"
    if (Test-Path $license) {
        [void][System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
            $archive, $license, "$plugin/LICENSE", [System.IO.Compression.CompressionLevel]::Optimal)
    }
} finally {
    $archive.Dispose()
}
Write-Host "Built $zip"

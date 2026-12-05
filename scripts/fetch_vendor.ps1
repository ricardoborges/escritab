# Fetch and vendor frontend runtime libraries into app/static/vendor/ so EscriTab works 100% offline.
$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$VendorDir = Join-Path $RepoRoot "app\static\vendor"
$TmpDir = Join-Path ([System.IO.Path]::GetTempPath()) ("escritab-vendor-" + [guid]::NewGuid().ToString("N"))

New-Item -ItemType Directory -Force -Path $TmpDir | Out-Null
New-Item -ItemType Directory -Force -Path $VendorDir | Out-Null

try {
    Push-Location $TmpDir

    Write-Host "Downloading npm tarballs..."
    $alphaTgz = (npm pack "@coderline/alphatab@1.9.0" --silent | Select-Object -Last 1).Trim()
    $waveTgz  = (npm pack "wavesurfer.js@7.8.6" --silent | Select-Object -Last 1).Trim()
    $synthTgz = (npm pack "js-synthesizer@1.11.0" --silent | Select-Object -Last 1).Trim()

    # 1. AlphaTab 1.9.0 (dist scripts, workers/worklets, Bravura fonts, Sonivox soundfont)
    $alphaExtract = Join-Path $TmpDir "alphatab"
    New-Item -ItemType Directory -Force -Path $alphaExtract | Out-Null
    tar -xzf $alphaTgz -C $alphaExtract
    $alphaDest = Join-Path $VendorDir "alphatab"
    if (Test-Path $alphaDest) { Remove-Item -Recurse -Force $alphaDest }
    New-Item -ItemType Directory -Force -Path $alphaDest | Out-Null
    Get-ChildItem (Join-Path $alphaExtract "package\dist") -File | Where-Object {
        $_.Name -in @("alphaTab.min.js", "alphaTab.min.mjs", "alphaTab.core.min.mjs", "alphaTab.worker.min.mjs", "alphaTab.worklet.min.mjs")
    } | Copy-Item -Destination $alphaDest -Force
    Copy-Item -Recurse -Force (Join-Path $alphaExtract "package\dist\font") (Join-Path $alphaDest "font")
    Copy-Item -Recurse -Force (Join-Path $alphaExtract "package\dist\soundfont") (Join-Path $alphaDest "soundfont")

    # 2. WaveSurfer.js 7.8.6 (wavesurfer.min.js + plugins/regions.min.js)
    $waveExtract = Join-Path $TmpDir "wavesurfer"
    New-Item -ItemType Directory -Force -Path $waveExtract | Out-Null
    tar -xzf $waveTgz -C $waveExtract
    $waveDest = Join-Path $VendorDir "wavesurfer"
    if (Test-Path $waveDest) { Remove-Item -Recurse -Force $waveDest }
    New-Item -ItemType Directory -Force -Path (Join-Path $waveDest "plugins") | Out-Null
    Copy-Item -Force (Join-Path $waveExtract "package\dist\wavesurfer.min.js") (Join-Path $waveDest "wavesurfer.min.js")
    Copy-Item -Force (Join-Path $waveExtract "package\dist\plugins\regions.min.js") (Join-Path $waveDest "plugins\regions.min.js")

    # 3. js-synthesizer 1.11.0 + libfluidsynth WASM
    $synthExtract = Join-Path $TmpDir "jssynth"
    New-Item -ItemType Directory -Force -Path $synthExtract | Out-Null
    tar -xzf $synthTgz -C $synthExtract
    $synthDest = Join-Path $VendorDir "js-synthesizer"
    if (Test-Path $synthDest) { Remove-Item -Recurse -Force $synthDest }
    New-Item -ItemType Directory -Force -Path (Join-Path $synthDest "dist") | Out-Null
    New-Item -ItemType Directory -Force -Path (Join-Path $synthDest "externals") | Out-Null
    Get-ChildItem (Join-Path $synthExtract "package\dist") -File | Where-Object {
        $_.Name -like "js-synthesizer*.min.js" -or $_.Name -like "*.worklet*.js"
    } | Copy-Item -Destination (Join-Path $synthDest "dist") -Force
    Get-ChildItem (Join-Path $synthExtract "package\externals") -File | Where-Object {
        $_.Name -eq "libfluidsynth-2.4.6.js"
    } | Copy-Item -Destination (Join-Path $synthDest "externals") -Force

    Write-Host "Vendored assets ready in $VendorDir"
}
finally {
    Pop-Location -ErrorAction SilentlyContinue
    if (Test-Path $TmpDir) { Remove-Item -Recurse -Force $TmpDir -ErrorAction SilentlyContinue }
}

# Stage Python backend source, prebuilt Dettato wheel (so target PCs don't need git), uv.exe, and ffmpeg.exe
# into src-tauri/resources_bundle/ before `tauri build`.
$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$BundleDir = Join-Path $RepoRoot "src-tauri\resources_bundle"
$BackendDest = Join-Path $BundleDir "backend"
$BinDest = Join-Path $BundleDir "bin"
$WheelsDest = Join-Path $BackendDest "wheels"

if (Test-Path $BundleDir) {
    Remove-Item -Recurse -Force $BundleDir
}
New-Item -ItemType Directory -Force -Path (Join-Path $BackendDest "app") | Out-Null
New-Item -ItemType Directory -Force -Path $BinDest | Out-Null
New-Item -ItemType Directory -Force -Path $WheelsDest | Out-Null
Set-Content -Path (Join-Path $BundleDir ".keep") -Value "keep" -Encoding ASCII

Write-Host "1/4 Copying Python backend (app/)..."
Get-ChildItem -Path (Join-Path $RepoRoot "app") -Force | Where-Object { $_.Name -ne "__pycache__" } | ForEach-Object {
    Copy-Item -Path $_.FullName -Destination (Join-Path $BackendDest "app\$($_.Name)") -Recurse -Force
}
Get-ChildItem -Path (Join-Path $BackendDest "app") -Recurse -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force

Copy-Item -Force (Join-Path $RepoRoot "pyproject.toml") (Join-Path $BackendDest "pyproject.toml")

Write-Host "2/4 Staging local wheel for Dettato (avoids requiring git on user machines)..."
$DettatoWheel = $null
$uvCacheDir = (& uv cache dir 2>$null | Select-Object -First 1)
if ($uvCacheDir -and (Test-Path $uvCacheDir)) {
    $CachedWhl = Get-ChildItem -Path $uvCacheDir -Recurse -Filter "dettato-*.whl" -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($CachedWhl) {
        Copy-Item -Force $CachedWhl.FullName (Join-Path $WheelsDest $CachedWhl.Name)
        $DettatoWheel = Get-Item (Join-Path $WheelsDest $CachedWhl.Name)
    }
}

if (-not $DettatoWheel) {
    $gitCmd = Get-Command git -ErrorAction SilentlyContinue
    if ($gitCmd) {
        $TmpClone = Join-Path ([System.IO.Path]::GetTempPath()) ("dettato-build-" + [guid]::NewGuid().ToString("N"))
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        & git clone --quiet https://github.com/kobimusic/dettato $TmpClone
        if ($LASTEXITCODE -eq 0) {
            Push-Location $TmpClone
            & git checkout --quiet 9b724251794f2bbd5eaa43e54734e5a251829130
            & uv build --wheel --out-dir $WheelsDest | Out-Null
            Pop-Location
        }
        $ErrorActionPreference = $prevEap
        Remove-Item -Recurse -Force $TmpClone -ErrorAction SilentlyContinue
        $DettatoWheel = Get-ChildItem -Path $WheelsDest -Filter "dettato-*.whl" -ErrorAction SilentlyContinue | Select-Object -First 1
    }
}

if ($DettatoWheel) {
    $WheelRel = "./wheels/$($DettatoWheel.Name)"
    $PyprojPath = Join-Path $BackendDest "pyproject.toml"
    $PyprojText = Get-Content -Raw -Encoding UTF8 $PyprojPath
    $PyprojText = $PyprojText -replace 'dettato\s*=\s*\{[^\}]+\}', "dettato = { path = `"$WheelRel`" }"
    Set-Content -Path $PyprojPath -Value $PyprojText -Encoding UTF8
    Write-Host "   Embedded wheel: $($DettatoWheel.Name)"
} else {
    Copy-Item -Force (Join-Path $RepoRoot "uv.lock") (Join-Path $BackendDest "uv.lock")
}

Write-Host "3/4 Bundling uv.exe..."
$UvExe = (Get-Command uv -ErrorAction Stop).Source
Copy-Item -Force $UvExe (Join-Path $BinDest "uv.exe")

Write-Host "4/4 Bundling ffmpeg.exe / ffprobe.exe (if available)..."
$ffmpegCmd = Get-Command "ffmpeg" -ErrorAction SilentlyContinue
if ($ffmpegCmd -and (Test-Path $ffmpegCmd.Source)) {
    $ffmpegDir = Split-Path -Parent $ffmpegCmd.Source
    foreach ($tool in @("ffmpeg.exe", "ffprobe.exe")) {
        $srcTool = Join-Path $ffmpegDir $tool
        if (Test-Path $srcTool) {
            Copy-Item -Force $srcTool (Join-Path $BinDest $tool)
            Write-Host "   Bundled: $tool"
        }
    }
    # Shared FFmpeg builds load avcodec/avformat/avutil/swresample DLLs from the same folder
    Get-ChildItem -Path $ffmpegDir -Filter "*.dll" -File -ErrorAction SilentlyContinue | ForEach-Object {
        Copy-Item -Force $_.FullName (Join-Path $BinDest $_.Name)
    }
}

$Stamp = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds().ToString()
Set-Content -Path (Join-Path $BundleDir "bundle_stamp.txt") -Value $Stamp -Encoding ASCII

Write-Host "Resources bundle ready at $BundleDir"

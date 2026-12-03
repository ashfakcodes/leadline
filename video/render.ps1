$ErrorActionPreference = "Stop"

$VideoDir = Split-Path -Parent $MyInvocation.MyCommand.Path

# Fallback to bundled ffmpeg/ffprobe binaries when not already on PATH
$ExtraBins = @(
    "C:\Program Files\Recordly\resources\app.asar.unpacked\node_modules\ffmpeg-static",
    "C:\Program Files\Recordly\resources\app.asar.unpacked\node_modules\ffprobe-static\bin\win32\x64"
)
foreach ($binDir in $ExtraBins) {
    if ((Test-Path $binDir) -and ($env:PATH -notlike "*$binDir*")) {
        $env:PATH = "$binDir;$env:PATH"
    }
}

Push-Location $VideoDir
try {
    if ($env:CAPTURE_SHOTS -eq "1") {
        Write-Host "Capturing crisp 2x HiDPI (2880x1620) screenshots from running Leadline server..."
        node (Join-Path $VideoDir "capture-shots.mjs")
    }
    Write-Host "Checking HyperFrames environment..."
    npx.cmd --yes hyperframes@latest doctor --json
    Write-Host "Auditing HTML composition..."
    npx.cmd --yes hyperframes@latest check
    Write-Host "Rendering 1080p MP4 via HyperFrames..."
    npx.cmd --yes hyperframes@latest render --output leadline-demo.mp4
    Write-Host "Done! Output written to: $(Join-Path $VideoDir 'leadline-demo.mp4')"
}
finally {
    Pop-Location
}

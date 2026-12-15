param(
    [string]$OutputDirectory = ""
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$PythonExe = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $PythonExe)) {
    $PythonCommand = Get-Command python -ErrorAction SilentlyContinue
    if (-not $PythonCommand) {
        throw "Python bulunamadı: $PythonExe"
    }
    $PythonExe = $PythonCommand.Source
}

$CloudflaredCandidates = @(
    (Join-Path ${env:ProgramFiles(x86)} "cloudflared\cloudflared.exe"),
    (Join-Path $env:ProgramFiles "cloudflared\cloudflared.exe"),
    (Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Links\cloudflared.exe")
)
$CloudflaredExe = $CloudflaredCandidates | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -First 1
if (-not $CloudflaredExe) {
    throw "cloudflared.exe bulunamadı. Önce winget install Cloudflare.cloudflared komutunu çalıştırın."
}

if (-not $OutputDirectory) {
    $OutputDirectory = Join-Path (Split-Path -Parent $ProjectRoot) "outputs"
}
$OutputDirectory = [System.IO.Path]::GetFullPath($OutputDirectory)
New-Item -ItemType Directory -Force -Path $OutputDirectory | Out-Null

Push-Location $ProjectRoot
try {
    & $PythonExe -m PyInstaller --noconfirm --clean --onefile --windowed `
        --name MusavirGundem `
        --icon "app\web\static\branding\mali-gundem.ico" `
        --add-data "config;config" `
        --add-data "app\web\templates;app\web\templates" `
        --add-data "app\web\static;app\web\static" `
        --add-binary "$CloudflaredExe;." `
        --collect-all "apscheduler" `
        --collect-all "tzdata" `
        --hidden-import "pystray._win32" `
        --collect-data "webview" `
        --hidden-import "webview.platforms.winforms" `
        --hidden-import "webview.platforms.edgechromium" `
        app\desktop_launcher.py
    if ($LASTEXITCODE -ne 0) { throw "Uygulama EXE derlemesi başarısız oldu." }

    & $PythonExe -m PyInstaller --noconfirm --clean --onefile --windowed `
        --name MusavirGundem-Kurulum `
        --icon "app\web\static\branding\mali-gundem.ico" `
        --add-data "dist\MusavirGundem.exe;payload" `
        --add-data "packaging\THIRD_PARTY_NOTICES.txt;payload" `
        packaging\installer_app.py
    if ($LASTEXITCODE -ne 0) { throw "Kurulum EXE derlemesi başarısız oldu." }

    Copy-Item -LiteralPath "dist\MusavirGundem-Kurulum.exe" -Destination $OutputDirectory -Force
    $Hash = Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $OutputDirectory "MusavirGundem-Kurulum.exe")
    $Hash.Hash | Set-Content -Encoding ascii -LiteralPath (Join-Path $OutputDirectory "MusavirGundem-Kurulum.exe.sha256")
    Write-Host "Kurulum paketi hazır: $OutputDirectory\MusavirGundem-Kurulum.exe"
    Write-Host "SHA256: $($Hash.Hash)"
}
finally {
    Pop-Location
}

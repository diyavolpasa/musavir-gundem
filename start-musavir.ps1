[CmdletBinding()]
param(
    [switch]$CheckOnly,
    [switch]$BrowserMode
)

$ErrorActionPreference = "Stop"

trap {
    Write-Host ""
    Write-Host "Baslatma hatasi:" -ForegroundColor Red
    Write-Host $_.Exception.Message
    Read-Host "Kapatmak icin ENTER"
    exit 1
}

$projectDirectory = Split-Path -Parent $MyInvocation.MyCommand.Path
$pythonPath = Join-Path $projectDirectory ".venv\Scripts\python.exe"
$dataDirectory = Join-Path $projectDirectory ".data"
$logDirectory = Join-Path $dataDirectory "launcher-logs"
$publicUrlFile = Join-Path $dataDirectory "guncel-dis-adres.txt"

# Existing shortcuts now open the desktop window. The previous browser/tunnel
# launcher remains available explicitly with -BrowserMode.
if (-not $BrowserMode) {
    if (-not (Test-Path -LiteralPath $pythonPath)) {
        throw "Python ortami bulunamadi: $pythonPath"
    }
    if ($CheckOnly) {
        & $pythonPath -c "import webview; from app.services.desktop_runtime import webview2_available; print('WebView2:', webview2_available())"
        exit $LASTEXITCODE
    }
    $env:MUSAVIR_GUNDEM_DATA_DIR = $dataDirectory
    $pythonWindowPath = Join-Path $projectDirectory ".venv\Scripts\pythonw.exe"
    Start-Process -FilePath $pythonWindowPath -ArgumentList @("-m", "app.desktop_launcher") -WorkingDirectory $projectDirectory -WindowStyle Hidden
    exit 0
}
$tunnelPidFile = Join-Path $dataDirectory "cloudflared.pid"
$cloudflaredCandidates = @(
    "C:\Program Files (x86)\cloudflared\cloudflared.exe",
    "C:\Program Files\cloudflared\cloudflared.exe",
    (Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Links\cloudflared.exe")
)

function Find-Cloudflared {
    foreach ($candidate in $cloudflaredCandidates) {
        if (Test-Path -LiteralPath $candidate) {
            return $candidate
        }
    }

    $command = Get-Command cloudflared -ErrorAction SilentlyContinue
    if ($null -ne $command) {
        return $command.Source
    }

    return $null
}

function Test-LocalApplication {
    try {
        $response = Invoke-WebRequest `
            -Uri "http://127.0.0.1:8765/healthz" `
            -UseBasicParsing `
            -TimeoutSec 2
        return $response.StatusCode -eq 200
    }
    catch {
        return $false
    }
}

function Get-LocalApplicationProcessId {
    $listener = Get-NetTCPConnection `
        -LocalAddress "127.0.0.1" `
        -LocalPort 8765 `
        -State Listen `
        -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($null -ne $listener) {
        return [int]$listener.OwningProcess
    }

    $line = netstat -ano -p tcp |
        Select-String -Pattern "^\s*TCP\s+127\.0\.0\.1:8765\s+\S+\s+LISTENING\s+(\d+)\s*$" |
        Select-Object -First 1
    if ($null -ne $line -and $line.Matches.Count -gt 0) {
        return [int]$line.Matches[0].Groups[1].Value
    }
    return $null
}

function Stop-LocalApplication {
    if (-not (Test-LocalApplication)) {
        return
    }
    $listenerPid = Get-LocalApplicationProcessId
    if ($null -eq $listenerPid) {
        throw "8765 portundaki eski uygulama islemi belirlenemedi. Gorev Yoneticisinden Python islemlerini kapatip tekrar deneyin."
    }
    Write-Host "Onceki yerel uygulama surumu kapatiliyor..." -ForegroundColor Yellow
    Stop-Process -Id $listenerPid -Force -ErrorAction Stop
    $deadline = (Get-Date).AddSeconds(10)
    while ((Get-Date) -lt $deadline -and (Test-LocalApplication)) {
        Start-Sleep -Milliseconds 250
    }
    if (Test-LocalApplication) {
        throw "Eski yerel uygulama 8765 portunu serbest birakmadi."
    }
}

function Test-PublicApplication {
    param([string]$BaseUrl)

    try {
        $response = Invoke-WebRequest `
            -Uri "$($BaseUrl.TrimEnd('/'))/healthz" `
            -UseBasicParsing `
            -TimeoutSec 5
        return $response.StatusCode -eq 200
    }
    catch {
        return $false
    }
}

function Read-LogText {
    param([string[]]$Paths)

    $parts = foreach ($path in $Paths) {
        if (Test-Path -LiteralPath $path) {
            Get-Content -LiteralPath $path -Raw -ErrorAction SilentlyContinue
        }
    }
    return ($parts -join "`n")
}

function Stop-OwnedProcess {
    param([System.Diagnostics.Process]$Process)

    if ($null -ne $Process -and -not $Process.HasExited) {
        Stop-Process -Id $Process.Id -Force -ErrorAction SilentlyContinue
        $Process.WaitForExit(5000) | Out-Null
    }
}

function Stop-StaleOwnedTunnel {
    if (-not (Test-Path -LiteralPath $tunnelPidFile)) {
        return
    }

    $savedPidText = (Get-Content -LiteralPath $tunnelPidFile -Raw).Trim()
    $savedPid = 0
    if ([int]::TryParse($savedPidText, [ref]$savedPid)) {
        $savedProcess = Get-Process -Id $savedPid -ErrorAction SilentlyContinue
        if ($null -ne $savedProcess -and $savedProcess.ProcessName -eq "cloudflared") {
            Write-Host "Onceki baslatmadan kalan Cloudflare tuneli kapatiliyor..." -ForegroundColor Yellow
            Stop-Process -Id $savedPid -Force -ErrorAction SilentlyContinue
            $savedProcess.WaitForExit(5000) | Out-Null
        }
    }
    Remove-Item -LiteralPath $tunnelPidFile -Force -ErrorAction SilentlyContinue
}

$cloudflaredPath = Find-Cloudflared
if (-not (Test-Path -LiteralPath $pythonPath)) {
    throw "Python ortami bulunamadi: $pythonPath"
}
if ($null -eq $cloudflaredPath) {
    throw "cloudflared bulunamadi. Once winget install --id Cloudflare.cloudflared komutunu calistirin."
}

if ($CheckOnly) {
    Write-Host "Baslatma dosyasi hazir."
    Write-Host "Python: $pythonPath"
    Write-Host "Cloudflare: $cloudflaredPath"
    exit 0
}

Stop-StaleOwnedTunnel
$existingTunnel = Get-Process cloudflared -ErrorAction SilentlyContinue
if ($null -ne $existingTunnel) {
    Write-Host "Bu uygulamaya ait olmayan bir Cloudflare islemi zaten calisiyor." -ForegroundColor Yellow
    Write-Host "Gorev Yoneticisi > Ayrintilar bolumunden cloudflared.exe islemini kontrol edin."
    Read-Host "Kapatmak icin ENTER"
    exit 1
}

New-Item -ItemType Directory -Path $logDirectory -Force | Out-Null
$launchId = "{0}-{1}" -f (Get-Date -Format "yyyyMMdd-HHmmss"), $PID
$appOutputLog = Join-Path $logDirectory "$launchId-app-output.log"
$appErrorLog = Join-Path $logDirectory "$launchId-app-error.log"
$tunnelOutputLog = Join-Path $logDirectory "$launchId-tunnel-output.log"
$tunnelErrorLog = Join-Path $logDirectory "$launchId-tunnel-error.log"
foreach ($logPath in @($appOutputLog, $appErrorLog, $tunnelOutputLog, $tunnelErrorLog)) {
    Set-Content -LiteralPath $logPath -Value "" -Encoding utf8
}

$env:MUSAVIR_GUNDEM_DATA_DIR = $dataDirectory
$appProcess = $null
$tunnelProcess = $null

try {
    Write-Host "Musavir Gundem baslatiliyor..." -ForegroundColor Cyan

    Stop-LocalApplication
    $appProcess = Start-Process `
        -FilePath $pythonPath `
        -ArgumentList @("-m", "app", "serve") `
        -WorkingDirectory $projectDirectory `
        -WindowStyle Hidden `
        -RedirectStandardOutput $appOutputLog `
        -RedirectStandardError $appErrorLog `
        -PassThru

    $appDeadline = (Get-Date).AddSeconds(30)
    while ((Get-Date) -lt $appDeadline -and -not (Test-LocalApplication)) {
        if ($appProcess.HasExited) {
            $details = Read-LogText -Paths @($appErrorLog, $appOutputLog)
            throw "Uygulama baslatilamadi.`n$details"
        }
        Start-Sleep -Milliseconds 500
    }
    if (-not (Test-LocalApplication)) {
        throw "Uygulama 30 saniye icinde 8765 portunda yanit vermedi."
    }
    Write-Host "Yerel uygulama hazir."

    $tunnelProcess = Start-Process `
        -FilePath $cloudflaredPath `
        -ArgumentList @("tunnel", "--url", "http://127.0.0.1:8765") `
        -WorkingDirectory $projectDirectory `
        -WindowStyle Hidden `
        -RedirectStandardOutput $tunnelOutputLog `
        -RedirectStandardError $tunnelErrorLog `
        -PassThru
    Set-Content -LiteralPath $tunnelPidFile -Value $tunnelProcess.Id -Encoding ascii

    Write-Host "Guvenli dis baglanti olusturuluyor..."
    $publicUrl = $null
    $tunnelDeadline = (Get-Date).AddSeconds(60)
    while ((Get-Date) -lt $tunnelDeadline -and $null -eq $publicUrl) {
        if ($tunnelProcess.HasExited) {
            $details = Read-LogText -Paths @($tunnelErrorLog, $tunnelOutputLog)
            throw "Cloudflare tuneli baslatilamadi.`n$details"
        }
        $tunnelText = Read-LogText -Paths @($tunnelErrorLog, $tunnelOutputLog)
        $match = [regex]::Match($tunnelText, "https://[a-z0-9-]+\.trycloudflare\.com")
        if ($match.Success) {
            $publicUrl = $match.Value
            break
        }
        Start-Sleep -Milliseconds 500
    }
    if ($null -eq $publicUrl) {
        throw "Cloudflare 60 saniye icinde bir dis adres uretmedi. Log: $tunnelErrorLog"
    }

    Write-Host "Dis adres alindi; tunel baglantisinin hazirlanmasi bekleniyor..."
    $connectionReady = $false
    $connectionDeadline = (Get-Date).AddSeconds(30)
    while ((Get-Date) -lt $connectionDeadline -and -not $connectionReady) {
        if ($tunnelProcess.HasExited) {
            $details = Read-LogText -Paths @($tunnelErrorLog, $tunnelOutputLog)
            throw "Cloudflare tuneli baglanti kuramadan kapandi.`n$details"
        }
        $tunnelText = Read-LogText -Paths @($tunnelErrorLog, $tunnelOutputLog)
        $connectionReady = $tunnelText -match "Registered tunnel connection"
        if (-not $connectionReady) {
            Start-Sleep -Milliseconds 500
        }
    }
    if (-not $connectionReady) {
        throw "Cloudflare adres uretti fakat 30 saniye icinde baglanti kuramadi. Log: $tunnelErrorLog"
    }
    Write-Host "Dis adresin DNS ve uygulama erisimi dogrulaniyor..."
    $publicReady = $false
    $publicDeadline = (Get-Date).AddSeconds(90)
    while ((Get-Date) -lt $publicDeadline -and -not $publicReady) {
        if ($tunnelProcess.HasExited) {
            $details = Read-LogText -Paths @($tunnelErrorLog, $tunnelOutputLog)
            throw "Cloudflare tuneli dis adres hazirlanmadan kapandi.`n$details"
        }
        $publicReady = Test-PublicApplication -BaseUrl $publicUrl
        if (-not $publicReady) {
            Start-Sleep -Seconds 2
        }
    }
    if (-not $publicReady) {
        throw "Cloudflare adresi 90 saniye icinde erisilebilir olmadi. Log: $tunnelErrorLog"
    }

    Set-Content -LiteralPath $publicUrlFile -Value $publicUrl -Encoding utf8
    Set-Clipboard -Value $publicUrl
    Start-Process $publicUrl
    Write-Host ""
    Write-Host "Sistem hazir." -ForegroundColor Green
    Write-Host "Dis adres: $publicUrl"
    Write-Host "Adres panoya kopyalandi ve tarayicida acildi."
    Write-Host "Her baslatmada adres degisir; tarayicidaki eski adresi kullanmayin."
    Write-Host "Misafir kullanici adi: misafir"
    Write-Host ""
    Write-Host "Bu pencere acik kaldigi surece sistem calisir."
    Read-Host "Sistemi durdurmak icin ENTER"
}
catch {
    Write-Host ""
    Write-Host "Baslatma hatasi:" -ForegroundColor Red
    Write-Host $_.Exception.Message
    Write-Host "Log klasoru: $logDirectory"
    Read-Host "Kapatmak icin ENTER"
    exit 1
}
finally {
    Stop-OwnedProcess -Process $tunnelProcess
    if (Test-Path -LiteralPath $tunnelPidFile) {
        Remove-Item -LiteralPath $tunnelPidFile -Force -ErrorAction SilentlyContinue
    }
    Stop-OwnedProcess -Process $appProcess
    if ($null -ne $appProcess -and (Test-LocalApplication)) {
        Stop-LocalApplication
    }
}

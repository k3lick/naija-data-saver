# naija-data-saver installer / starter for Windows PowerShell.
# Usage:
#   .\install.ps1                install (if needed) and start in background
#   .\install.ps1 -StartOnly     just start (skip install checks)
#   .\install.ps1 -Foreground    run in the foreground (Ctrl+C to stop)
#   .\install.ps1 -Stop          stop a background instance
param(
    [switch]$StartOnly,
    [switch]$Foreground,
    [switch]$Stop
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$LogFile = Join-Path $Root "naija-data-saver.log"
$PidFile = Join-Path $Root "naija-data-saver.pid"
$Port = if ($env:PORT) { $env:PORT } else { 8899 }

function Find-Python {
    foreach ($cmd in @("python", "python3", "py")) {
        $found = Get-Command $cmd -ErrorAction SilentlyContinue
        if ($found) {
            try {
                $ver = & $cmd --version 2>&1
                if ($ver -match "Python 3") { return $cmd }
            } catch { }
        }
    }
    return $null
}

function Stop-Server {
    if (Test-Path $PidFile) {
        $pidValue = (Get-Content $PidFile | Select-Object -First 1).Trim()
        $proc = Get-Process -Id $pidValue -ErrorAction SilentlyContinue
        if ($proc) {
            Stop-Process -Id $pidValue -Force
            Write-Host "Stopped naija-data-saver (PID $pidValue)."
        } else {
            Write-Host "PID file exists but process $pidValue is not running."
        }
        Remove-Item $PidFile -Force
    } else {
        Write-Host "No PID file found - naija-data-saver does not appear to be running."
    }
}

if ($Stop) { Stop-Server; exit 0 }

$python = Find-Python

if (-not $StartOnly -and -not $Foreground) {
    if (-not $python) {
        Write-Host "Python 3 not found. Trying winget..."
        if (Get-Command winget -ErrorAction SilentlyContinue) {
            winget install --id Python.Python.3.12 -e --accept-package-agreements --accept-source-agreements
            $python = Find-Python
        }
        if (-not $python) {
            throw "Python 3 is required. Install it from https://www.python.org/downloads/ (tick 'Add python.exe to PATH'), then re-run."
        }
    }
    Write-Host "Using $python ($(& $python --version 2>&1)). No pip packages needed (stdlib only)."
    $envFile = Join-Path $Root ".env"
    $envExample = Join-Path $Root ".env.example"
    if (-not (Test-Path $envFile) -and (Test-Path $envExample)) {
        Copy-Item $envExample $envFile
        Write-Host "Created .env from .env.example (edit it to change port/TTL/etc.)."
    }
}

if (-not $python) { throw "python not found. Run without -StartOnly to install." }

if ($Foreground) {
    Write-Host "Running in foreground on 127.0.0.1:$Port (Ctrl+C to stop)..."
    & $python (Join-Path $Root "server.py")
    exit $LASTEXITCODE
}

# Background start
if (Test-Path $PidFile) {
    $existing = (Get-Content $PidFile | Select-Object -First 1).Trim()
    if (Get-Process -Id $existing -ErrorAction SilentlyContinue) {
        Write-Host "naija-data-saver is already running (PID $existing)."
        Write-Host "Dashboard: http://127.0.0.1:$Port/"
        exit 0
    }
}

Write-Host "Starting naija-data-saver on 127.0.0.1:$Port ..."
$proc = Start-Process -FilePath $python `
    -ArgumentList (Join-Path $Root "server.py") `
    -WorkingDirectory $Root `
    -RedirectStandardOutput $LogFile `
    -RedirectStandardError "$LogFile.err" `
    -WindowStyle Hidden -PassThru
Set-Content -Path $PidFile -Value $proc.Id

$up = $false
foreach ($i in 1..20) {
    try {
        $resp = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/healthz" -TimeoutSec 2
        if ($resp.status -eq "ok") { $up = $true; break }
    } catch { Start-Sleep -Milliseconds 500 }
}

if ($up) {
    Write-Host "Running. Dashboard: http://127.0.0.1:$Port/"
    Write-Host "Point your browser proxy at 127.0.0.1 port $Port (see README)."
    Write-Host "Stop it with: .\install.ps1 -Stop"
} else {
    throw "Server did not come up. Check the log: $LogFile"
}

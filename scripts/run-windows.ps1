$ErrorActionPreference = "Continue"
$PSNativeCommandUseErrorActionPreference = $false
$ProgressPreference = "SilentlyContinue"

# Keep in step with the README.
$minPython = [version]"3.11"

Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
try { $Host.UI.RawUI.WindowTitle = "AI Quotas" } catch {}

function Stop-BridgePid {
    $pidFile = Join-Path (Get-Location) ".docker\bridge.pid"
    if (-not (Test-Path -LiteralPath $pidFile)) {
        return
    }
    $oldPid = (Get-Content -LiteralPath $pidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
    if ($oldPid) {
        & taskkill /PID $oldPid /T /F 1>$null 2>$null
    }
    Remove-Item -LiteralPath $pidFile -ErrorAction SilentlyContinue
}

function Stop-DockerDashboard {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        return
    }
    & docker info --format "{{.ServerVersion}}" 1>$null 2>$null
    if ($LASTEXITCODE -ne 0) {
        return
    }
    $running = & docker ps -q --filter "name=^ai-quotas$"
    if (-not $running) {
        return
    }
    Write-Host "Stopping the Docker dashboard so the tray app can serve the page."
    & docker stop -t 10 ai-quotas 1>$null 2>$null
}

function Test-PortFree {
    # Bind test, like app.tray: netstat can show the listener as CLOSED on some Windows builds.
    $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 8790)
    try {
        $listener.Start()
        return $true
    } catch {
        return $false
    } finally {
        $listener.Stop()
    }
}

function Stop-PreviousServer {
    # Find the dashboard by process, not by port: this venv's python running the tray or uvicorn.
    # /T also ends the Store Python child that the venv launcher starts.
    $venvScripts = Join-Path (Get-Location) ".venv\Scripts\"
    $owners = Get-CimInstance Win32_Process -Filter "Name = 'python.exe' OR Name = 'pythonw.exe'" -ErrorAction SilentlyContinue |
        Where-Object {
            $_.ExecutablePath -and $_.ExecutablePath.StartsWith($venvScripts, [StringComparison]::OrdinalIgnoreCase) -and
            ($_.CommandLine -like "*-m app.tray*" -or $_.CommandLine -like "*uvicorn app.main:app*")
        }
    foreach ($owner in $owners) {
        Write-Host "Stopping the previous dashboard (PID $($owner.ProcessId))."
        & taskkill /PID $owner.ProcessId /T /F 1>$null 2>$null
    }
    if ($owners) {
        $deadline = (Get-Date).AddSeconds(5)
        while (-not (Test-PortFree) -and (Get-Date) -lt $deadline) {
            Start-Sleep -Milliseconds 200
        }
    }
}

function Get-PythonVersion([string]$Exe, [string[]]$Prefix = @()) {
    # $null when the program is missing, broken, or only the Microsoft Store placeholder.
    try {
        $text = & $Exe @Prefix -c "import sys; print('%d.%d.%d' % sys.version_info[:3])" 2>$null | Select-Object -Last 1
    } catch {
        return $null
    }
    if ("$text" -match '^\d+\.\d+\.\d+$') {
        return [version]"$text"
    }
    return $null
}

function Find-Python {
    # The default Python first. "py -3" can pick an old one, so then try every installed Python that py lists.
    $candidates = @()
    if (Get-Command py -ErrorAction SilentlyContinue) {
        $candidates += @{ Exe = "py"; Prefix = @("-3") }
    }
    if (Get-Command python -ErrorAction SilentlyContinue) {
        $candidates += @{ Exe = "python"; Prefix = @() }
    }
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($line in (& py -0p 2>$null)) {
            if ("$line" -match '([A-Za-z]:\\.+\.exe)"?\s*\*?\s*$') {
                $candidates += @{ Exe = $Matches[1]; Prefix = @() }
            }
        }
    }
    foreach ($candidate in $candidates) {
        $version = Get-PythonVersion $candidate.Exe $candidate.Prefix
        if ($version -and $version -ge $minPython) {
            return $candidate
        }
    }
    return $null
}

# Before anything is stopped, so a wrong Python leaves a running dashboard alone.
$keepNote = "Nothing was changed. Rename or delete the .venv folder, then run run.cmd again to create a new one."
$python = Join-Path (Get-Location) ".venv\Scripts\python.exe"
if (Test-Path -LiteralPath $python) {
    $version = Get-PythonVersion $python
    if (-not $version -or $version -lt $minPython) {
        if ($version) {
            Write-Host "The .venv folder uses Python $version, but AI Quotas needs Python $minPython or newer."
        } else {
            Write-Host "The Python in the .venv folder does not run. AI Quotas needs Python $minPython or newer."
        }
        Write-Host $keepNote
        exit 1
    }
} elseif (Get-ChildItem -LiteralPath ".venv" -Force -ErrorAction SilentlyContinue | Select-Object -First 1) {
    # Made in WSL, or damaged. "-m venv" would write over it.
    Write-Host "The .venv folder has no Windows Python. AI Quotas needs Python $minPython or newer."
    Write-Host $keepNote
    exit 1
} else {
    $found = Find-Python
    if (-not $found) {
        Write-Host "Python $minPython or newer was not found on this PC. Install it, then run run.cmd again."
        exit 1
    }
    $prefix = $found.Prefix
    & $found.Exe @prefix -m venv .venv
    if (-not (Test-Path -LiteralPath $python)) {
        Write-Host "Could not create .venv."
        exit 1
    }
}

Write-Host "Starting AI Quotas at http://127.0.0.1:8790"

Stop-BridgePid
Stop-DockerDashboard
Stop-PreviousServer

if (-not (Test-PortFree)) {
    Write-Host "Port 8790 is already in use."
    exit 1
}

if (-not (Test-Path -LiteralPath ".env")) {
    if (-not (Test-Path -LiteralPath ".env.example")) {
        Write-Host ".env is missing."
        exit 1
    }
    Copy-Item -LiteralPath ".env.example" -Destination ".env"
    Write-Host "Created .env from .env.example"
}

& $python -c "import uvicorn, fastapi, pystray, PIL" 1>$null 2>$null
if ($LASTEXITCODE -ne 0) {
    & $python -m pip install -r requirements.txt
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Could not install Python dependencies."
        exit 1
    }
}

Start-Process -FilePath (Join-Path (Get-Location) ".venv\Scripts\pythonw.exe") `
    -ArgumentList "-m", "app.tray" `
    -WorkingDirectory (Get-Location).Path

Write-Host "AI Quotas is running in the system tray."
exit 0

<#
.SYNOPSIS
    Starts VSHMS on Windows and opens it in your browser.

.DESCRIPTION
    Starts the app on this computer only (127.0.0.1), waits until it answers, then opens
    http://127.0.0.1:8710/. Press Ctrl+C in this window to stop it.

    If uv is not installed yet (a brand-new machine), it runs scripts\setup.ps1 first.
    If there is no .env settings file yet, it asks a few questions (hospital name, address, a
    code for this computer, language) and writes one; see "uv run vshms setup-env".
    Packages are brought up to date from the lock file on every start, which takes a second,
    and so is the database (alembic upgrade head).
    Full guide: docs\SETUP.md

.PARAMETER Port
    The port to listen on. Default 8710. Use another one if that port is busy.

.PARAMETER NoBrowser
    Do not open the browser.

.PARAMETER NoQuestions
    Do not ask the first-start questions when .env is missing; start with the default settings.

.PARAMETER Reload
    Restart the app whenever you save a Python file (for developers).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\run.ps1
    powershell -ExecutionPolicy Bypass -File scripts\run.ps1 -Port 8711 -NoBrowser
#>
[CmdletBinding()]
param(
    [int]$Port = 8710,
    [switch]$NoBrowser,
    [switch]$NoQuestions,
    [switch]$Reload
)

$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')
$url = "http://127.0.0.1:$Port/"

function Stop-Run([string]$Message) {
    Write-Host ''
    Write-Host "ERROR: $Message" -ForegroundColor Red
    exit 1
}

# True when something answers on the port at all.
function Test-PortOpen([int]$TestPort) {
    $client = New-Object System.Net.Sockets.TcpClient
    try { $client.Connect('127.0.0.1', $TestPort); return $true } catch { return $false } finally { $client.Dispose() }
}

# True when it is VSHMS that answers.
function Test-Vshms([int]$TestPort) {
    try {
        $reply = Invoke-RestMethod -Uri "http://127.0.0.1:$TestPort/health" -TimeoutSec 2
        return ($reply.status -eq 'ok')
    } catch {
        return $false
    }
}

# Already running? Just open it.
if (Test-Vshms $Port) {
    Write-Host "VSHMS is already running at $url"
    if (-not $NoBrowser) { Start-Process $url }
    exit 0
}
if (Test-PortOpen $Port) {
    Stop-Run "Port $Port is used by another program. Close it, or start VSHMS on another port: scripts\run.ps1 -Port $($Port + 1)"
}

# uv installs on first use at %USERPROFILE%\.local\bin, which a new window may not have on PATH yet.
$uvDir = Join-Path $env:USERPROFILE '.local\bin'
if (Test-Path $uvDir) { $env:Path = "$uvDir;$env:Path" }
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host 'First start on this computer: running the setup script (installs uv, Python and packages).'
    & (Join-Path $PSScriptRoot 'setup.ps1') -Yes -SkipChecks
    if ($LASTEXITCODE -ne 0) { Stop-Run 'Setup did not finish. Read the messages above, or see docs\SETUP.md.' }
    if (Test-Path $uvDir) { $env:Path = "$uvDir;$env:Path" }
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        Stop-Run 'uv is installed but not on PATH. Open a new window and run this script again.'
    }
}

# First start: no settings file yet. Ask a few questions and write .env before the app reads it.
if (-not (Test-Path '.env')) {
    if ($NoQuestions -or [Console]::IsInputRedirected) {
        Write-Host 'No .env settings file: starting with the default settings. To create one: uv run vshms setup-env'
    } else {
        & uv run --locked vshms setup-env
        if ($LASTEXITCODE -ne 0) { Stop-Run 'No settings file was written. Start VSHMS again to answer the questions, or see docs\SETUP.md.' }
    }
}

# Bring the database up to date with this version (new tables and columns). Safe on every
# start: it does nothing when the database is already up to date.
Write-Host 'Updating the database ...'
& uv run --locked alembic upgrade head
if ($LASTEXITCODE -ne 0) { Stop-Run 'The database could not be updated. Read the messages above, or see docs\SETUP.md.' }

$serverArgs = @('run', '--locked', 'uvicorn', 'vshms.main:create_app', '--factory', '--host', '127.0.0.1', '--port', "$Port")
if ($Reload) { $serverArgs += '--reload' }

Write-Host "Starting VSHMS on port $Port ..."
$server = Start-Process -FilePath (Get-Command uv).Source -ArgumentList $serverArgs -NoNewWindow -PassThru

try {
    # Wait up to 60 seconds for the app to answer.
    $ready = $false
    for ($i = 0; $i -lt 60; $i++) {
        Start-Sleep -Seconds 1
        if ($server.HasExited) { break }
        if (Test-Vshms $Port) { $ready = $true; break }
    }
    if (-not $ready) {
        if ($server.HasExited) { Stop-Run "VSHMS stopped while starting (exit code $($server.ExitCode)). Read the messages above." }
        Stop-Run 'VSHMS did not answer within 60 seconds. Read the messages above, or see docs\SETUP.md.'
    }

    Write-Host ''
    Write-Host "VSHMS is running at $url" -ForegroundColor Green
    Write-Host 'Press Ctrl+C in this window to stop it.'
    if (-not $NoBrowser) { Start-Process $url }

    $server.WaitForExit()
    exit $server.ExitCode
} finally {
    # Ctrl+C or an error: do not leave the server running in the background.
    if ($server -and -not $server.HasExited) {
        & taskkill.exe /T /F /PID $server.Id 2>&1 | Out-Null
    }
}
